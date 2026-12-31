# Security testing (edge-redteam)

SenseHive is attacked on every pull request and every push to `main` by
[edge-redteam](https://github.com/855princekumar/edge-redteam), the ecosystem's shared
security-testing companion, and every release is gated on an audit report. This page says
what is tested, why, how it runs, and what the latest local run found. It does not claim
SenseHive is secure: it lists which attacks were tried and what they saw.

[![Red team](https://github.com/855princekumar/sense-hive/actions/workflows/redteam.yml/badge.svg)](https://github.com/855princekumar/sense-hive/actions/workflows/redteam.yml)

## What is tested and why

| Check | Against | Why |
| ----- | ------- | --- |
| edge-redteam **web** pack (7 attacks) | the dashboard, built from `version-1.0` (the image `cd.yml` ships) | the dashboard is SenseHive's attack surface: sign-in, session, API, error pages |
| edge-redteam **mqtt** pack (4 attacks) | Mosquitto 2.0.20 with [ci/redteam/mosquitto.conf](../ci/redteam/mosquitto.conf) | SenseHive reads everything from a broker; the docs ask for a login on your own broker ([HEARTBEAT.md, The broker login](HEARTBEAT.md#the-broker-login)) |
| Shared **OWASP ZAP baseline** (passive scan) | the dashboard | a second, independent look at headers, cookies and information leaks, with the rules every web app in the ecosystem shares |
| **Release audit gate** | `docs/audits/X.Y.Z.md` on the tag | no release publishes without a written audit that has zero open findings ([audits/README.md](audits/README.md)) |

The packs and ZAP add to the checks CI already runs on every change (regression tests that
include the lockout, cookie and cross-site rules, the browser test with CSP violations,
Bandit, pip-audit, CodeQL); see [Development](DEVELOPMENT.md).

**Which broker config is tested.** SenseHive does not ship a broker. CI's other jobs use an
anonymous test broker (Mosquitto 1.6 with no config, or 2.0 with `mosquitto-no-auth.conf`) so
the tests can publish freely; attacking that would only show it is open on purpose. The mqtt
pack attacks the login-required config the docs describe instead: `allow_anonymous false` and a
`password_file`, the same settings the public demo's private broker uses (`demo/run.py`). The
broker's TLS listener (8883) is not part of this config and is not tested here.

**A throwaway login for the pack.** `ci/redteam/up.sh broker` makes a random login for each
run (hashed by `mosquitto_passwd` inside the container, never printed) and hands it to
edge-redteam as `EDGE_REDTEAM_MQTT_USERNAME` / `EDGE_REDTEAM_MQTT_PASSWORD` through
`$GITHUB_ENV` (or the file named by `REDTEAM_ENV_FILE` locally). MQTT-ANON still connects with
no login; the topic, size and flood checks log in, so they test what a client with valid
credentials (a node, or a leaked node login) can do, not only the login wall.

**The two known gaps.** With that login the broker accepts a 1 MiB message and 50 rapid
connections: the documented config sets no `message_size_limit` and no connection rate limit.
The mqtt pack expects both as gaps (they are not failures). SenseHive itself drops MQTT
payloads over `MQTT_MAX_PAYLOAD_BYTES` (64 KiB by default) before storing them, so a big message
cannot fill its disk; the broker's own limits are up to whoever runs it (Mosquitto's
`message_size_limit` and `max_connections`, plus a per-node ACL as
[HEARTBEAT.md](HEARTBEAT.md#the-broker-login) suggests).

## How it runs

```mermaid
flowchart TD
  subgraph pr["Pull request or push to main: redteam.yml"]
    direction TB
    pr0["Pull request / push"] --> w1["web job<br/>ci/redteam/up.sh app<br/>(SenseHive image on 127.0.0.1:5000)"]
    pr0 --> m1["mqtt job<br/>ci/redteam/up.sh broker<br/>(Mosquitto, login required, 127.0.0.1:1883,<br/>throwaway login into GITHUB_ENV)"]
    pr0 --> z1["zap job<br/>ci/redteam/up.sh app"]
    w1 --> w2["edge-redteam web pack<br/>with ci/redteam.json"]
    m1 --> m2["edge-redteam mqtt pack"]
    z1 --> z2["ZAP baseline<br/>shared rules + ci/zap-rules.conf"]
    w2 --> rep["report.md in the job summary<br/>report.json as an artifact"]
    m2 --> rep
    z2 --> rep
    rep -->|any failed defense| red["check fails"]
    rep -->|all held, gaps and skips with reasons| green["check passes"]
  end
  subgraph tag["Tag vX.Y.Z: cd.yml"]
    direction TB
    t0["Tag pushed"] --> ci["ci.yml (full CI)"]
    t0 --> gate["audit-gate<br/>docs/audits/X.Y.Z.md has<br/>Open confirmed findings: 0"]
    ci --> pub["Publish jobs (needs: ci, audit-gate):<br/>Docker image, demo image, PyPI,<br/>then the GitHub release"]
    gate --> pub
    gate -.->|missing or open findings| stop["nothing publishes"]
  end
```

Each job starts its own disposable copy (a target started in another job is not reachable).
`ci/redteam/up.sh` builds the image from `version-1.0`, publishes it on 127.0.0.1 only, gives it
a random `SECRET_KEY` and points its data broker at 127.0.0.1 inside its own container, so
nothing in the run reaches the internet. edge-redteam itself refuses any target that is not
local.

## Where SenseHive differs from the pack: ci/redteam.json

[ci/redteam.json](../ci/redteam.json) adapts the web pack to SenseHive. It changes no verdict
argument and lowers nothing to `gap`.

- **WEB-AUTH-LOCKOUT** is pointed at SenseHive's sign-in: `path: /api/login`,
  `body_format: json`, fields `username` and `password` (location arguments only; the statuses
  that count as a lockout and the 8 attempts stay as the pack sets them).
- Two attacks the 0.2.0 probes cannot judge on SenseHive are skipped, each with its reason
  printed in every report:

| Attack | Why the probe cannot judge it | How the defense is checked instead |
| ------ | ----------------------------- | ---------------------------------- |
| WEB-COOKIE-FLAGS | the session cookie is set only after a successful sign-in, which the probe does not do, so it sees no `Set-Cookie` | by hand after a sign-in: `HttpOnly; Path=/; SameSite=Lax`. `Secure` is added by `SENSEHIVE_COOKIE_SECURE=true`, which [SECURITY.md](SECURITY.md#behind-a-reverse-proxy) requires behind HTTPS (the test target is plain HTTP). `tests/test_security.py` checks all three flags |
| WEB-CSRF | there are no HTML forms: the pages are React and send JSON to `/api/*` | `security.cross_site`: a POST, PUT or DELETE with a foreign `Origin` or `Sec-Fetch-Site: cross-site` gets 403 (by hand: `POST /api/logout` with `Origin: http://evil.example.com` answered 403 "Cross-site request refused"), plus the `SameSite=Lax` cookie |

The lockout itself (5 bad sign-ins per user or per IP, then 429 for 15 minutes) is also covered
by `tests/test_security.py`.

## Latest local results

Run on 2026-12-28 at 11:37 UTC with edge-redteam 0.2.0 (local clone, branch `feat/0.2.0`,
commit 40bae77, before the v0.2.0 tag), against SenseHive 1.10.0 built from this branch
(`ci/redteam/up.sh app`, the `version-1.0` image) and Mosquitto 2.0.20 with
`ci/redteam/mosquitto.conf` and a throwaway login, both on 127.0.0.1.

| Pack | Attacks | Held (stopped or detected) | Gap | Failed | Error | Skipped |
| ---- | ------: | -------------------------: | --: | -----: | ----: | ------: |
| web  | 7  | 5 | 0 | 0 | 0 | 2 |
| mqtt | 4  | 2 | 2 | 0 | 0 | 0 |
| **Total** | **11** | **7** | **2** | **0** | **0** | **2** |

| ID | Expected | Result | Evidence | Reason (profile) |
| -- | -------- | ------ | -------- | ---------------- |
| WEB-HEADERS | stopped | stopped | HTTP 302; all checked security headers present (CSP, nosniff, frame options, referrer policy; HSTS is not checked over plain HTTP) | |
| WEB-AUTH-LOCKOUT | stopped | stopped | locked out after bad logins (statuses: 401, 401, 401, 401, 401, 429) | |
| WEB-COOKIE-FLAGS | stopped | skipped | not run | the cookie is set only after a sign-in (above) |
| WEB-CSRF | stopped | skipped | not run | no HTML forms; cross-site requests get 403 (above) |
| WEB-OPEN-REDIRECT | stopped | stopped | HTTP 302; no off-site redirect through `next` | |
| WEB-PATH-TRAVERSAL | stopped | stopped | HTTP 404; no file contents disclosed | |
| WEB-VERBOSE-ERRORS | stopped | stopped | HTTP 404; no stack trace or framework internals in the error page | |
| MQTT-ANON | stopped | stopped | broker refused the anonymous CONNECT (return code 5, not authorized) | |
| MQTT-TOPIC-INJECTION | stopped | stopped | (logged in) broker closed the connection on a wildcard PUBLISH topic | |
| MQTT-OVERSIZED | gap | gap | (logged in) broker accepted a 1048576 byte payload and still answered a ping | the pack expects it: no `message_size_limit` in the config (above) |
| MQTT-FLOOD | gap | gap | all 50 rapid logged-in connections accepted, no rate limit seen | the pack expects it: no connection rate limit (above) |

### ZAP baseline

Run on 2026-12-28 at 11:44 UTC with `ghcr.io/zaproxy/zaproxy:stable` (`zap-baseline.py -I`),
edge-redteam's shared `zap/baseline.conf` plus [ci/zap-rules.conf](../ci/zap-rules.conf),
against the same disposable SenseHive (reached as `host.docker.internal` from Docker Desktop).
9 URLs: **0 FAIL, 4 WARN, 63 PASS**, 1 rule ignored by the shared baseline (10049, cacheability).

| Rule | Level | Risk | Evidence | Note |
| ---- | ----- | ---- | -------- | ---- |
| 10036 Server leaks version information | WARN | Low | `Server: Werkzeug/3.1.9 Python/3.14.11` on every response | the image serves with `app.run` (Werkzeug's built-in server), which names itself and the Python version. `/api/health` hides SenseHive's own version from anonymous callers; this header still gives the server and Python versions |
| 10055 CSP: style-src unsafe-inline | WARN | Medium | `style-src 'self' 'unsafe-inline'` | scripts are `'self'` only; inline styles are allowed by SenseHive's CSP |
| 90004 Cross-Origin-Embedder-Policy missing | WARN | Low | no `Cross-Origin-Embedder-Policy` header | COOP and CORP are set; COEP is not |
| 10109 Modern web application | WARN | Informational | `<script src="static/vendor/react.js">` | informational: the page is a JavaScript app |

With `-I` warnings do not fail the scan, so the zap job passes on this result; a FAIL rule
would fail it.

## Open findings

None from this run: no attack failed, the profile marks nothing as an open finding, and the
ZAP baseline had no FAIL. Observations for the maintainer, not counted as findings:

- Every response carries `Server: Werkzeug/3.1.9 Python/3.14.11` (ZAP 10036): the image runs
  Werkzeug's built-in server, which names itself and the Python version.
- The CSP allows inline styles (`style-src 'unsafe-inline'`, ZAP 10055) and there is no
  `Cross-Origin-Embedder-Policy` header (ZAP 90004).

- The session cookie has no `Secure` flag unless `SENSEHIVE_COOKIE_SECURE=true` is set. That
  is the documented default for plain HTTP on a LAN; [SECURITY.md](SECURITY.md) asks for it
  behind HTTPS.
- The tested broker config limits neither message size nor connection rate for logged-in
  clients (MQTT-OVERSIZED and MQTT-FLOOD, gaps the pack expects; see above).

## Run it yourself

Needs Docker, Python 3.10 or later and a clone of edge-redteam (standard library only). Only
ever against a disposable copy on your own machine.

```sh
python -m venv /tmp/rt && /tmp/rt/bin/pip install ./edge-redteam   # or pip install git+https://github.com/855princekumar/edge-redteam@v0.2.0

sh ci/redteam/up.sh app 18110          # SenseHive on 127.0.0.1:18110
REDTEAM_ENV_FILE=/tmp/rt-mqtt.env sh ci/redteam/up.sh broker 18111   # login required; throwaway login kept there

/tmp/rt/bin/edge-redteam run web  --target http://127.0.0.1:18110 --profile ci/redteam.json --name sense-hive --out report/web
set -a; . /tmp/rt-mqtt.env; set +a      # EDGE_REDTEAM_MQTT_USERNAME / _PASSWORD
/tmp/rt/bin/edge-redteam run mqtt --target 127.0.0.1:18111 --name sense-hive --out report/mqtt

# the ZAP baseline: the shared rules plus ours, as the zap job builds them
# (on Docker Desktop drop --network host and use host.docker.internal instead of 127.0.0.1)
mkdir -p /tmp/zap && cat ./edge-redteam/zap/baseline.conf ci/zap-rules.conf > /tmp/zap/rules.conf
docker run --rm --network host -v /tmp/zap:/zap/wrk ghcr.io/zaproxy/zaproxy:stable \
  zap-baseline.py -t http://127.0.0.1:18110 -c rules.conf -I

sh ci/redteam/up.sh down 18110 18111   # remove both containers
rm /tmp/rt-mqtt.env
```

`edge-redteam run` exits non-zero when any defense failed; `report/*/report.md` is the table
above. The release gate runs locally too: `python -m edge_redteam audit-gate --version X.Y.Z --dir docs/audits`.

## Broker links as TLS clients, and the image (edge-redteam 0.3.0)

SenseHive connects out to public brokers over TLS. edge-redteam's `tls` pack plays a broker on
127.0.0.1 with test certificates, and `ci/tls_client.py` connects with SenseHive's own broker
link (`heartbeat.Link`, which calls paho's `tls_set()`: the system CA store, the certificate and
host name verified). Each attack first checks that the link accepts a certificate it should (the
control), then that it refuses a bad one.

| Attack | Result (local run, 1 January 2027) | Why it was refused |
| --- | --- | --- |
| TLS-SELF-SIGNED | stopped | unknown certificate authority |
| TLS-EXPIRED | stopped | certificate expired |
| TLS-WRONG-HOST | stopped | certificate for another host name |

The image is scanned for baked-in secrets on every change (`image-secrets`, TruffleHog over every
layer, verification off so nothing is sent anywhere): on 31 December 2026 the 1.10.0 image had 6
matches, all in third-party files (package lists, pip's own code), none in SenseHive's.

The web pack now includes edge-redteam 0.3.0's injection attacks (SQL error disclosure, reflected
script, template injection, encoded path traversal) against the dashboard.
