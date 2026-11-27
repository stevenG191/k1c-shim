# this bit is written by a human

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
   | `server.webcams.list` | `{"webcams": []}` |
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
  devices, Spoolman, sensors and webcam configuration.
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
| `shim.py` | The proxy |
| `Dockerfile` | Container image (`python:3.12-slim` + `aiohttp`) |
| `docker-compose.yml` | Stand-alone compose example |
| `README.md` | This document |
