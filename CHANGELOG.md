# Changelog

## Unreleased

**Security testing with edge-redteam**
- New Red team workflow (`redteam.yml`, edge-redteam 0.2.0 pinned by tag) on every pull
  request and push to `main`: the web pack against a disposable dashboard (profile
  `ci/redteam.json`), the mqtt pack against a broker with the documented login-required
  config (`ci/redteam/mosquitto.conf`, a throwaway login per run), and the shared OWASP ZAP
  baseline. All on 127.0.0.1 in the runner (`ci/redteam/up.sh`).
- Releases are gated: a tag publishes only when `docs/audits/X.Y.Z.md` exists with
  `Open confirmed findings: 0` (a job in `cd.yml` that every publish job needs). The next
  release needs the first one.
- [docs/SECURITY-TESTING.md](docs/SECURITY-TESTING.md): what is tested, the CI flow and the
  latest local results (11 attacks: 7 held, 2 known gaps the pack expects, 2 skipped with
  reasons, 0 failed).

## 1.10.0 (2026-12-24)

**The broker list from EdgeShell**
- `PUT /api/heartbeat/brokers` takes a new list of heartbeat brokers while SenseHive runs,
  with the new `HEARTBEAT_CONFIG_TOKEN` (EdgeShell 1.29.0 sends the list an administrator
  edits in Fleet Setup). `GET` shows it without passwords; `DELETE` goes back to
  `HEARTBEAT_BROKERS`. Each entry may be switched off (`enabled: false`).
- A broker that did not change keeps its connection, a new one connects at once and one
  no longer listed is disconnected: no restart and no gap in heartbeats.
- An entry sent without a password keeps the one SenseHive has. The list is kept in the
  database and used after a restart; a list that does not validate changes nothing.
- Only `HEARTBEAT_CONFIG_TOKEN` can change it: the read-only `HEARTBEAT_API_TOKEN` and a
  signed-in dashboard user cannot. Unset, nobody can.
- The **Brokers** panel on the Heartbeats page says whether the list is managed in
  EdgeShell or comes from SenseHive's settings.

## 1.9.1 (2026-12-16)

**Heartbeat history for any period**
- The node's heartbeat history window has **From / to** next to 1 min to 30 days: pick two
  dates and times, press **Show**. Up to 366 days. A day or less inside the hours every
  heartbeat is kept is drawn heartbeat by heartbeat; longer or older periods by the hour.
  **Export CSV** exports the same period. Nothing loads until Show is pressed, and a chosen
  period is not refreshed every 30 seconds.
- `GET /api/heartbeat/history?node=N&since=S&until=U` (Unix seconds): `range` is `custom`,
  `until` stops at now, and a period that ended in the past shows no ongoing outage. 400 for
  a missing date, a period under a minute or over 366 days; `range=` works as before.

**Broker health on the dashboard**
- The **Heartbeats** page has a **Brokers** panel: one row per heartbeat broker with its
  name, `host:port`, `connected` or `not connected` with the reason, the time since its last
  message, its messages since start and its duplicates, plus the receiver's total of
  duplicates. It refreshes with the node list (every 10 seconds), fits phone to desktop and
  zoom 67 to 200%, and states every state in words, not by colour alone. Logins are never shown.
