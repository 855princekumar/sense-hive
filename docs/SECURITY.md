# Security

## Sign-in

- **Passwords** are stored as salted, slow hashes (Werkzeug scrypt or
  PBKDF2). Accounts from before 1.3 (unsalted SHA-256) still sign in and are
  rehashed on that sign-in.
- **Lockout:** after `SENSEHIVE_MAX_FAILED_LOGINS` (5) failures for a user or
  from an address within `SENSEHIVE_LOCK_MINUTES` (15), sign-in is refused for
  that user or address until the window passes. The answer never says which
  part was wrong, and an unknown user takes as long as a known one.
- **Sessions:** a new session on every sign-in (no fixation), HttpOnly cookie,
  `SameSite`, `Secure` and `Path` from the environment, lifetime
  `SENSEHIVE_SESSION_HOURS` (12).
- **No default password on screen:** the sign-in page does not show
  credentials. Set `SENSEHIVE_ADMIN_PASSWORD` for the first start, or change
  `admin123` at once.

## Requests

- **Cross-site requests** that change anything are refused when the browser
  marks them as coming from another site (`Origin`, `Sec-Fetch-Site`).
- **SQL:** values are always bound parameters. A topic's table name is the only
  identifier built from input; it is always quoted with any `"` doubled, and
  topics with quotes or control characters are refused when added.
- **Everything except** `/login`, `/api/login`, `/api/health` and
  `/api/status` needs a signed-in session (the heartbeat API also takes its
  bearer token).

## Untrusted input

Everything from MQTT and from the network is treated as hostile:

| Input | Protection |
| ----- | ---------- |
| MQTT payloads | Over `MQTT_MAX_PAYLOAD_BYTES` (64 KB) dropped and counted; deeply nested JSON kept as text instead of crashing the parser |
| Topic names and payloads in the log | Line breaks and control characters removed, length capped: no forged log lines |
| Request bodies | Over 1 MB refused before they are read (413) |
| Numbers in queries | Only finite numbers accepted (`nan`, `inf` fall back to defaults) |
| Live-update streams | At most `SENSEHIVE_MAX_STREAMS` (50) at once; more get 503 |
| Secure topics | Signed and encrypted per topic (sst1, [ADR 0009](adr/0009-secure-topics.md)): wrong key, wrong topic, changed, stale or replayed messages dropped and counted; open topics cannot be added under the secure root |
| Heartbeats | Verified, fresh and in order (see [ADR 0002](adr/0002-heartbeat-receiver.md)); a node faster than `HEARTBEAT_MIN_SPACING` is dropped as a flood |
| API tokens | 20 wrong tokens from one address in 15 minutes lock that address out for a while |
| Health endpoint | The exact version is shown only to signed-in users and token holders (no fingerprinting) |

## Exports

CSV files (topic export and heartbeat export) escape any cell that starts with
`=`, `+`, `-`, `@`, a tab or a carriage return with a leading `'`, so opening a
file in a spreadsheet can never run a formula from a payload or a node name.
Plain numbers such as `-12.5` stay numbers.

## Browser policy (CSP)

Every page is sent with:

```
Content-Security-Policy: default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline';
  img-src 'self' data:; connect-src 'self'; font-src 'self'; object-src 'none'; base-uri 'none';
  form-action 'self'; frame-ancestors 'self'
X-Content-Type-Options: nosniff
Referrer-Policy: same-origin
X-Frame-Options: SAMEORIGIN
Permissions-Policy: camera=(), microphone=(), geolocation=(), payment=(), usb=()
Cross-Origin-Opener-Policy: same-origin
Cross-Origin-Resource-Policy: same-origin
```

All scripts come from SenseHive itself (`version-1.0/static`, built ahead of
time with fixed versions, see [ADR 0004](adr/0004-vendored-frontend-and-csp.md)).
No CDN is contacted, there is no inline script and no `eval`, so a compromised
third-party host cannot run code in SenseHive, or in a site that serves it on
the same origin. The browser UI test fails on any CSP violation.

## Deploying securely

![Deploying SenseHive securely](assets/secure-deployment.svg)

**One domain, port 443, through a TLS proxy.** SenseHive's own port (5000) is
never published to the internet: bind it to `127.0.0.1` or keep it on a private
Docker network, and let a reverse proxy (nginx, Caddy, Traefik) terminate TLS.

