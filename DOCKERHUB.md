# SenseHive

**Lightweight, self-hosted MQTT data logger and dashboard.**
Run → Add Topic → Publish → See Data.

SenseHive subscribes to the MQTT topics you add, logs every message to SQLite 24/7
(with or without the dashboard open) and shows live values, history and device status
in a clean web UI.

- Source, docs and issues: https://github.com/855princekumar/sense-hive
- Home Assistant add-on: https://github.com/855princekumar/sensehive-ha-addon
- pip package: `pip install sensehive-iot`

---

## Quick start

```bash
docker run -d --name sense-hive \
  -p 5000:5000 \
  -v $(pwd)/sensehive-data:/app/data \
  --restart unless-stopped \
  devprincekumar/sense-hive:latest
```

Open http://localhost:5000 and sign in as `admin` with `SENSEHIVE_ADMIN_PASSWORD` if you set it, otherwise `admin123` (change it under
**Settings → Account**). The default broker is the public `broker.hivemq.com`; change it
under **Settings**.

## Tags

| Tag | Description |
| --- | ----------- |
| `latest` | Latest release, multi-arch (amd64 + arm64) |
| `demo` | The public demo in one container: SenseHive from `main`, a private broker, heartbeat agents, a PowerPulse node and an emulated fleet (amd64). `docker run -p 10000:10000 -e PORT=10000 devprincekumar/sense-hive:demo`, or try it live: https://sense-hive-latest.onrender.com |
| `edge` | The `main` branch, multi-arch, not a release |
| `1.10.0`, `1.10` | SenseHive 1.10.0, multi-arch |
| `1.9.1`, `1.9` | SenseHive 1.9.1, multi-arch |
| `1.9.0` | SenseHive 1.9.0, multi-arch |
| `1.8.3`, `1.8` | SenseHive 1.8.3, multi-arch |
| `1.8.2` | SenseHive 1.8.2 |
| `1.7.0`, `1.7` | SenseHive 1.7.0 |
| `1.6.1`, `1.6` | SenseHive 1.6.1 |
| `1.6.0` | SenseHive 1.6.0 |
| `1.5.0`, `1.5` | SenseHive 1.5.0 |
| `1.4.2`, `1.4` | SenseHive 1.4.2 |
| `1.4.1` | SenseHive 1.4.1 |
| `1.4.0` | SenseHive 1.4.0 |
| `1.3.0`, `1.3` | SenseHive 1.3.0 |
| `1.2.0`, `1.2` | SenseHive 1.2.0 |
| `1.1.0`, `1.1` | SenseHive 1.1.0 |
| `arm-pi-5` | Same multi-arch release image; kept for existing Raspberry Pi setups |
| `edge` | Built from the `main` branch on every commit (tested, unreleased) |

One image runs on x86-64 servers and on ARM64 boards (Raspberry Pi 4/5, Jetson,
Apple Silicon). Docker picks the right architecture automatically.

## Features

