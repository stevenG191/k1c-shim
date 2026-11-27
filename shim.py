"""
Moonraker compatibility shim for Creality "nexusp" (stock K1C / K1 / K2 firmware).

Creality's built-in Moonraker clone leaves out a few API methods that Mainsail
calls during startup (server.database.list, server.webcams.list, ...). Mainsail
logs the error and its "Initializing" screen never finishes.

This proxy sits between Mainsail and the printer:
  * answers the missing methods locally with harmless empty results
  * forwards every other WebSocket message and HTTP request unchanged

Env vars:
  UPSTREAM     printer Moonraker URL      (default http://192.168.1.11:7125)
  LISTEN_PORT  port to listen on          (default 7125)
  NAMESPACES   comma list for database.list (default mainsail,maintenance)
"""
import asyncio
import json
import logging
import os

import aiohttp
from aiohttp import web

UPSTREAM = os.environ.get("UPSTREAM", "http://192.168.1.11:7125").rstrip("/")
LISTEN_PORT = int(os.environ.get("LISTEN_PORT", "7125"))
NAMESPACES = [n for n in os.environ.get("NAMESPACES", "mainsail,maintenance").split(",") if n]
FAKE_MOONRAKER_VERSION = os.environ.get("FAKE_MOONRAKER_VERSION", "v0.9.3")

log = logging.getLogger("shim")

# Methods nexusp doesn't implement -> result returned locally instead.
LOCAL_RESULTS = {
    "server.database.list": lambda p: {"namespaces": NAMESPACES, "backups": []},
    "server.webcams.list": lambda p: {"webcams": []},
    "server.announcements.list": lambda p: {"entries": [], "feeds": []},
}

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
                        "result": LOCAL_RESULTS[method](req.get("params") or {}),
                    }))
                continue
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
    app.router.add_route("OPTIONS", "/{tail:.*}", options_handler)
    app.router.add_route("*", "/{tail:.*}", http_handler)
    log.info("proxying :%d -> %s (namespaces=%s)", LISTEN_PORT, UPSTREAM, NAMESPACES)
    web.run_app(app, host="0.0.0.0", port=LISTEN_PORT, print=None)


if __name__ == "__main__":
    main()
