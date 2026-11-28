"""
Moonraker compatibility shim for Creality "nexusp" (stock K1C / K1 / K2 firmware).

Creality's built-in Moonraker clone leaves out a few API methods that Mainsail
calls during startup (server.database.list, server.webcams.list, ...). Mainsail
logs the error and its "Initializing" screen never finishes.

This proxy sits between Mainsail and the printer:
  * answers the missing methods locally with harmless empty results
  * forwards every other WebSocket message and HTTP request unchanged

It also exposes the printer's WebRTC camera to Mainsail: the camera is reported
in server.webcams.list as an "iframe" webcam pointing at /webcam on this shim,
which serves a full-frame player and relays Creality's WebRTC handshake
(POST /call/webrtc_local on port 8000). Video flows directly printer -> browser.

Env vars:
  UPSTREAM     printer Moonraker URL      (default http://192.168.1.11:7125)
  LISTEN_PORT  port to listen on          (default 7125)
  NAMESPACES   comma list for database.list (default mainsail,maintenance)
  WEBCAM       1 to report the camera to Mainsail, 0 to hide it (default 1)
  WEBCAM_NAME  camera name shown in Mainsail (default Printer)
  WEBCAM_SIGNAL_URL  Creality WebRTC signalling URL
               (default http://<printer-host>:8000/call/webrtc_local)
  WEBCAM_STUN  comma list of STUN URLs for the camera page
               (default stun:stun.l.google.com:19302, as Creality's own page uses)
"""
import asyncio
import json
import logging
import os
from urllib.parse import urlsplit

import aiohttp
from aiohttp import web

UPSTREAM = os.environ.get("UPSTREAM", "http://192.168.1.11:7125").rstrip("/")
LISTEN_PORT = int(os.environ.get("LISTEN_PORT", "7125"))
NAMESPACES = [n for n in os.environ.get("NAMESPACES", "mainsail,maintenance").split(",") if n]
FAKE_MOONRAKER_VERSION = os.environ.get("FAKE_MOONRAKER_VERSION", "v0.9.3")
WEBCAM = os.environ.get("WEBCAM", "1").strip().lower() not in ("0", "false", "no", "off", "")
WEBCAM_NAME = os.environ.get("WEBCAM_NAME", "Printer")
WEBCAM_SIGNAL_URL = os.environ.get(
    "WEBCAM_SIGNAL_URL",
    f"http://{urlsplit(UPSTREAM).hostname}:8000/call/webrtc_local",
)
WEBCAM_STUN = os.environ.get("WEBCAM_STUN", "stun:stun.l.google.com:19302")

log = logging.getLogger("shim")


def webcam_list(params, request):
    if not WEBCAM:
        return {"webcams": []}
    # Absolute URL built from the address the browser used to reach this shim
    # (relative URLs would resolve against Mainsail's own web server instead).
    return {"webcams": [{
        "name": WEBCAM_NAME,
        "location": "printer",
        "service": "iframe",
        "enabled": True,
        "icon": "mdiWebcam",
        "target_fps": 15,
        "target_fps_idle": 5,
        "stream_url": f"{request.scheme}://{request.host}/webcam",
        "snapshot_url": "",
        "flip_horizontal": False,
        "flip_vertical": False,
        "rotation": 0,
        "aspect_ratio": "16:9",
        "extra_data": {},
        "source": "config",
        "uid": "6b3f2c1e-0c1c-4a3e-9f5d-000000000001",
    }]}


# Methods nexusp doesn't implement -> result returned locally instead.
LOCAL_RESULTS = {
    "server.database.list": lambda p, r: {"namespaces": NAMESPACES, "backups": []},
    "server.webcams.list": webcam_list,
    "server.announcements.list": lambda p, r: {"entries": [], "feeds": []},
}