| Area | What you get |
| ---- | ------------ |
| MQTT logging | Any broker, username/password auth, wildcard topics (`sensors/#`, `home/+/temp`), JSON or plain payloads |
| Dashboard | Live updates (SSE) across all open tabs, last value per topic, last 50 entries history, CSV export |
| Payload rendering | Nested JSON and arrays are pretty-printed and wrap correctly in Chrome and Firefox |
| Organization | Mandatory tag and Node ID per topic; filter by tag; sort by name, tag, status, last update, entries or size; group cards by node |
| Device health | Optional LWT/status topic per topic: online/offline per topic and per node, counts in the navbar, pushed live |
| Stats | Entry count and approximate size per topic, total entries and database size |
| Data management | Retention by age and/or max entries per topic (hourly, or "Run Cleanup Now"), SQLite WAL mode |
| Security | Login-protected UI and API, no CDN and a strict Content Security Policy, SQL-safe topic names, salted slow password hashes, lockout after repeated failed sign-ins, CSRF protection, HttpOnly cookies, persistent random session secret, no data baked into the image |
| Operations | `/api/health` and `/api/status` endpoints, Docker HEALTHCHECK, timezone-aware timestamps |
| Heartbeats (1.2) | Optional receiver for the [MQTT heartbeat agent](https://github.com/855princekumar/mqtt-heartbeat-service): encrypted, authenticated heartbeats and LWT over a public broker, `/heartbeats` page, read-only API. Off unless `HEARTBEAT_MASTER_KEY` is set |

## Live demo

Watch the 3-minute demo: https://www.youtube.com/watch?v=sgDQT8vRx-k

https://sense-hive-latest.onrender.com (sign in as `admin` / `admin123`): an emulated fleet, four real heartbeat agents and a PowerPulse node on a private broker. It is the `demo` tag above.

## What's new in 1.10.0

- The broker list can be changed while SenseHive runs: `PUT /api/heartbeat/brokers` with the new `HEARTBEAT_CONFIG_TOKEN` (EdgeShell 1.29.0 sends the list an administrator edits there). The list is kept in the database, every broker is listened to without a restart, and a password is never sent back.

## What's new in 1.9.1

- The heartbeat history takes any period: **From / to** in the node's history window, and `since` and `until` (Unix seconds, up to 366 days) on `/api/heartbeat/history`. The CSV export follows the period.
- The **Heartbeats** page has a **Brokers** panel with each heartbeat broker's health.

## What's new in 1.9.0

- The heartbeat receiver listens on several brokers at once (`HEARTBEAT_BROKERS`, up to 8, TCP or websockets) and merges what it hears, so nodes can fail over between brokers.
- `/api/heartbeat/status` lists every broker (connected, healthy, why not) and counts messages heard twice in `duplicates`; it never shows a broker login.

## What's new in 1.8.3

- The heartbeat receiver heals itself: a heartbeat that cannot be stored (a locked database after a reboot) no longer stops it, and a watchdog rebuilds a dead, lost or silent MQTT connection.
- `/api/heartbeat/status` says why it is down (reason, since when, last error, repairs, incidents); `/api/health` answers 503 after 5 minutes down and the image's health check uses it.

## What's new in 1.8.2

- The emulated fleet is in the image: `docker exec sensehive python demo_fleet.py --broker HOST --register http://127.0.0.1:5000` fills the dashboard with devices and their last wills.
- A step-by-step quick start with real output and screenshots: https://github.com/855princekumar/sense-hive/blob/main/docs/QUICKSTART.md

## What's new in 1.8.1

- `sensehive-demo`, an emulated fleet to try SenseHive with; the quick start (pip and Docker) is tested end to end with a broker and a browser in CI.
- Inside Home Assistant the page has no Sign out button; long topics wrap after a slash.
- React 19 bundled locally; Flask 3.1.3, cryptography 50, paho-mqtt 2.1+, Python 3.14.

## What's new in 1.8.0

- Add a heartbeat node without EdgeShell: Heartbeats, Add node, a join token; on the node `git clone` the agent and `sudo python3 setup.py`, and it appears by itself
- Many nodes: up to 500 tokens as a CSV for the agent's bulk SSH tool; `HEARTBEAT_BROKER_USERNAME` / `HEARTBEAT_BROKER_PASSWORD` for a broker with logins
- `HEARTBEAT_MASTER_KEY=auto`: every SenseHive its own private fleet; nodes of other SenseHives on the same broker never appear
- Tested without hardware: PowerPulse firmware on a simulated ESP32 and the heartbeat agent on a systemd node, in CI

## What's new in 1.7.0

- Secure topics: encrypted and signed per topic with keys SenseHive issues; devices publish under `sensehive/secure/...` and their topics appear by themselves. Bulk keys with CSV, keys bound on first use, unused keys expire, show again with the password, revoke
- Device code for Python, MicroPython, Node.js and Node-RED, and ESP32
- Heartbeat recycle bin: hide retired nodes, restore, delete for good, see when one comes back
- Guide: https://github.com/855princekumar/sense-hive/blob/main/docs/SECURE-TOPICS.md

## Minimum requirements

1 core (ARMv8 64-bit or x86-64), 128 MB free memory (uses about 28 MB idle), 200 MB disk plus data, Docker 20.10+, a reachable MQTT broker, a correct clock (NTP).

## What's new in 1.6.1

- Heartbeat history always shows an outage that is still going on: how long an offline or silent node has been down since its last heartbeat, also when that was before the chosen range, on every range

## What's new in 1.6.0

- An (i) guide on the Topic logs and Heartbeats cards: what each view is for and how to use it
- Filter topics and heartbeat nodes by status (online, offline, silent or no last will)
- A secure deployment guide: one domain on 443 through a TLS proxy, the app's port never exposed

## What's new in 1.5.0

- Heartbeat history: every heartbeat kept (48 h), per-node charts for 1 minute to 30 days with breaks, CSV export for one, selected or all nodes
- Two cards on the dashboard switch between Topic logs and Heartbeats with a smooth fade; dialogs always fit the screen
- Hardened against hostile input: payload size cap, flood limit per node, API token lockout, CSV formula escaping, request size limit, more security headers

## What's new in 1.4.0

- EdgeShell's look (light by default, dark remembered), a layout that fits phones to desktops at 67 to 200 % zoom, a Heartbeats link in the top bar
- Browser code served by SenseHive itself under a strict Content Security Policy (no CDN), SQL-safe topic names, no default password on the sign-in page
- Browser UI test, ruff, Bandit and pip-audit in CI; full documentation at https://github.com/855princekumar/sense-hive/tree/main/docs

## What's new in 1.3.0

- Sign-in hardening: salted password hashes (old ones upgraded automatically), lockout after repeated failures, a new session on each sign-in, cross-site changes refused, configurable cookie flags, `SENSEHIVE_ADMIN_PASSWORD` for the first password

## What's new in 1.2.0

- Heartbeat receiver (off by default): verifies encrypted heartbeats from edge nodes, per-node online/offline/silent state, `/heartbeats` page, read-only API with a bearer token. See the README

## What's new in 1.1.0

- Topic stats, tags, node grouping and LWT device status
- Data retention and SQLite WAL mode
- Wildcard topics are now logged
- JSON arrays and long values no longer overflow the cards
- Live updates reach every open browser tab
- Multi-arch image (amd64 + arm64); paho-mqtt 2.x support
- Home Assistant ingress support (used by the add-on)
- No development database shipped in the image
- v1.0 databases are migrated automatically. Keep your existing `/app/data` volume.

## Docker Compose

```yaml
services:
  sense-hive:
    image: devprincekumar/sense-hive:latest
    container_name: sense-hive
    ports:
      - "5000:5000"
    volumes:
      - ./sensehive-data:/app/data
    environment:
      DEFAULT_BROKER_HOST: broker.hivemq.com   # first start only
      DEFAULT_TIMEZONE: UTC
    restart: unless-stopped
```

## Environment variables

| Variable | Default | Purpose |
| -------- | ------- | ------- |
| `DEFAULT_BROKER_HOST` / `DEFAULT_BROKER_PORT` | `broker.hivemq.com` / `1883` | Broker for a new database |
| `DEFAULT_BROKER_USERNAME` / `DEFAULT_BROKER_PASSWORD` | empty | Broker credentials for a new database |
| `SENSEHIVE_FORCE_BROKER` | `false` | `true` applies the `DEFAULT_BROKER_*` values on every start |
| `DEFAULT_TIMEZONE` | `UTC` | Timezone for a new database |
| `RETENTION_DAYS` / `RETENTION_MAX_ENTRIES` | `0` (off) | Initial retention policy |
| `RETENTION_INTERVAL` | `3600` | Seconds between retention runs |
| `SQLITE_WAL` | `true` | Set `false` on network filesystems (NFS/SMB) |
| `SECRET_KEY` | random, persisted | Session secret |
| `DB_PATH` | `/app/data/iot_dashboard.db` | Database location |

## Home Assistant

HAOS / Supervised users can install the add-on in one click: it opens in the sidebar,
connects to the Mosquitto add-on automatically and stores data in Home Assistant backups.
See https://github.com/855princekumar/sensehive-ha-addon

## Quality

Every image is built by CI after the full regression suite passes (73 tests on Python
3.9 to 3.13, including an end-to-end run against a real Mosquitto broker), plus a container
health check and a pip package smoke test.