- `GET /api/heartbeat/status`: each entry in `brokers` adds `duplicates` (copies heard on
  that broker of messages already taken over another one) and `last_message_seconds` (age
  of its last message on the server's clock, `null` before the first).
- The browser UI test runs with two brokers (one down) and checks the panel.

## 1.9.0 (2026-12-12)

**The heartbeat receiver listens on several brokers at once**
- `HEARTBEAT_BROKERS`: a JSON list of up to 8 brokers (`host`, `port`, `tls`, `transport`
  `tcp` or `websockets`, `path`, `username`, `password`, `name`). SenseHive listens on all of
  them, so nodes can fail over between brokers. Unset or empty: the single-broker settings
  work as before. A bad value is logged and the single-broker settings are used instead.
- Each broker has its own MQTT client, watchdog and pauses; one broker down never disturbs
  the others. All of them feed one node state, under one lock.
- A heartbeat heard over two brokers counts once; the copy is counted in `duplicates`, not
  in `rejected` or `flooded`. Replay and flood protection are unchanged.
- `GET /api/heartbeat/status` adds `brokers` (per broker: name, port, transport, TLS,
  connected, healthy, last message, messages, why it is down) and `duplicates`. `connected`
  and `healthy` are true while at least one broker is. Broker logins are never logged or shown.
- Websocket brokers (`"transport": "websockets"`, `"path"`), with TLS against the system's
  CA certificates.
- Join tokens are unchanged: they name the first broker (or `HEARTBEAT_NODE_BROKER`).
- Safe on public brokers: messages are sealed with AES-GCM per node and topics change every
  10 minutes, so a broker only sees ciphertext ([docs](docs/HEARTBEAT.md#several-brokers)).

## 1.8.3 (2026-11-28)

**The heartbeat receiver heals itself and says why it is down**
- Fixed: one error while storing a heartbeat (a locked database right after a host reboot)
  ended the MQTT network thread. The receiver then heard nothing until SenseHive restarted,
  while the container stayed "healthy". Now such a message is retried, then counted and
  reported, and the MQTT client never lets a callback error end its loop.
- A watchdog finds a dead MQTT loop, a lost connection or a subscription that has heard no
  node for 5 minutes, and rebuilds the client (pauses grow from 30 s to 15 minutes).
- `GET /api/heartbeat/status` now says `healthy`, the `reason`, `down_since`, the last
  error, `recoveries` and the recent `incidents` (kept in the database).
- `GET /api/health` answers 503 with the reason once the receiver has been down for
  5 minutes, and the Docker health checks (image and compose files) now use it, so
  `docker ps` shows the container unhealthy. Settings: `HEARTBEAT_RECOVER_SECONDS`,
  `HEARTBEAT_QUIET_SECONDS`, `HEARTBEAT_UNHEALTHY_SECONDS` ([docs](docs/HEARTBEAT.md)).
- The dashboard's MQTT watchdog logs why a reconnect failed instead of hiding it.

## 1.8.2 (2026-10-20)

**Docs with real screenshots and output**
- [docs/QUICKSTART.md](docs/QUICKSTART.md): Docker, pip and the Home Assistant add-on step by
  step, every command with its real output, screenshots of a real pip install with the emulated
  fleet, publishing from the command line, Python and an ESP32, troubleshooting.
- Screenshots of an example site (greenhouse, cold room, pump house...) instead of test data,
  connected to a broker, plus Add Node and the heartbeats on a phone; about half the size.
- CI takes every screenshot on every change (a real SenseHive in a browser, artifact
  `screenshots`; the quick start pictures from the pip run, `quickstart-screenshots`), and a
  test fails when a doc shows a picture that is missing or that no tool takes.

**Docker**
- The emulated fleet is in the image: `docker exec sensehive python demo_fleet.py ...`; CI's
  Docker quick start uses the image's own copy.

## 1.8.1 (2026-10-19)

**Try it in a minute, tested the way people use it**
- `sensehive-demo` (installed with the pip package): an emulated fleet of MQTT devices, each
  with its own last will and live JSON readings. `--register URL` adds them as nodes, so the
  dashboard fills in by itself.
- CI runs the quick start end to end on every change: the built wheel installed in a clean
  venv (`pip install`, `sensehive --broker ...`), a real Mosquitto broker, the emulated fleet,
  and a browser on phone, tablet, laptop and desktop (cards, live values, last-will status,
  details, dark mode, layout, no console errors); the same against the Docker image.
- The Home Assistant add-on is tested in a real Home Assistant (Supervisor and Core, the
  official apps devcontainer) with a browser: sign-in, SenseHive in the sidebar, the panel,
  Add Node, the emulated fleet on Home Assistant's Mosquitto, phone to desktop.

**Dashboard**
- Inside Home Assistant the page has no Sign out button (Home Assistant signs people in).
- Long topics wrap after a slash instead of in the middle of a word.
- Heartbeat history: switching the period goes straight to Loading instead of showing the previous
  period's figures for a moment under the new label.
- React 19, bundled locally (React 19 has no UMD files); nothing loads from a CDN.

**Dependencies**
- Flask 3.1.3, cryptography 50, paho-mqtt 2.1 or newer, Python 3.14 in the Docker image,
  esbuild 0.28.2, Tailwind 3.4.19.

## 1.8.0 (2026-10-18)

**Add a heartbeat node without EdgeShell**
- **Heartbeats, Add node:** a name, then a one-line join token. On the node:
  `git clone` the [heartbeat agent](https://github.com/855princekumar/mqtt-heartbeat-service),
  `sudo python3 setup.py`, paste the token. The agent is installed as a
  hardened systemd service and the node appears by itself. SenseHive never
  connects to the node.
- The token holds only that node's keys and the broker, never the fleet master
  key, with a checksum that refuses a cut or changed paste.
- `HEARTBEAT_MASTER_KEY=auto`: a random fleet key made once and kept next to
  the database (owner only), so every SenseHive is its own fleet.
- `HEARTBEAT_NODE_BROKER`: the broker address written into tokens when nodes
  reach it by another name than SenseHive does.
- The fleet id (a hash, 12 hex) shows in SenseHive and on the node
  (`setup.py --status`), so anyone can check a node belongs to this SenseHive.
- **Many nodes:** **Add node, Many nodes (CSV)**: names or a prefix and a
  range, up to 500 tokens at a time, one per node, as a CSV for the agent's
  bulk SSH tool (`tools/bulk_setup.py`, agent 1.2.0).
- `HEARTBEAT_BROKER_USERNAME` / `HEARTBEAT_BROKER_PASSWORD`: SenseHive's login
  on the heartbeat broker (nodes have theirs since agent 1.2.0).

**Isolation, tested**
- Two SenseHives on one broker never see each other's nodes: different topics,
  no decryption, the same node names kept apart, a token cannot be edited to
  speak for another node.

**Validate without hardware**
- New guide [Validate without hardware](docs/VALIDATE-WITHOUT-HARDWARE.md) with
  the numbers measured in the simulations.
- New **Devices** workflow: on every pull request, the PowerPulse firmware's
  messages end to end and the heartbeat agent installed from a join token on a
  systemd node beside a second SenseHive; on `main` and weekly, the real
  PowerPulse firmware on a simulated ESP32 (Wokwi).
- README: **The SenseHive Family**, the heartbeat agent and PowerPulse.

## 1.7.0 (2026-10-18)

**Secure topics** ([guide](docs/SECURE-TOPICS.md), ADR 0009)
- Topics encrypted and signed per topic (AES-256-CTR and HMAC-SHA256, protocol
  sst1) with keys SenseHive issues. A device publishes under
  `sensehive/secure/...` and its topic appears by itself; nobody without the
  key can read, change, move or replay its data.
- Generate 1 to 100 keys at a time with a label, shown once, CSV download. A
  key waits 24 hours for its first message, is then bound to that topic for
  good, and otherwise expires. Key ids are never issued again. Show a key again
  with your password; revoke it at once.
- A secure device can name its status (last will) topic in a signed message
  (`sensehive_lwt`) for online and offline.
- Topic logs has two cards, **Open topics** and **Secure topics**, each with an
  (i) guide; `?topics=secure` opens the secure view.
- Device code tested in CI: Python, MicroPython, Node.js and Node-RED, and an
  ESP32 Arduino sketch.
- `SENSEHIVE_SECURE_TOPICS`, `SENSEHIVE_SECURE_ROOT`.

**Heartbeats**
- Recycle bin: move nodes that are gone for good out of the list and the read
  API; heartbeats from a binned node are verified but not stored, and the bin
  shows when one comes back. Restore, delete for good, or deleted after
  `HEARTBEAT_BIN_DAYS` (30).

**Topics**
- `on` and `off` count as online and offline in status payloads.

**Documentation**
- Minimum system requirements, secure topics, recycle bin; new screenshots.

## 1.6.1 (2026-10-16)

**Fixed**
- Heartbeat history always shows an outage that is still going on. An offline
  or silent node shows how long it has been down since its last heartbeat (and
  when its last will arrived), also when it went down before the chosen range
  or before heartbeat history was kept (1.5.0), and on the 7 and 30 day views.
  Before, such a node showed no break at all.
- With fewer than two heartbeats in the range, breaks are measured against the
  agent's 10 s interval instead of not at all.
- A last will inside an outage no longer splits it into two breaks; the break
  shows when the last will arrived.
- A break that began before the range is drawn from the chart's left edge.

## 1.6.0 (2026-10-16)

**Interface**
- An (i) button on the Topic logs and Heartbeats cards opens a guide: what the
  view is for, how to use it step by step, and tips. The Heartbeats guide links
  to the heartbeat agent's repository in a new tab.
- Filter by status: topics by online (active), offline (inactive) or no last
  will; heartbeat nodes by online, offline or silent, with the count of each.

**Documentation**
- [Deploying securely](docs/SECURITY.md#deploying-securely) with a diagram:
  DNS, firewall, TLS proxy, SenseHive's port on loopback only, an nginx example
  and checks from outside.
- The setup guide no longer claims the container runs as a non-root user (it
  does not yet); keep the port private and the data volume on the host.

## 1.5.0 (2026-10-16)

**Heartbeat history**
- Every verified heartbeat is kept (`HEARTBEAT_BEATS_HOURS`, 48): per-node
  charts for 1 minute, 1 hour and 1 day (gaps between heartbeats, breaks, last
  wills) and 7 and 30 days (uptime per hour), with uptime, longest break,
  breaks list and delivery delay.
- CSV export for one node, the selected nodes or all: every heartbeat, online
  minutes or status changes. New API: `/api/heartbeat/history`,
  `/api/heartbeat/export.csv`.

**Interface**
- Two cards at the top of the dashboard, Topic logs and Heartbeats, replace the
  Heartbeats button; switching fades smoothly (opacity and transform only, so it
  runs at the screen's refresh rate; reduced motion respected).
- Every dialog fits the visible screen at any size and zoom: fixed header and
  buttons, scrolling middle. Settings text readable in the light theme.

**Security** (strict review, [ADR 0008](docs/adr/0008-hostile-input.md))
- MQTT payloads over 64 KB dropped; deeply nested JSON no longer crashes the
  handler; no forged log lines.
- A node sending heartbeats faster than every 2 s is dropped as a flood.
- 20 wrong API tokens from one address lock it out for a while.
- CSV exports escape spreadsheet formulas (numbers kept).
- Request bodies over 1 MB refused; live streams capped; version hidden from
  anonymous callers; `Permissions-Policy`, `Cross-Origin-Opener-Policy` and
  `Cross-Origin-Resource-Policy` headers; session secret file 0600.
- CI actions pinned to commit SHAs.

**Quality**
- The browser UI test now checks that every dialog fits the screen at every
  size and zoom, the heartbeat view, history charts for each period, and real
  CSV downloads.

## 1.4.2 (2026-10-16)

**Security**
- Values from requests are made safe before they reach the log (no line breaks
  or control characters), so a signed-in user cannot forge log entries
  (CodeQL `py/log-injection`).

## 1.4.1 (2026-10-16)

**Security**
- A failed broker test or CSV export no longer sends exception text to the
  browser: fixed messages for users, details in the server log (CodeQL
  `py/stack-trace-exposure`).
- Build tools: esbuild 0.28.1 (GHSA-67mh-4wv8-2f99) and postcss-selector-parser
  7.1.6 under Tailwind 3 (GHSA-rj75-hqrm-r3gf), with byte-identical built files.
  Both are build-time only; nothing from `node_modules` ships.
- Dependabot watches the npm build tools; Tailwind major versions are upgraded
  on purpose, not automatically.

## 1.4.0 (2026-10-16)

**Interface**
- EdgeShell's theme: same colours, font, sign-in card and top bar; light by
  default, dark remembered per browser and shared with the heartbeats page.
- Top bar wraps on phones (icon buttons), new **Heartbeats** link, cards no
  longer stretch to the tallest card in a row, theme-aware borders and tags,
  Escape closes dialogs, dialogs fit at every zoom level.
- The sign-in page no longer shows the default password.

**Security**
- Browser code built ahead of time and served by SenseHive (no CDN, no
  in-browser compiler); strict Content Security Policy (`script-src 'self'`, no
  `eval`), `nosniff`, `same-origin` referrer, `SAMEORIGIN` framing.
- Topic table names quoted with `"` doubled; topics with double quotes, control
  characters or over 512 characters are refused (fixes an SQL injection open to
  signed-in users).

**Quality**
- Browser UI test (about 145 checks): phone to desktop, 67 to 200 % zoom, light
  and dark, CSP violations, main interactions.
- ruff, Bandit and pip-audit in CI; front-end build check; no-em-dash check.
- Full documentation in `docs/` with ADRs; README screenshots generated from
  seeded test data.

## 1.3.0 (2026-10-16)
- Sign-in hardening: salted slow hashes (old ones upgraded), lockout per user
  and address, new session on sign-in, cross-site changes refused, cookie flags
  from the environment, first admin password from the environment.

## 1.2.0 (2026-10-15)
- Heartbeat receiver: encrypted, authenticated heartbeats and last wills from
  edge nodes over a public broker, `/heartbeats` page, read-only API.

## 1.1.0 (2026-10-13)
- SQLite WAL mode and retention; topic stats, tags, node grouping and LWT
  status; payload wrapping; wildcard topics; multi-tab live updates; pip CLI;
  Home Assistant add-on; regression suite and CI/CD; multi-arch image.

## 1.0.0 (2026-03-18)
- First public release: MQTT topic logging to SQLite, live dashboard, history,
  CSV export.
