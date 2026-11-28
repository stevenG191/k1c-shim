I cant take credit for this, I got claude to do the work. This allows mainsail
to connect and communicate to the K1C 2025 model through the browser. 

My Setup:
-Raspberry pi running IOTstack that manages multiple containers including mainsail
-k1c-shim added and implemented with docker-compose-override.yml
-k1c-shim runs in its own container and is pointed at the printer IP address
-mainsail config points at the raspberry pi IP address (not localhost)

This should be easily possible to implement in other ways outside of docker, but
this is how I have set it up and thats what Im sharing. 

Please feel free to take, modify, and expand on the software. I dont want to take
responsibility for maintaining it, thats beyond my expertise. 
Im sharing it to make it available for more knowledgable people to expand on and
to be available to everyone. 

All content below was from Claude when I requested a readme file. 

Ignore some items in my docker files as they relate to other services im also 
running, but the k1c-shim and mainsail may be useful so its easier for me to
share as it is.

Thanks!



# Moonraker Compatibility Shim for Creality Stock Firmware

A small proxy that lets **Mainsail** (and other Moonraker clients) connect to a
Creality printer running **stock firmware** — no rooting required.

Tested with a Creality **K1C** (2025 model, which has no root option). It should also
work with other Creality printers that run Creality's built-in Moonraker clone
("nexusp"), such as the K1 / K1 Max / K2 series, but these are untested.

---

## The problem

Creality's stock firmware includes a Moonraker-compatible API on port `7125`. Its
server reports itself as `nexusp`. It serves live Klipper data (temperatures,
print status, files, history, G-code console) to anyone on the local network.

However, it does not implement every Moonraker method. When Mainsail connects, it
calls:

| Method | Stock firmware response |
|---|---|
| `server.database.list` | `403 Method unimplemented` |
| `server.webcams.list` | `-32601 Method not found` |

Mainsail logs the error and discards the reply, so its startup step never
completes. The UI sits on **"Initializing"** forever and shows no error to the
user.

## What the shim does

`shim.py` sits between Mainsail and the printer:

```
 Browser (Mainsail)  ──►  shim.py :7125  ──►  Printer :7125 (nexusp)
                          │
                          ├─ answers missing methods locally
                          └─ forwards everything else unchanged
```

1. **Answers missing methods locally** with harmless empty results:
   | Method | Shim response |
   |---|---|
   | `server.database.list` | `{"namespaces": ["mainsail", "maintenance"], "backups": []}` |
   | `server.webcams.list` | The printer's camera (see [Camera](#camera)) |
   | `server.announcements.list` | `{"entries": [], "feeds": []}` |
2. **Adds a `moonraker_version` field** to `server.info` replies, because the stock
   firmware leaves it out. Without it, Mainsail keeps warning that Moonraker is out of
   date. The value is configurable.
3. **Forwards all other traffic unchanged**, both WebSocket (JSON-RPC) and HTTP. That
   covers live status, temperature history, file listings, uploads, thumbnails, the
   G-code console and print control.
4. **Adds permissive CORS headers** to HTTP responses so a browser can load Mainsail
   from another host.

Nothing on the printer is modified. The shim only changes the replies it passes
back to Mainsail.

## Camera

The printer's camera has no MJPEG stream. It is **WebRTC only**, using
Creality's own signalling on port `8000`: the browser POSTs a base64-encoded JSON
SDP offer to `/call/webrtc_local` and gets a base64 answer back. Creality Print
understands this; Mainsail's WebRTC modes (camera-streamer, go2rtc, MediaMTX,
Janus) do not.

The shim bridges this:

1. `server.webcams.list` reports one camera of Mainsail's **`iframe`** type,
   pointing at `http://<shim-host>:7125/webcam`. The URL is built from the address
   the browser used to reach the shim.
2. `GET /webcam` serves a small full-frame WebRTC player. It scales the 1920×1080
   stream to fit, has no scrollbars, and reconnects automatically if the stream
   drops.
3. `POST /webcam/call` relays the player's offer to the printer and returns the
   answer.

Only the handshake goes through the shim. **The video itself flows directly from
the printer to the browser**, so the shim adds no load or delay.

```
 Mainsail ──iframe──► shim :7125/webcam ──offer/answer──► printer :8000
     ▲                                                       │
     └────────────── WebRTC video (direct) ──────────────────┘
```

> **STUN:** the printer only completes the connection when the browser uses a
> STUN server. Without one, the connection stalls before any video arrives. The
> player uses `stun.l.google.com:19302` by default, the same server Creality's own
> page uses. Override it with `WEBCAM_STUN` if you prefer another.

