# SenseHive documentation

| Guide | What it covers |
| ----- | -------------- |
| [Setup](SETUP.md) | Minimum requirements; install with Docker, Docker Compose, pip or Home Assistant; first sign-in; upgrades and backups |
| [Configuration](CONFIGURATION.md) | Every environment variable and every setting in the UI |
| [Using SenseHive](USING.md) | Topics, tags and node IDs, LWT status, history, CSV export, retention, the heartbeats page |
| [Secure topics](SECURE-TOPICS.md) | Encrypted topics found by themselves: keys, device code (Python, MicroPython, Node-RED, ESP32), the protocol |
| [Heartbeats, the read API and EdgeShell](HEARTBEAT.md) | How the heartbeat agent works, how SenseHive finds nodes by itself, the read API with examples for other tools, and EdgeShell |
| [Performance and resource use](PERFORMANCE.md) | Measured CPU, memory, API times and storage, how to size, and how to repeat the test |
| [Security](SECURITY.md) | Sign-in hardening, sessions and cookies, the browser policy (CSP), running behind a proxy, reporting a problem |
| [Security testing](SECURITY-TESTING.md) | The edge-redteam attack packs, the ZAP baseline, the release audit gate ([audits](audits/README.md)) and the latest real results |
| [Development and testing](DEVELOPMENT.md) | Project layout, the front-end build, the theme, linting, the test suites and CI |
| [The public demo](../demo/README.md) | The [live demo](https://sense-hive-latest.onrender.com): what runs in it, how visitors are kept from changing it, how to run and test it |
| [Architecture decisions](adr/README.md) | Why SenseHive is built the way it is (ADRs) |
| [Changelog](../CHANGELOG.md) | What changed in each release |

New here? Start with [Setup](SETUP.md), then [Using SenseHive](USING.md).