# Full-frame WebRTC player using Creality's signalling (base64 JSON offer/answer),
# relayed through this shim at /webcam/call. Reconnects if the stream drops.
WEBCAM_PAGE = """<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>Printer camera</title>
<style>
 html,body{margin:0;height:100%;background:#000;overflow:hidden}
 video{width:100%;height:100%;object-fit:contain;display:block}
 #s{position:absolute;left:8px;bottom:6px;color:#aaa;font:12px sans-serif}
</style></head>
<body><video id="v" autoplay muted playsinline></video><div id="s">connecting…</div>
<script>
const v = document.getElementById('v'), s = document.getElementById('s');
let pc, retry;
function status(t){ s.textContent = t; s.style.display = t ? 'block' : 'none'; }
function again(){ clearTimeout(retry); retry = setTimeout(start, 3000); }
function start(){
  if (pc) { try { pc.close(); } catch(e){} }
  status('connecting…');
  // The printer only completes the connection when the browser uses a STUN server
  // (same as Creality's own page); without one it stalls before any video arrives.
  pc = new RTCPeerConnection({iceServers: __ICE_SERVERS__});
  // Creality's camera expects 'sendrecv' (as in its own page), not 'recvonly'
  pc.addTransceiver('video', {direction: 'sendrecv'});
  pc.ontrack = e => { v.srcObject = e.streams[0] || new MediaStream([e.track]); v.play().catch(() => {}); };
  pc.oniceconnectionstatechange = () => {
    const st = pc.iceConnectionState;
    if (st === 'connected' || st === 'completed') status('');
    if (st === 'failed' || st === 'disconnected' || st === 'closed') { status('reconnecting…'); again(); }
  };
  pc.onicecandidate = async e => {
    if (e.candidate !== null) return;
    try {
      const r = await fetch('/webcam/call', {method: 'POST', headers: {'Content-Type': 'plain/text'},
        body: btoa(JSON.stringify({type: 'offer', sdp: pc.localDescription.sdp}))});
      if (!r.ok) throw new Error('HTTP ' + r.status);
      const ans = JSON.parse(atob(await r.text()));
      if (ans.type !== 'answer') throw new Error('no answer');
      await pc.setRemoteDescription(new RTCSessionDescription(ans));
    } catch (err) { status('camera unavailable (' + err.message + '), retrying…'); again(); }
  };
  pc.createOffer().then(d => pc.setLocalDescription(d)).catch(err => { status(String(err)); again(); });
}
start();
</script></body></html>
"""

HOP_HEADERS = {"host", "connection", "keep-alive", "transfer-encoding", "upgrade",
               "proxy-connection", "content-length", "content-encoding"}


def patch_server_info(result):
    """nexusp omits moonraker_version; Mainsail then nags that Moonraker is outdated."""
    if isinstance(result, dict) and "klippy_state" in result and "moonraker_version" not in result:
        result["moonraker_version"] = FAKE_MOONRAKER_VERSION
    return result


async def ws_handler(request: web.Request):
    client = web.WebSocketResponse(max_msg_size=0, heartbeat=30)
    await client.prepare(request)
    up_url = UPSTREAM.replace("http", "ws", 1) + "/websocket"
    session: aiohttp.ClientSession = request.app["session"]
    try:
        upstream = await session.ws_connect(up_url, max_msg_size=0, heartbeat=30)
    except Exception as e:
        log.error("upstream websocket connect failed: %s", e)
        await client.close(code=1011, message=b"upstream unavailable")
        return client
    log.info("client %s connected", request.remote)
    info_ids = set()

    async def client_to_up():
        async for msg in client:
            if msg.type != aiohttp.WSMsgType.TEXT:
                if msg.type == aiohttp.WSMsgType.BINARY:
                    await upstream.send_bytes(msg.data)
                continue
            try:
                req = json.loads(msg.data)
            except ValueError:
                await upstream.send_str(msg.data)
                continue
            method = req.get("method") if isinstance(req, dict) else None
            if method in LOCAL_RESULTS:
                log.info("shim answered %s", method)
                if "id" in req:
                    await client.send_str(json.dumps({
                        "jsonrpc": "2.0", "id": req["id"],
                        "result": LOCAL_RESULTS[method](req.get("params") or {}, request),
                    }))
                continue
            if method == "server.connection.identify":
                p = req.get("params") or {}
                log.info("client identified as %s %s", p.get("client_name"), p.get("version"))
            if method == "server.info" and "id" in req:
                info_ids.add(req["id"])
            await upstream.send_str(msg.data)

    async def up_to_client():
        async for msg in upstream:
            if msg.type == aiohttp.WSMsgType.TEXT:
                data = msg.data
                if info_ids:
                    try:
                        obj = json.loads(data)
                        if isinstance(obj, dict) and obj.get("id") in info_ids:
                            info_ids.discard(obj["id"])
                            patch_server_info(obj.get("result"))
                            data = json.dumps(obj)
                    except ValueError:
                        pass
                await client.send_str(data)
            elif msg.type == aiohttp.WSMsgType.BINARY:
                await client.send_bytes(msg.data)

    tasks = [asyncio.create_task(client_to_up()), asyncio.create_task(up_to_client())]
    await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    for t in tasks:
        t.cancel()
    await upstream.close()
    await client.close()
    log.info("client %s disconnected", request.remote)
    return client