1. **DNS**: an `A` record such as `hive.example.com` pointing to the server's
   static IP. Optionally a `CAA` record allowing only your certificate
   authority (for example `0 issue "letsencrypt.org"`).
2. **Firewall**: inbound 443 (and 80 for certificate renewal) only. SSH from
   your own address or over a VPN.
3. **TLS**: a Let's Encrypt certificate with automatic renewal, TLS 1.2 and 1.3,
   HSTS.
4. **SenseHive** with `SENSEHIVE_COOKIE_SECURE=true`,
   `SENSEHIVE_COOKIE_SAMESITE=Strict` and `SENSEHIVE_TRUST_PROXY=true`, its
   secrets in `.env` (mode 0600).
5. **MQTT** connections are outbound: your data broker with a username and
   password (TLS 8883 when it is not on your LAN), and the heartbeat broker
   over TLS when the receiver is on.

Compose, published to the host's loopback only:

```yaml
services:
  sensehive:
    image: devprincekumar/sense-hive:latest
    ports:
      - "127.0.0.1:5000:5000"
    env_file: .env
    volumes:
      - ./data:/app/data
```

An nginx server block in front of it:

```nginx
server {
    listen 443 ssl;
    http2 on;
    server_name hive.example.com;
    ssl_certificate     /etc/letsencrypt/live/hive.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/hive.example.com/privkey.pem;
    ssl_protocols TLSv1.2 TLSv1.3;
    add_header Strict-Transport-Security "max-age=63072000" always;
    location / {
        proxy_pass http://127.0.0.1:5000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_buffering off;                      # live updates (server-sent events)
        proxy_read_timeout 3600s;
    }
}
```

Check it from outside: `curl -s https://hive.example.com/api/health` answers
`{"status": "healthy", ...}` without a version, and a port scan shows only 80
and 443.

Running SenseHive inside [EdgeShell](https://github.com/855princekumar/edgeshell)?
EdgeShell's nginx already does all of this at `/sensehive/`, behind its own
sign-in and a fresh 2FA code.

## Behind a reverse proxy

- Set `SENSEHIVE_TRUST_PROXY=true` only when the proxy sets `X-Real-IP`;
  otherwise clients could choose their own address for the lockout.
- Behind HTTPS: `SENSEHIVE_COOKIE_SECURE=true`,
  `SENSEHIVE_COOKIE_SAMESITE=Strict`, and `SENSEHIVE_COOKIE_PATH` set to the
  sub-path if it shares a domain with other apps.
- Do not expose port 5000 directly to the internet; put SenseHive behind a
  proxy with TLS, or keep it on a private network.

## Secrets

`SENSEHIVE_ADMIN_PASSWORD`, `DEFAULT_BROKER_PASSWORD`, `HEARTBEAT_MASTER_KEY`,
`HEARTBEAT_API_TOKEN` and `SECRET_KEY` belong in `.env` or a secret store,
never in the repository. `SECRET_KEY` (or the generated `secret_key` file)
also encrypts the stored secure topic keys; a key is shown once when created
and again only after its owner enters their password. The image ships no database and no secrets. A session
secret generated on first start is written readable by its owner only (0600).

## Checks on every change

CI runs CodeQL, Bandit, pip-audit, ruff, the regression tests, the browser UI
test (including CSP violations) and a front-end build check; Dependabot and
GitHub secret scanning are on. See [Development](DEVELOPMENT.md#ci).

The Red team workflow attacks a disposable copy with
[edge-redteam](https://github.com/855princekumar/edge-redteam) (web and mqtt packs, the shared
OWASP ZAP baseline), and a release tag publishes only with an audit report that has zero open
findings: see [Security testing](SECURITY-TESTING.md) and [audits](audits/README.md).

## Build-time dependencies

`node_modules` is only used to build `version-1.0/static`; none of it ships in
the image, the pip package or the Home Assistant add-on. Advisories against
these tools (for example in Tailwind 3's file watcher, which has no patched
release) cannot be reached from a running SenseHive. They are still tracked by
Dependabot and fixed when a compatible release exists, with the build checked
to produce identical files.

## Reporting a problem

Please use GitHub's **private vulnerability reporting** (Security tab >
Report a vulnerability) rather than a public issue.