You can open `http://<shim-host>:7125/webcam` directly in a browser to check the
camera without Mainsail.

> **Requires Mainsail v2.17.0 or newer.** The `iframe` webcam type was added in
> v2.17.0 (January 2026). Older versions show **"Unknown webcam service"**. The
> shim logs the connecting client's version
> (`client identified as mainsail v2.x.x`).

## Requirements

- Python 3.9+ with `aiohttp`, **or** Docker
- A machine on the same network as the printer (e.g. a Raspberry Pi)

## Configuration

All settings are environment variables:

| Variable | Default | Purpose |
|---|---|---|
| `UPSTREAM` | `http://192.168.1.11:7125` | The printer's Moonraker address |
| `LISTEN_PORT` | `7125` | Port the shim listens on |
| `NAMESPACES` | `mainsail,maintenance` | Namespaces reported by `server.database.list` |
| `FAKE_MOONRAKER_VERSION` | `v0.9.3` | Version added to `server.info` if missing |
| `WEBCAM` | `1` | `1` to show the camera in Mainsail, `0` to hide it |
| `WEBCAM_NAME` | `Printer` | Camera name shown in Mainsail |
| `WEBCAM_SIGNAL_URL` | `http://<printer-host>:8000/call/webrtc_local` | Creality WebRTC signalling endpoint |
| `WEBCAM_STUN` | `stun:stun.l.google.com:19302` | Comma-separated STUN servers for the camera player |

Find your printer's IP in its network settings or your router. To confirm the
stock API is available, open `http://<printer-ip>:7125/printer/info` in a browser.
It should return JSON with `"state": "ready"`.

## Running it

### Docker Compose

Put `shim.py` and `Dockerfile` in a folder (e.g. `services/k1c-shim/`), then add:

```yaml
services:
  k1c-shim:
    container_name: k1c-shim
    build:
      context: ./services/k1c-shim/.
    restart: unless-stopped
    environment:
      UPSTREAM: http://<printer-ip>:7125
      LISTEN_PORT: "7125"
    ports:
      - "7125:7125"
```

```bash
docker compose up -d --build k1c-shim
docker logs -f k1c-shim
```

> **IOTstack users:** put the service in `docker-compose.override.yml` so it
> survives rebuilding the stack from the IOTstack menu.

### Plain Python

```bash
pip install aiohttp
UPSTREAM=http://<printer-ip>:7125 python shim.py
```

## Pointing Mainsail at the shim

Set Mainsail's printer address to the **machine running the shim**, not the printer.
For example, in Mainsail's `config.json`:

```json
{
  "instances": [ { "hostname": "<shim-host-ip>", "port": 7125 } ]
}
```

Use the host's LAN IP rather than `localhost`, because Mainsail runs in your
browser and the browser makes the connection. Hard-refresh Mainsail (Ctrl+F5)
after changing it.

When Mainsail connects, the shim's log should show:

```
INFO client 192.168.x.x connected
INFO shim answered server.database.list
INFO shim answered server.webcams.list
```

Other Moonraker clients, such as Home Assistant's Moonraker integration, can also
point at the shim.

## Limitations

- **Features the stock firmware lacks stay unavailable:** update manager, power
  devices, Spoolman and sensors.
- **The camera is fixed in the shim.** Editing it in Mainsail's settings won't
  save; change it with the `WEBCAM_*` variables instead. There are no snapshots or
  timelapse, because the printer offers no still-image endpoint.
- **Camera viewers:** the printer may only allow a few WebRTC viewers at once.
  Creality Print, Mainsail tabs and other clients all count.
- **Saving Mainsail settings** goes through the printer's database API. Reading
  from it works; saving is untested.
- **Mainsail served over HTTPS** (e.g. `my.mainsail.xyz`) will try `wss://`, which
  the shim does not provide. Serve Mainsail over plain HTTP on your LAN.
- **No authentication:** the shim adds none. It exposes the printer's API to
  anything that can reach it, just as the printer itself does. Keep it on your local
  network.
- **Firmware updates** from Creality may change the API. If Mainsail stops at
  "Initializing" again, open the browser console (F12). A line like
  `Response Error: Method not found (...)` names the method to add to
  `LOCAL_RESULTS` in `shim.py`.

## Files

| File | Purpose |
|---|---|
| `shim.py` | The proxy and camera player |
| `Dockerfile` | Container image (`python:3.12-slim` + `aiohttp`) |
| `docker-compose.yml` | Stand-alone compose example |
| `README.md` | This document |