async def http_handler(request: web.Request):
    session: aiohttp.ClientSession = request.app["session"]
    url = UPSTREAM + request.rel_url.path_qs
    headers = {k: v for k, v in request.headers.items() if k.lower() not in HOP_HEADERS}
    body = request.content if request.can_read_body else None
    try:
        async with session.request(request.method, url, headers=headers, data=body,
                                   allow_redirects=False, auto_decompress=True) as up:
            resp = web.StreamResponse(status=up.status, reason=up.reason)
            for k, v in up.headers.items():
                if k.lower() not in HOP_HEADERS:
                    resp.headers[k] = v
            resp.headers["Access-Control-Allow-Origin"] = "*"
            if request.rel_url.path == "/server/info" and up.status == 200:
                obj = await up.json(content_type=None)
                patch_server_info(obj.get("result"))
                payload = json.dumps(obj).encode()
                resp.content_type = "application/json"
                await resp.prepare(request)
                await resp.write(payload)
            else:
                await resp.prepare(request)
                async for chunk in up.content.iter_chunked(64 * 1024):
                    await resp.write(chunk)
            await resp.write_eof()
            return resp
    except aiohttp.ClientError as e:
        log.error("upstream HTTP error %s %s: %s", request.method, url, e)
        return web.Response(status=502, text=f"upstream error: {e}")


async def webcam_page(request: web.Request):
    ice = [{"urls": u.strip()} for u in WEBCAM_STUN.split(",") if u.strip()]
    page = WEBCAM_PAGE.replace("__ICE_SERVERS__", json.dumps(ice))
    return web.Response(text=page, content_type="text/html")


async def webcam_call(request: web.Request):
    """Relay the browser's WebRTC offer to the printer and return its answer."""
    session: aiohttp.ClientSession = request.app["session"]
    body = await request.read()
    try:
        async with session.post(WEBCAM_SIGNAL_URL, data=body,
                                headers={"Content-Type": "plain/text"},
                                timeout=aiohttp.ClientTimeout(total=15)) as up:
            text = await up.text()
            return web.Response(status=up.status, text=text, content_type="text/plain")
    except Exception as e:
        log.error("camera signalling failed: %s", e)
        return web.Response(status=502, text=f"camera signalling failed: {e}")


async def options_handler(request: web.Request):
    return web.Response(status=204, headers={
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Methods": "GET, POST, PUT, DELETE, OPTIONS",
        "Access-Control-Allow-Headers": request.headers.get(
            "Access-Control-Request-Headers", "*"),
        "Access-Control-Max-Age": "86400",
    })


async def on_startup(app):
    app["session"] = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None, sock_connect=10))


async def on_cleanup(app):
    await app["session"].close()


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    app = web.Application(client_max_size=0)
    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
    app.router.add_get("/websocket", ws_handler)
    app.router.add_get("/webcam", webcam_page)
    app.router.add_post("/webcam/call", webcam_call)
    app.router.add_route("OPTIONS", "/{tail:.*}", options_handler)
    app.router.add_route("*", "/{tail:.*}", http_handler)
    log.info("proxying :%d -> %s (namespaces=%s)", LISTEN_PORT, UPSTREAM, NAMESPACES)
    log.info("webcam %s (signalling %s)", "enabled" if WEBCAM else "disabled", WEBCAM_SIGNAL_URL)
    web.run_app(app, host="0.0.0.0", port=LISTEN_PORT, print=None)


if __name__ == "__main__":
    main()
