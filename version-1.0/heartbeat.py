"""Heartbeat receiver: verifies the encrypted heartbeats that the MQTT
heartbeat agent (github.com/855princekumar/mqtt-heartbeat-service) publishes
on a public broker, keeps per-node state, and serves it read-only.

Off unless HEARTBEAT_MASTER_KEY is set. It uses its own MQTT connection (TLS
to the heartbeat broker), separate from the broker configured in the
dashboard, and its own tables, so nothing else in SenseHive changes.

Settings (environment)
    HEARTBEAT_MASTER_KEY    64 hex characters, the fleet master key (secret), or
                            "auto": a random key made once and kept next to the
                            database (heartbeat_master_key, owner only)
    HEARTBEAT_API_TOKEN     bearer token for GET /api/heartbeat/* (secret; at
                            least 32 characters). Without it only a signed-in
                            dashboard user can read the API.
    HEARTBEAT_BROKER        default broker.hivemq.com
    HEARTBEAT_PORT          default 8883
    HEARTBEAT_TLS           default true
    HEARTBEAT_BROKER_USERNAME / HEARTBEAT_BROKER_PASSWORD
                            SenseHive's own login on the heartbeat broker (secret)
    HEARTBEAT_BROKERS       several brokers, listened to all at once (1.9), as a JSON list
                            of at most 8: {"host", "port", "tls" (true), "transport" ("tcp"
                            or "websockets"), "path" ("/mqtt", websockets only), "username",
                            "password", "name" (a label)}. When set it replaces the four
                            settings above; when empty they are used as before, and a bad
                            value is reported and they are used too. Example:
                            [{"host": "broker.hivemq.com", "port": 8883, "tls": true},
                             {"host": "mqtt.example.com", "port": 443, "tls": true,
                              "transport": "websockets", "path": "/mqtt",
                              "username": "sensehive", "password": "..."}]
                            Nodes fail over between them; a message heard over two brokers
                            counts once ("duplicates"). Listening on public brokers is safe:
                            every message is sealed with AES-GCM under its node's key and the
                            topics change every 10 minutes, so a broker only sees ciphertext.
    HEARTBEAT_CONFIG_TOKEN  bearer token (at least 32 characters, secret) that may change the
                            broker list: PUT /api/heartbeat/brokers (1.10). EdgeShell holds it
                            and sends the list an administrator edits there; SenseHive keeps it
                            in its database (hb_settings) and it then replaces HEARTBEAT_BROKERS
                            until DELETE /api/heartbeat/brokers. Unset: nobody can change it.
    HEARTBEAT_NODE_BROKER   host[:port] nodes use for the same broker, written into join
                            tokens, when it differs from HEARTBEAT_BROKER (e.g. SenseHive
                            reaches it by a Docker name, nodes by a public name). A join
                            token names one broker: the first of HEARTBEAT_BROKERS.
    HEARTBEAT_STALE_SECONDS a node with no heartbeat for this long is "silent" (35)
    HEARTBEAT_KEEP_DAYS     per-minute presence and events kept for (30)
    HEARTBEAT_BEATS_HOURS   every verified heartbeat kept for (48; 0 keeps none)
    HEARTBEAT_MIN_SPACING   seconds a node must leave between heartbeats (2);
                            faster ones are dropped, so a stolen node key cannot
                            flood the history
    HEARTBEAT_RECOVER_SECONDS
                            the receiver rebuilds its MQTT connection when it has been
                            down (disconnected, or its network loop stopped) this long (60)
    HEARTBEAT_QUIET_SECONDS connected, but not one message from any node for this long while
                            nodes are known: the subscription is rebuilt (300; 0 turns it off)
    HEARTBEAT_UNHEALTHY_SECONDS
                            /api/health answers 503 (Docker marks the container unhealthy)
                            once the receiver has been down this long (300)

Self-healing: a message that cannot be stored never stops the receiver (it is
retried, then counted and reported); a dead MQTT loop, a lost connection or a
silent subscription is rebuilt by the watchdog, with growing pauses. Every
incident is printed, kept in hb_incidents and shown in /api/heartbeat/status
(healthy, reason, down_since, last_error, recoveries, incidents).

With several brokers each one has its own client, watchdog and pauses; they share
one node state under one lock. The receiver is connected and healthy while at least
one broker is, and /api/heartbeat/status lists every broker in "brokers" (never
its login).
"""
import base64
import collections
import csv
import hashlib
import hmac
import json
import re
import secrets
import io
import math
import os
import sqlite3
import threading
import time

try:
    from . import heartbeat_protocol as hp
except ImportError:                     # run as app.py (Docker image, tests)
    import heartbeat_protocol as hp


NODE_NAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$')
JOIN_PREFIX = 'hbj1.'
JOIN_BULK_MAX = 500


def master_from_env(key_file=None):
    """HEARTBEAT_MASTER_KEY as hex, '' when off. "auto" reads (or makes, once)
    a random key in `key_file`, so every SenseHive has its own fleet."""
    key = os.getenv('HEARTBEAT_MASTER_KEY', '').strip()
    if key.lower() != 'auto':
        return key
    if not key_file:
        raise ValueError('HEARTBEAT_MASTER_KEY=auto needs a data folder')
    try:
        with open(key_file) as f:
            saved = f.read().strip()
        if re.fullmatch(r'[0-9a-fA-F]{64}', saved):
            return saved
    except OSError:
        pass
    saved = secrets.token_hex(32)
    fd = os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)        # owner only
    with os.fdopen(fd, 'w') as f:
        f.write(saved)
    return saved


def fleet_id(topic_key):
    """A short public name for a fleet: nodes and SenseHive show the same one
    when they share a master key. Reveals nothing about the keys."""
    return hashlib.sha256(b'fleet id|' + topic_key).hexdigest()[:12]


def join_token(master, node, broker, port, tls):
    """Everything one node needs, as one line to paste into the agent's setup.py:
    its name and keys (never the master key) and the broker SenseHive listens on."""
    p = hp.provision(master, node)
    body = {'v': 1, 'node': node, 'kid': p['HB_KID'], 'nk': p['HB_NODE_KEY'], 'tk': p['HB_TOPIC_KEY'],
            'broker': broker, 'port': port, 'tls': tls}
    text = json.dumps(body, separators=(',', ':'), sort_keys=True)
    body['c'] = hashlib.sha256(text.encode()).hexdigest()[:8]                 # catches a cut or mistyped paste
    raw = json.dumps(body, separators=(',', ':'), sort_keys=True).encode()
    return JOIN_PREFIX + base64.urlsafe_b64encode(raw).decode().rstrip('=')


def _flag(name, default):
    v = os.getenv(name)
    return default if v is None or not v.strip() else v.strip().lower() in ('1', 'true', 'yes', 'on')


def _int(name, default):
    try:
        return int(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


SCHEMA = (
    '''CREATE TABLE IF NOT EXISTS hb_nodes (
        name TEXT PRIMARY KEY, status TEXT, session REAL, last_t REAL, last_seen REAL,
        since REAL, version TEXT, lwt_at REAL)''',
    '''CREATE TABLE IF NOT EXISTS hb_minutes (
        name TEXT NOT NULL, minute INTEGER NOT NULL, PRIMARY KEY (name, minute))''',
    '''CREATE TABLE IF NOT EXISTS hb_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, status TEXT NOT NULL, at REAL NOT NULL)''',
    'CREATE INDEX IF NOT EXISTS hb_events_at ON hb_events (at)',
    'CREATE INDEX IF NOT EXISTS hb_events_name_at ON hb_events (name, at)',
    # Every verified message: node (hb_nodes rowid), receive time, kind (0 birth,
    # 1 heartbeat, 2 last will) and the delay from the node's clock to ours.
    '''CREATE TABLE IF NOT EXISTS hb_beats (
        node INTEGER NOT NULL, t REAL NOT NULL, kind INTEGER NOT NULL, lag REAL,
        PRIMARY KEY (node, t)) WITHOUT ROWID''',
    'CREATE INDEX IF NOT EXISTS hb_beats_t ON hb_beats (t)',
)

KINDS = {'birth': 0, 'hb': 1, 'lwt': 2}
KIND_NAMES = {v: k for k, v in KINDS.items()}
RANGES = {'1m': 60, '1h': 3600, '1d': 86400, '7d': 7 * 86400, '30d': 30 * 86400}
MIN_PERIOD, MAX_PERIOD = 60, 366 * 86400     # a From / to period (1.9.1)
CSV_KINDS = ('beats', 'minutes', 'events')
AGENT_INTERVAL = 10                     # the agent's default heartbeat interval, in seconds


def break_limit(typical):
    """A gap longer than this is a break: 2.5 heartbeat intervals, and at least 5 s more than one.
    With fewer than two heartbeats to measure, the agent's default interval is assumed."""
    step = typical or AGENT_INTERVAL
    return max(2.5 * step, step + 5)


def csv_cell(value):
    """A CSV cell a spreadsheet never runs as a formula (=, +, -, @, tab, CR).
    Plain numbers such as -12.5 stay numbers."""
    text = '' if value is None else str(value)
    if text[:1] in ('-', '+'):
        try:
            float(text)
            return text
        except ValueError:
            pass
    return "'" + text if text[:1] in ('=', '+', '-', '@', '\t', '\r') else text


def iso(t):
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(t)) if t is not None else ''


HOST = re.compile(r'^[A-Za-z0-9.-]{1,253}$')
BROKER_LABEL = re.compile(r'^[A-Za-z0-9][A-Za-z0-9 ._-]{0,39}$')
BROKER_KEYS = {'host', 'port', 'tls', 'transport', 'path', 'username', 'password', 'name', 'enabled'}
TRANSPORTS = ('tcp', 'websockets')
MAX_BROKERS = 8


def single_broker():
    """The broker from HEARTBEAT_BROKER, _PORT, _TLS and the login settings (before 1.9)."""
    return {'name': '', 'host': os.getenv('HEARTBEAT_BROKER', '').strip() or 'broker.hivemq.com',
            'port': _int('HEARTBEAT_PORT', 8883), 'tls': _flag('HEARTBEAT_TLS', True),
            'transport': 'tcp', 'path': '/mqtt',
            'username': os.getenv('HEARTBEAT_BROKER_USERNAME', '').strip(),
            'password': os.getenv('HEARTBEAT_BROKER_PASSWORD', '')}


def parse_brokers(text):
    """HEARTBEAT_BROKERS as a list of broker settings. Raises ValueError with a message
    that never repeats a value (a password may be in it). Empty text: an empty list."""
    if not text or not text.strip():
        return []
    try:
        items = json.loads(text)
    except ValueError:
        raise ValueError('HEARTBEAT_BROKERS is not valid JSON') from None
    return check_brokers(items)


def broker_key(b):
    """What makes two entries the same broker."""
    return (b['host'].lower(), b['port'], b['transport'], b['path'] if b['transport'] == 'websockets' else '')


def check_brokers(items, label='HEARTBEAT_BROKERS'):
    """A list of broker settings, checked (the same rules for the environment and for
    a list sent by EdgeShell). Raises ValueError that never repeats a value."""
    if not isinstance(items, list):
        raise ValueError(f'{label} must be a JSON list of brokers')
    if len(items) > MAX_BROKERS:
        raise ValueError(f'{label} lists {len(items)} brokers, at most {MAX_BROKERS} are allowed')
    out, seen = [], set()
    for i, item in enumerate(items, 1):
        where = f'{label} entry {i}'
        if not isinstance(item, dict):
            raise ValueError(f'{where} must be an object')
        unknown = set(item) - BROKER_KEYS
        if unknown:
            raise ValueError(f'{where} has unknown keys: {", ".join(sorted(k[:30] for k in unknown))}')
        host, port = item.get('host'), item.get('port')
        if not isinstance(host, str) or not HOST.match(host):
            raise ValueError(f'{where}: host must be a host name or address (letters, digits, dots, dashes)')
        if isinstance(port, bool) or not isinstance(port, int) or not 0 < port < 65536:
            raise ValueError(f'{where}: port must be a number from 1 to 65535')
        tls = item.get('tls', True)
        if not isinstance(tls, bool):
            raise ValueError(f'{where}: tls must be true or false')
        transport = item.get('transport', 'tcp')
        if transport not in TRANSPORTS:
            raise ValueError(f'{where}: transport must be "tcp" or "websockets"')
        path = item.get('path', '/mqtt')
        if not isinstance(path, str) or not re.fullmatch(r'/[A-Za-z0-9._~/%-]{0,200}', path):
            raise ValueError(f'{where}: path must start with / and use only URL path characters')
        user, password = item.get('username', ''), item.get('password', '')
        if not isinstance(user, str) or len(user) > 256 or not isinstance(password, str) or len(password) > 1024:
            raise ValueError(f'{where}: username and password must be text')
        name = item.get('name', '')
        if not isinstance(name, str) or (name and not BROKER_LABEL.match(name)):
            raise ValueError(f'{where}: name must be 1 to 40 letters, digits, spaces, dots, dashes or underscores')
        enabled = item.get('enabled', True)
        if not isinstance(enabled, bool):
            raise ValueError(f'{where}: enabled must be true or false')
        key = (host.lower(), port, transport, path if transport == 'websockets' else '')
        if key in seen:
            raise ValueError(f'{where} repeats an earlier broker')
        seen.add(key)
        out.append({'name': name, 'host': host, 'port': port, 'tls': tls, 'transport': transport,
                    'path': path, 'username': user.strip(), 'password': password, 'enabled': enabled})
    return out


def brokers_from_env():
    """(brokers, error): HEARTBEAT_BROKERS when set and valid, else the single broker.
    A bad HEARTBEAT_BROKERS is reported in `error` and never stops SenseHive."""
    try:
        listed = parse_brokers(os.getenv('HEARTBEAT_BROKERS', ''))
    except ValueError as e:
        return [dict(single_broker(), enabled=True)], f'{e}; using HEARTBEAT_BROKER instead'
    return (listed or [dict(single_broker(), enabled=True)]), ''


class Link:
    """One broker: its own MQTT client, subscriptions, watchdog state and backoff.
    Every link feeds the same Receiver (one Tracker, one database)."""

    def __init__(self, rx, conf):
        self.rx = rx
        self.conf = dict(conf)
        self.host, self.port, self.tls = conf['host'], conf['port'], conf['tls']
        self.transport, self.path = conf['transport'], conf['path']
        self.username, self._password = conf['username'], conf['password']
        self.label = conf['name'] or self.host
        self.client, self.connected, self.windows = None, False, set()
        self.down_since = None
        self.reason = 'not started'
        self.last_message_at = None
        self.messages = 0
        self.duplicates = 0           # copies of messages already accepted over another broker
        self.recoveries, self.last_recovery_at, self.next_recovery_at, self.backoff = 0, None, 0, 0
        self.ever_connected = False
        self.connected_at = 0
        self.quiet_strikes = 0        # quiet rebuilds in a row: each waits twice as long (an idle fleet)

    def __repr__(self):               # never the password
        return f'<Link {self.label} {self.host}:{self.port} {self.transport}>'

    def note(self, kind, detail):
        """An incident, named after this broker when there are several."""
        self.rx.incident(kind, f'{self.label}: {detail}' if len(self.rx.links) > 1 else detail)

    def resubscribe(self):
        if not self.client or not self.connected:
            return
        wanted = self.rx.wanted_topics()
        for t in wanted - self.windows:
            self.client.subscribe(t, qos=1)
        for t in self.windows - wanted:
            self.client.unsubscribe(t)
        self.windows = wanted

    def connect(self):
        rx = self.rx
        c = rx._factory(transport='websockets') if self.transport == 'websockets' else rx._factory()
        try:
            c.suppress_exceptions = True    # paho 2: a callback error is logged, never ends the loop
        except AttributeError:
            pass
        if self.transport == 'websockets':
            c.ws_set_options(path=self.path)
        if self.tls:
            c.tls_set()                     # the system's CA certificates
        if self.username:
            c.username_pw_set(self.username, self._password)

        def on_connect(client, userdata, flags, rc, *rest):
            if client is not self.client:   # an old client being replaced
                return
            code = getattr(rc, 'value', rc) or 0
            self.connected = code == 0
            self.windows = set()
            if self.connected:
                if self.ever_connected and self.down_since is not None:
                    self.note('restored', f'connected again after {round(rx.clock() - self.down_since)} s '
                                          f'(was: {self.reason})')
                self.ever_connected = True
                self.down_since, self.reason, self.backoff = None, '', 0
                self.connected_at = rx.clock()
                self.resubscribe()
            else:
                self._down(f'the broker refused the connection: {rc}')

        def on_disconnect(client, userdata, *args):
            if client is not self.client:
                return
            self.connected = False
            rc = args[1] if len(args) >= 2 else (args[0] if args else '')     # paho 2 API, or 1
            self._down(f'disconnected from the broker ({rc})')

        c.on_connect, c.on_disconnect = on_connect, on_disconnect
        c.on_message = lambda client, userdata, msg: rx.on_message(msg.topic, msg.payload, link=self)
        c.reconnect_delay_set(min_delay=2, max_delay=60)
        self.client, self.connected = c, False
        if self.down_since is None:
            self._down('connecting to the broker')
        try:
            c.connect_async(self.host, self.port, 30)
        except AttributeError:
            try:
                c.connect(self.host, self.port, 30)
            except OSError as e:
                self._down(f'cannot reach {self.host}:{self.port}: {type(e).__name__}: {e}')
        c.loop_start()

    def _down(self, reason):
        if self.down_since is None:
            self.down_since = self.rx.clock()
        self.reason = reason

    def loop_alive(self):
        """Whether the client's network thread runs (paho keeps it in `_thread`)."""
        t = getattr(self.client, '_thread', None)
        return t is not None and t.is_alive() if hasattr(self.client, '_thread') else True

    def healthy(self):
        return self.client is not None and self.connected and self.loop_alive()

    def check(self, now):
        """The watchdog for this broker: find out why heartbeats would not arrive and repair it."""
        rx = self.rx
        if self.client is not None and not self.loop_alive():
            self.connected = False
            self._down('the MQTT network loop stopped' + (f' (last error: {rx.last_error})' if rx.last_error else ''))
        elif self.connected and rx.quiet_after and rx.tracker.nodes \
                and now - max(rx.last_message_at or 0, self.connected_at) > rx.quiet_after * 2 ** min(self.quiet_strikes, 6):
            # quiet on every broker: with failover a spare broker is idle, so only the whole
            # receiver hearing nothing points at a broken subscription
            self.quiet_strikes += 1
            quiet = round(now - max(rx.last_message_at or 0, self.connected_at))
            self._down(f'connected, but no message from any node for {quiet} s')
            self.connected = False
        if self.connected or self.down_since is None:
            return
        if now - self.down_since >= rx.recover_after and now >= self.next_recovery_at:
            self.recover()

    def recover(self):
        """Replace this broker's MQTT client: stop the old one (whatever state it is in), connect anew."""
        rx = self.rx
        why = self.reason
        old = self.client
        if old is not None:
            try:
                old.loop_stop()
            except Exception:                       # nosec B110 - a dead loop may not stop cleanly
                pass
            try:
                old.disconnect()
            except Exception:                       # nosec B110
                pass
        self.recoveries += 1
        self.last_recovery_at = rx.clock()
        self.backoff = min(max(self.backoff * 2, 30), 900)       # 30 s, 60 s, ... at most 15 minutes
        self.next_recovery_at = rx.clock() + self.backoff
        self.note('recovering', f'rebuilding the MQTT connection (#{self.recoveries}): {why}')
        try:
            self.connect()
        except Exception as e:
            self.client = old
            self._down(f'could not rebuild the connection: {type(e).__name__}: {e}')

    def health(self):
        """This broker's part of /api/heartbeat/status. Never the username or password."""
        healthy = self.healthy()
        last = self.last_message_at
        return {'name': self.label, 'host': self.host, 'port': self.port, 'transport': self.transport,
                'tls': self.tls, 'connected': self.connected, 'healthy': healthy,
                'last_message_at': last, 'messages': self.messages, 'duplicates': self.duplicates,
                # measured on the server's clock, so a browser with a wrong clock still shows the right age
                'last_message_seconds': None if last is None else max(0, round(self.rx.clock() - last)),
                'reason': '' if healthy else self.reason,
                'down_since': None if healthy else self.down_since, 'recoveries': self.recoveries}


class Receiver:
    """One per process. `db` opens a sqlite3 connection (the app's get_db).
    It listens on every configured broker at once (one Link each) and merges what they hear."""

    def __init__(self, db, master=None, clock=time.time, key_file=None):
        key = master if master is not None else master_from_env(key_file)
        self.master = bytes.fromhex(key) if isinstance(key, str) and key else key or None
        if self.master is not None and len(self.master) != 32:
            raise ValueError('HEARTBEAT_MASTER_KEY must be 64 hex characters (32 bytes)')
        self.db, self.clock = db, clock
        self.tracker = hp.Tracker()
        self.lock = threading.Lock()
        confs, self.config_error = brokers_from_env()
        if self.config_error and self.master is not None:
            print(f'heartbeat receiver: bad setting: {self.config_error}', flush=True)
        self.confs = confs                      # every broker, also the ones switched off (1.10)
        self.source = 'environment'             # or 'edgeshell': a list EdgeShell sent and SenseHive kept
        self.links = [Link(self, conf) for conf in confs if conf.get('enabled', True)]
        self.stale = _int('HEARTBEAT_STALE_SECONDS', 35)
        self.keep_days = max(_int('HEARTBEAT_KEEP_DAYS', 30), 1)
        self.beats_hours = min(max(_int('HEARTBEAT_BEATS_HOURS', 48), 0), 24 * 31)
        self.min_spacing = max(_int('HEARTBEAT_MIN_SPACING', 2), 0)
        self.bin_days = max(_int('HEARTBEAT_BIN_DAYS', 30), 1)     # the recycle bin keeps nodes this long
        self.rejected = 0
        self.flooded = 0
        self.duplicates = 0           # the same message heard again over another broker
        self.last_rx = {}
        self.seen = {}                # node -> recent accepted messages and the link each came on
        # health: why the receiver is not working, since when, and what it did about it
        self.recover_after = max(_int('HEARTBEAT_RECOVER_SECONDS', 60), 5)
        self.quiet_after = max(_int('HEARTBEAT_QUIET_SECONDS', 300), 0)
        self.unhealthy_after = max(_int('HEARTBEAT_UNHEALTHY_SECONDS', 300), 0)
        self.started_at = None
        self.last_message_at = None
        self.last_error, self.last_error_at, self.errors = '', None, 0
        self._factory = None

    @property
    def enabled(self):
        return self.master is not None

    # The first broker, as one connection (what tools and tests used before 1.9)
    @property
    def client(self):
        return self.links[0].client

    @client.setter
    def client(self, value):
        self.links[0].client = value

    @property
    def connected(self):
        """Connected to at least one broker."""
        return any(link.connected for link in self.links)

    @property
    def recoveries(self):
        return sum(link.recoveries for link in self.links)

    @property
    def backoff(self):
        return self.links[0].backoff

    @property
    def next_recovery_at(self):
        return min(link.next_recovery_at for link in self.links)

    @next_recovery_at.setter
    def next_recovery_at(self, value):
        for link in self.links:
            link.next_recovery_at = value

    def broker(self):
        """The broker as nodes reach it: host, port, TLS (what a join token carries).
        With several brokers it is the first one; nodes learn the others from their agent."""
        first = self.links[0].conf if self.links else brokers_from_env()[0][0]
        host, port, tls = first['host'], first['port'], first['tls']
        node = os.getenv('HEARTBEAT_NODE_BROKER', '').strip()
        if node:
            name, _, num = node.partition(':')
            if re.fullmatch(r'[A-Za-z0-9.-]{1,253}', name) and (not num or (num.isdigit() and 0 < int(num) < 65536)):
                host, port = name, int(num) if num else port
        return host, port, tls

    def fleet(self):
        return fleet_id(hp.topic_key(self.master)) if self.enabled else ''

    def join(self, node):
        host, port, tls = self.broker()
        return join_token(self.master, node, host, port, tls)

    # ------------------------------------------------------------------ storage
    def init_db(self):
        with self.db() as conn:
            for stmt in SCHEMA:
                conn.execute(stmt)
            cols = {r[1] for r in conn.execute('PRAGMA table_info(hb_nodes)')}
            conn.execute('CREATE TABLE IF NOT EXISTS hb_incidents (at REAL NOT NULL, kind TEXT NOT NULL, '
                         'detail TEXT NOT NULL)')
            for col in ('binned_at', 'came_back_at'):          # the recycle bin (1.7)
                if col not in cols:
                    conn.execute(f'ALTER TABLE hb_nodes ADD COLUMN {col} REAL')
            conn.execute('CREATE TABLE IF NOT EXISTS hb_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)')
            conn.commit()
            row = conn.execute("SELECT value FROM hb_settings WHERE key = 'brokers'").fetchone()
        if row is not None:                             # the list EdgeShell sent last (1.10)
            try:
                confs = check_brokers(json.loads(row['value']), 'the saved broker list')
                if not any(c['enabled'] for c in confs):
                    raise ValueError('the saved broker list has no broker switched on')
                self.confs, self.source = confs, 'edgeshell'
                self.links = [Link(self, c) for c in confs if c['enabled']]
            except ValueError as e:
                self.incident('bad setting', f'{e}; using the environment')
        with self.db() as conn:
            for r in conn.execute('SELECT * FROM hb_nodes'):
                self.tracker.nodes[r['name']] = {
                    'session': r['session'] or 0, 'last_t': r['last_t'] or 0,
                    'online': {'online': True, 'offline': False}.get(r['status']),
                    'last_seen': r['last_seen'], 'since': r['since'], 'version': r['version']}

    def _save(self, name, status_changed, body=None):
        st = self.tracker.nodes[name]
        now = self.clock()
        status = self.tracker.status(name, now=now, stale_after=self.stale)
        with self.db() as conn:
            binned = conn.execute('SELECT binned_at FROM hb_nodes WHERE name = ?', (name,)).fetchone()
            if binned and binned['binned_at']:
                # in the recycle bin: verified, not stored; note that it came back
                if body is not None and body['k'] != 'lwt':
                    conn.execute('UPDATE hb_nodes SET came_back_at = ?, last_seen = ? WHERE name = ?',
                                 (now, st['last_seen'], name))
                    conn.commit()
                return
            # an UPSERT keeps the row (and its rowid, which hb_beats refers to)
            conn.execute('INSERT INTO hb_nodes (name, status, session, last_t, last_seen, since, version) '
                         'VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(name) DO UPDATE SET status = excluded.status, '
                         'session = excluded.session, last_t = excluded.last_t, last_seen = excluded.last_seen, '
                         'since = excluded.since, version = excluded.version',
                         (name, status, st['session'], st['last_t'], st['last_seen'], st['since'], st['version']))
            if body is not None and self.beats_hours:
                node = conn.execute('SELECT rowid FROM hb_nodes WHERE name = ?', (name,)).fetchone()[0]
                lag = round(now - float(body['t']), 3) if body['k'] != 'lwt' else None
                conn.execute('INSERT OR IGNORE INTO hb_beats (node, t, kind, lag) VALUES (?, ?, ?, ?)',
                             (node, now, KINDS.get(body['k'], 1), lag))
            if status == 'online':
                conn.execute('INSERT OR IGNORE INTO hb_minutes (name, minute) VALUES (?, ?)',
                             (name, int(self.clock() // 60)))
            if status == 'offline':
                conn.execute('UPDATE hb_nodes SET lwt_at = ? WHERE name = ?', (self.clock(), name))
            if status_changed:
                conn.execute('INSERT INTO hb_events (name, status, at) VALUES (?, ?, ?)', (name, status, self.clock()))
            conn.commit()

    def _save_retrying(self, name, status_changed, body):
        """Store one verified message. A locked database (another writer, recovery after an
        unclean shutdown) is waited out a few times before the message is given up."""
        for pause in (0.2, 0.5, 1.0, None):
            try:
                return self._save(name, status_changed, body)
            except sqlite3.OperationalError as e:
                if pause is None or 'locked' not in str(e).lower():
                    raise
                time.sleep(pause)

    def incident(self, kind, detail):
        """Report what went wrong or what was done: printed, kept (last 500) and served."""
        detail = str(detail)[:300]
        print(f'heartbeat receiver: {kind}: {detail}', flush=True)
        try:
            with self.db() as conn:
                conn.execute('INSERT INTO hb_incidents (at, kind, detail) VALUES (?, ?, ?)', (self.clock(), kind, detail))
                conn.execute('DELETE FROM hb_incidents WHERE rowid NOT IN '
                             '(SELECT rowid FROM hb_incidents ORDER BY at DESC, rowid DESC LIMIT 500)')
                conn.commit()
        except Exception:                           # nosec B110 - the print above is the report of last resort
            pass

    def incidents(self, limit=20):
        try:
            with self.db() as conn:
                rows = conn.execute('SELECT at, kind, detail FROM hb_incidents ORDER BY at DESC, rowid DESC LIMIT ?',
                                    (limit,)).fetchall()
            return [{'at': iso(r['at']), 'kind': r['kind'], 'detail': r['detail']} for r in rows]
        except Exception:
            return []

    # ------------------------------------------------------------------ messages
    def on_message(self, topic, payload, link=None):
        """The MQTT callback. Nothing raised here may reach the MQTT library: in paho 2 an
        exception in a callback ends its network thread, and the receiver would hear nothing
        again until a restart (what happened after a host reboot in November 2026)."""
        now = self.clock()
        self.last_message_at = now
        for each in self.links:
            each.quiet_strikes = 0
        if link is not None:
            link.last_message_at = now
            link.messages += 1
        try:
            return self.handle(topic, payload, link=link)
        except Exception as e:
            with self.lock:
                self.errors += 1
                errors = self.errors
            self.last_error, self.last_error_at = f'{type(e).__name__}: {e}'[:300], self.clock()
            if errors <= 3 or errors % 100 == 0:     # reported, but a broken disk does not flood the log
                self.incident('message not stored', f'{self.last_error} ({errors} so far)')
            return False

    def handle(self, topic, payload, link=None):
        """One MQTT message. Anything not authentic, fresh and for us is dropped
        silently (and counted): strangers on a public broker get no feedback.
        `link` is the broker it came over; all brokers share this state, under one lock."""
        try:
            body = hp.open_message(self.master, topic, payload)
        except hp.Invalid:
            with self.lock:
                self.rejected += 1
            return False
        key = (body['k'], body['s'], body['t'], body.get('q'))
        with self.lock:
            now = self.clock()
            # Already accepted over another broker: a node's message reached two brokers
            # (or was copied to one). Counted apart and changes nothing. The same message
            # again over the same broker is a replay and stays "rejected" as before.
            recent = self.seen.get(body['n'], ())
            if any(k == key and via is not link for k, via in recent):
                self.duplicates += 1
                if link is not None:
                    link.duplicates += 1
                return False
            # Authentic but too fast: only a holder of this node's key can do that
            # (a stolen key); drop it so nobody can flood the history or the CPU.
            if body['k'] == 'hb' and now - self.last_rx.get(body['n'], 0) < self.min_spacing:
                self.flooded += 1
                return False
            before = self.tracker.status(body['n'], now=now, stale_after=self.stale)
            if not self.tracker.accept(body, now=now):
                self.rejected += 1
                return False
            if body['k'] == 'hb':                   # spacing is measured between heartbeats only
                self.last_rx[body['n']] = now
            self.seen.setdefault(body['n'], collections.deque(maxlen=32)).append((key, link))
            after = self.tracker.status(body['n'], now=now, stale_after=self.stale)
            self._save_retrying(body['n'], before != after, body)
        return True

    # ------------------------------------------------------------------ MQTT
    def wanted_topics(self):
        w = hp.window(self.clock())
        tk = hp.topic_key(self.master)
        return {hp.topic(tk, x) for x in (w - 1, w, w + 1)}       # clock skew and late wills

    def resubscribe(self):
        for link in self.links:
            link.resubscribe()

    def start(self, client_factory):
        """Connect to every broker and keep the subscriptions current (daemon threads)."""
        if not self.enabled:
            return
        self._factory = client_factory
        self.started_at = self.clock()
        if self.config_error:
            self.incident('bad setting', self.config_error)
        if len(self.links) > 1:
            print('heartbeat receiver: listening on ' + ', '.join(
                f'{link.label} ({link.host}:{link.port}, {link.transport}{", TLS" if link.tls else ""})'
                for link in self.links), flush=True)
        self._connect()
        threading.Thread(target=self._housekeeping, daemon=True, name='heartbeat-housekeeping').start()

    def _connect(self):
        """Connect every broker. One that cannot start is left to the watchdog; the others still run."""
        for link in self.links:
            try:
                link.connect()
            except Exception as e:
                link._down(f'could not start the connection: {type(e).__name__}: {e}')

    # ------------------------------------------------------------------ the broker list (1.10)
    def brokers_view(self):
        """Every broker as EdgeShell and the dashboard show it: never a password."""
        live = {broker_key(link.conf): link for link in self.links}
        out = []
        for c in self.confs:
            link = live.get(broker_key(c))
            out.append({'name': c['name'], 'host': c['host'], 'port': c['port'], 'tls': c['tls'],
                        'transport': c['transport'], 'path': c['path'], 'enabled': c['enabled'],
                        'username': c['username'], 'has_password': bool(c['password']),
                        'healthy': bool(link and link.healthy())})
        return {'source': self.source, 'brokers': out, 'max': MAX_BROKERS}

    def set_brokers(self, items):
        """Replace the broker list (from EdgeShell). An entry without "password" keeps the
        password SenseHive already has for that broker. Returns the new view; ValueError
        (never repeating a value) when the list is not valid."""
        if not isinstance(items, list):
            raise ValueError('brokers must be a list')
        known = {broker_key(c): c for c in self.confs}
        merged = []
        for item in items:
            entry = item
            if isinstance(item, dict) and 'password' not in item:
                try:
                    k = broker_key(check_brokers([dict(item, password='')], 'brokers')[0])
                except ValueError:
                    k = None
                old = known.get(k)
                entry = dict(item, password=old['password'] if old else '')
            merged.append(entry)
        confs = check_brokers(merged, 'brokers')
        if not any(c['enabled'] for c in confs):
            raise ValueError('switch on at least one broker')
        with self.db() as conn:
            conn.execute("INSERT OR REPLACE INTO hb_settings (key, value) VALUES ('brokers', ?)", (json.dumps(confs),))
            conn.commit()
        self._swap(confs, 'edgeshell')
        return self.brokers_view()

    def clear_brokers(self):
        """Forget the list EdgeShell sent: back to the environment's brokers."""
        with self.db() as conn:
            conn.execute("DELETE FROM hb_settings WHERE key = 'brokers'")
            conn.commit()
        confs, self.config_error = brokers_from_env()
        self._swap(confs, 'environment')
        return self.brokers_view()

    def _swap(self, confs, source):
        """Stop the brokers no longer wanted, keep the ones that did not change, start the new ones."""
        keep = {broker_key(link.conf) + (link.conf['username'], link.conf['password'], link.conf['tls']): link
                for link in self.links}
        links, stop = [], list(self.links)
        for c in confs:
            if not c['enabled']:
                continue
            link = keep.get(broker_key(c) + (c['username'], c['password'], c['tls']))
            if link is not None:
                link.conf, link.label = dict(c), c['name'] or c['host']
                stop.remove(link)
            else:
                link = Link(self, c)
                if self._factory is not None and self.enabled:
                    try:
                        link.connect()
                    except Exception as e:
                        link._down(f'could not start the connection: {type(e).__name__}: {e}')
            links.append(link)
        with self.lock:
            self.confs, self.source, self.links = confs, source, links
        for link in stop:
            for step in ('loop_stop', 'disconnect'):
                try:
                    getattr(link.client, step)()
                except Exception:                   # nosec B110 - a client being dropped may already be dead
                    pass
            link.client = None
        self.incident('brokers changed', 'listening on ' + (', '.join(link.label for link in links) or 'none'))

    def loop_alive(self):
        """Whether the network thread of at least one broker's client runs."""
        return any(link.client is not None and link.loop_alive() for link in self.links)

    def check(self):
        """The watchdog: every broker on its own (a broker that is down never disturbs the others)."""
        if not self.enabled:
            return
        now = self.clock()
        for link in self.links:
            if link.client is None and link.down_since is None:
                continue                            # not started
            try:
                link.check(now)
            except Exception as e:
                print(f'heartbeat watchdog ({link.label}): {type(e).__name__}: {e}', flush=True)

    def recover(self, link=None):
        """Replace one broker's MQTT client (the first broker when none is named)."""
        (link or self.links[0]).recover()

    def health(self):
        """What /api/heartbeat/status and /api/health report. The receiver is healthy
        while at least one broker is; it is down since the last broker went down."""
        now = self.clock()
        brokers = [link.health() for link in self.links]
        healthy = (not self.enabled) or any(b['healthy'] for b in brokers)
        down = [link for link in self.links if not link.healthy()]
        since = [link.down_since for link in down if link.down_since is not None]
        down_since = max(since) if since and not healthy else None
        down_for = round(now - down_since) if down_since is not None else 0
        if healthy:
            reason = ''
        elif len(self.links) == 1:
            reason = self.links[0].reason
        else:
            reason = '; '.join(f'{link.label}: {link.reason}' for link in down)
        recovered = [link.last_recovery_at for link in self.links if link.last_recovery_at is not None]
        return {
            'enabled': self.enabled, 'healthy': healthy, 'connected': self.connected,
            'loop_alive': self.loop_alive(),
            'reason': reason,
            'down_since': down_since,
            'down_seconds': down_for,
            'failing': bool(self.enabled and not healthy and down_for >= self.unhealthy_after),
            'last_message_at': self.last_message_at,
            'last_error': self.last_error, 'last_error_at': self.last_error_at, 'errors': self.errors,
            'recoveries': self.recoveries, 'last_recovery_at': max(recovered) if recovered else None,
            'brokers': brokers,
        }

    def _housekeeping(self):
        last_prune = 0
        while True:
            time.sleep(20)
            try:
                self.check()
            except Exception as e:
                print(f'heartbeat watchdog: {type(e).__name__}: {e}', flush=True)
            try:
                if self.connected:
                    self.resubscribe()
                self.refresh_silent()
                if time.time() - last_prune > 3600:
                    self.prune()
                    last_prune = time.time()
            except Exception as e:
                print(f'heartbeat housekeeping: {type(e).__name__}: {e}', flush=True)

    def refresh_silent(self):
        """Record nodes that went silent (no heartbeat and no will)."""
        now = self.clock()
        with self.lock, self.db() as conn:
            for name in list(self.tracker.nodes):
                status = self.tracker.status(name, now=now, stale_after=self.stale)
                row = conn.execute('SELECT status, binned_at FROM hb_nodes WHERE name = ?', (name,)).fetchone()
                if row and row['status'] != status and not row['binned_at']:
                    conn.execute('UPDATE hb_nodes SET status = ? WHERE name = ?', (status, name))
                    conn.execute('INSERT INTO hb_events (name, status, at) VALUES (?, ?, ?)', (name, status, now))
            conn.commit()

    def prune(self):
        cutoff = self.clock() - self.keep_days * 86400
        with self.db() as conn:
            conn.execute('DELETE FROM hb_minutes WHERE minute < ?', (int(cutoff // 60),))
            conn.execute('DELETE FROM hb_events WHERE at < ?', (cutoff,))
            conn.execute('DELETE FROM hb_beats WHERE t < ?', (self.clock() - self.beats_hours * 3600,))
            conn.commit()
        old = [r['name'] for r in self._binned_rows() if r['binned_at'] < self.clock() - self.bin_days * 86400]
        if old:
            self.delete_forever(old)

    # ------------------------------------------------------------------ recycle bin
    def _binned_rows(self):
        with self.db() as conn:
            return conn.execute('SELECT * FROM hb_nodes WHERE binned_at IS NOT NULL ORDER BY binned_at DESC').fetchall()

    def bin(self, names):
        """Move nodes to the recycle bin: hidden everywhere, still verified, nothing stored."""
        now = self.clock()
        with self.db() as conn:
            n = sum(conn.execute('UPDATE hb_nodes SET binned_at = ?, came_back_at = NULL WHERE name = ? AND binned_at IS NULL',
                                 (now, name)).rowcount for name in names)
            conn.commit()
        return n

    def restore(self, names):
        with self.db() as conn:
            n = sum(conn.execute('UPDATE hb_nodes SET binned_at = NULL, came_back_at = NULL WHERE name = ? '
                                 'AND binned_at IS NOT NULL', (name,)).rowcount for name in names)
            conn.commit()
        return n

    def delete_forever(self, names):
        """Only nodes in the bin: their heartbeats, minutes, events and the node itself."""
        gone = 0
        with self.db() as conn:
            for name in names:
                row = conn.execute('SELECT rowid FROM hb_nodes WHERE name = ? AND binned_at IS NOT NULL', (name,)).fetchone()
                if not row:
                    continue
                conn.execute('DELETE FROM hb_beats WHERE node = ?', (row[0],))
                conn.execute('DELETE FROM hb_minutes WHERE name = ?', (name,))
                conn.execute('DELETE FROM hb_events WHERE name = ?', (name,))
                conn.execute('DELETE FROM hb_nodes WHERE rowid = ?', (row[0],))
                self.tracker.nodes.pop(name, None)
                self.last_rx.pop(name, None)
                self.seen.pop(name, None)
                gone += 1
            conn.commit()
        return gone

    def binned(self):
        now = self.clock()
        return [{'name': r['name'], 'binned_at': r['binned_at'], 'came_back_at': r['came_back_at'],
                 'last_seen': r['last_seen'], 'agent_version': r['version'],
                 'days_left': max(0, round(self.bin_days - (now - r['binned_at']) / 86400, 1))}
                for r in self._binned_rows()]

    # ------------------------------------------------------------------ API data
    def nodes(self):
        now = self.clock()
        with self.db() as conn:
            rows = conn.execute('SELECT * FROM hb_nodes WHERE binned_at IS NULL ORDER BY name').fetchall()
        out = []
        for r in rows:
            out.append({'name': r['name'],
                        'status': self.tracker.status(r['name'], now=now, stale_after=self.stale) or r['status'],
                        'last_seen': r['last_seen'], 'since': r['since'], 'lwt_at': r['lwt_at'],
                        'agent_version': r['version']})
        return out

    def minutes(self, since, until=None):
        until = until if until is not None else self.clock()
        with self.db() as conn:
            rows = conn.execute('SELECT name, minute FROM hb_minutes WHERE minute >= ? AND minute < ? ORDER BY name, minute',
                                (int(since // 60), int(until // 60) + 1)).fetchall()
        out = {}
        for r in rows:
            out.setdefault(r['name'], []).append(r['minute'] * 60)
        return out

    def events(self, since, limit=1000):
        with self.db() as conn:
            rows = conn.execute('SELECT id, name, status, at FROM hb_events WHERE at >= ? ORDER BY id LIMIT ?',
                                (since, limit)).fetchall()
        return [dict(r) for r in rows]

    def node_names(self):
        with self.db() as conn:
            return [r['name'] for r in conn.execute('SELECT name FROM hb_nodes WHERE binned_at IS NULL ORDER BY name')]

    def beats(self, name, since, until):
        with self.db() as conn:
            rows = conn.execute('SELECT b.t, b.kind, b.lag FROM hb_beats b JOIN hb_nodes n ON n.rowid = b.node '
                                'WHERE n.name = ? AND b.t >= ? AND b.t <= ? ORDER BY b.t LIMIT 200000',
                                (name, since, until)).fetchall()
        return [(r['t'], r['kind'], r['lag']) for r in rows]

    def node_events(self, name, since, until):
        with self.db() as conn:
            before = conn.execute('SELECT status, at FROM hb_events WHERE name = ? AND at < ? ORDER BY at DESC LIMIT 1',
                                  (name, since)).fetchone()
            rows = conn.execute('SELECT status, at FROM hb_events WHERE name = ? AND at >= ? AND at <= ? ORDER BY at',
                                (name, since, until)).fetchall()
        return ([dict(before)] if before else []) + [dict(r) for r in rows]

    def history(self, name, rng, now=None, since=None, until=None):
        """Chart data and figures for one node over a range ('1m' to '30d'), or over
        any period: since and until in Unix seconds, until at most now (range 'custom')."""
        now = self.clock() if now is None else now
        real_now = now
        if since is not None and until is not None:
            until = min(float(until), now)
            since = float(since)
            rng, span = 'custom', until - since
            if not MIN_PERIOD <= span <= MAX_PERIOD:
                raise ValueError('the period must be between 1 minute and %d days' % (MAX_PERIOD // 86400))
            now = until                               # the chart ends where the period ends
        else:
            span = RANGES[rng]
            since = now - span
        live = now >= real_now - 120                 # a period that ends now shows the outage going on
        out = {'node': name, 'range': rng, 'since': since, 'until': now,
               'events': self.node_events(name, since, now)}
        # every heartbeat is kept beats_hours: a period older than that is drawn by the hour
        detailed = span <= 86400 and self.beats_hours * 3600 >= min(span, 3600) \
            and (rng != 'custom' or since >= real_now - self.beats_hours * 3600)
        if detailed:
            beats = self.beats(name, since, now)
            # breaks are measured between heartbeats; a last will inside an outage does not split it
            alive = [b[0] for b in beats if b[1] != KINDS['lwt']]
            gaps = [b - a for a, b in zip(alive, alive[1:])]
            typical = sorted(gaps)[len(gaps) // 2] if gaps else None
            limit = break_limit(typical)
            breaks = []
            for a, b in zip(alive, alive[1:]):
                if b - a > limit:
                    br = {'from': a, 'to': b, 'seconds': round(b - a, 1)}
                    lwt = next((t for t, k, _ in beats if k == KINDS['lwt'] and a < t < b), None)
                    if lwt:
                        br['lwt_at'] = lwt
                    breaks.append(br)
            current = self.current_break(name, alive[-1] if alive else None, limit, now) if live else None
            if current:
                breaks.append(current)
            lags = [b[2] for b in beats if b[2] is not None]
            out.update(kind='beats', points=[[round(t, 3), k, lag] for t, k, lag in beats],
                       interval=round(typical, 1) if typical else None, breaks=breaks,
                       received=sum(1 for b in beats if b[1] != KINDS['lwt']),
                       lag_ms=round(1000 * sorted(lags)[len(lags) // 2]) if lags else None,
                       longest_break=max((b['seconds'] for b in breaks), default=0), current_break=current)
        else:
            minutes = set(self.minutes(since, now).get(name, []))
            first = int(since // 3600) * 3600
            buckets = []
            for h in range(first, int(now) + 1, 3600):
                total = len([m for m in range(h, h + 3600, 60) if since <= m <= now])
                up = len([m for m in range(h, h + 3600, 60) if m in minutes])
                buckets.append([h, up, total])
            out.update(kind='hours', points=buckets,
                       current_break=self.current_break(name, None, break_limit(None), now) if live else None)
        mins = self.minutes(since, now).get(name, [])
        total = max(int(span // 60), 1)
        out['uptime'] = round(100.0 * min(len(mins), total) / total, 2)
        return out

    def current_break(self, name, last_beat, limit, now):
        """The outage still going on, or None. It starts at the node's last heartbeat,
        which may be older than the chart's range (or older than the kept heartbeats)."""
        status = self.tracker.status(name, now=now, stale_after=self.stale)
        with self.db() as conn:
            row = conn.execute('SELECT status, last_seen, lwt_at FROM hb_nodes WHERE name = ?', (name,)).fetchone()
        if row is None:
            return None
        status = status or row['status']
        known = [t for t in (last_beat, row['last_seen']) if t is not None]
        last = max(known) if known else row['lwt_at']    # only a last will was ever heard
        if last is None or status == 'online' or (status is None and now - last <= limit):
            return None
        br = {'from': last, 'to': None, 'seconds': round(now - last, 1), 'status': status or 'silent'}
        if row['lwt_at'] and row['lwt_at'] >= last and status == 'offline':
            br['lwt_at'] = row['lwt_at']
        return br

    def export_csv(self, names, since, until, what):
        """CSV text for some nodes: every heartbeat, the online minutes, or the status changes."""
        buf = io.StringIO()
        w = csv.writer(buf)
        if what == 'beats':
            w.writerow(['node', 'time_utc', 'unix_time', 'kind', 'delay_ms'])
            for name in names:
                for t, k, lag in self.beats(name, since, until):
                    w.writerow([csv_cell(name), iso(t), f'{t:.3f}', KIND_NAMES.get(k, ''),
                                '' if lag is None else round(lag * 1000)])
        elif what == 'minutes':
            w.writerow(['node', 'minute_utc', 'unix_time'])
            mins = self.minutes(since, until)
            for name in names:
                for m in mins.get(name, []):
                    w.writerow([csv_cell(name), iso(m), m])
        else:
            w.writerow(['node', 'time_utc', 'unix_time', 'status'])
            for name in names:
                for e in self.node_events(name, since, until):
                    if e['at'] >= since:
                        w.writerow([csv_cell(name), iso(e['at']), f"{e['at']:.3f}", csv_cell(e['status'])])
        return buf.getvalue()

    def token_ok(self, header):
        token = os.getenv('HEARTBEAT_API_TOKEN', '')
        if len(token) < 32 or not header or not header.startswith('Bearer '):
            return False
        return hmac.compare_digest(header[7:].strip().encode(), token.encode())

    @staticmethod
    def config_token_ok(header):
        """HEARTBEAT_CONFIG_TOKEN (1.10): the only credential that may change the broker
        list. Separate from the read-only HEARTBEAT_API_TOKEN; unset means nobody can."""
        token = os.getenv('HEARTBEAT_CONFIG_TOKEN', '')
        if len(token) < 32 or not header or not header.startswith('Bearer '):
            return False
        return hmac.compare_digest(header[7:].strip().encode(), token.encode())


def register(app, get_db, login_ok, client_factory, data_dir=None):
    """Add the read-only API to the Flask app and return the receiver."""
    from flask import jsonify, request

    from flask import Response

    rx = Receiver(get_db, key_file=os.path.join(data_dir, 'heartbeat_master_key') if data_dir else None)
    bad_tokens = {}                     # client address -> failure times (lockout)
    bad_lock = threading.Lock()

    def client():
        try:
            from security import client_ip
        except ImportError:             # packaged as sensehive.*
            from .security import client_ip
        return client_ip(request)

    def allowed():
        header = request.headers.get('Authorization', '')
        if login_ok() and not header:
            return True
        if not header:
            return False
        now, ip = time.time(), client()
        with bad_lock:
            recent = [t for t in bad_tokens.get(ip, []) if now - t < 900]
            if len(recent) >= 20:                     # 20 wrong tokens in 15 minutes: refused for a while
                bad_tokens[ip] = recent
                return False
            if rx.token_ok(header):
                return True
            recent.append(now)
            bad_tokens[ip] = recent
            if len(bad_tokens) > 10000:               # bounded memory under a spray from many addresses
                bad_tokens.clear()
        return login_ok()

    def number(name, default):
        try:
            v = float(request.args.get(name, default))
        except (TypeError, ValueError):
            return default
        return v if math.isfinite(v) else default

    def names_param():
        known = rx.node_names()
        raw = request.args.get('nodes', '')
        if raw in ('', 'all'):
            return known
        wanted = [n for n in raw.split(',') if n]
        return [n for n in known if n in set(wanted)]

    @app.route('/api/heartbeat/status')
    def heartbeat_status():
        if not allowed():
            return jsonify({'error': 'Authentication required'}), 401
        return jsonify(dict(rx.health(), rejected=rx.rejected, flooded=rx.flooded, duplicates=rx.duplicates,
                            brokers_source=rx.source,
                            nodes=len(rx.tracker.nodes),
                            incidents=rx.incidents()))

    def config_allowed():
        """The write token for the broker list, with the same lockout as the read token."""
        header = request.headers.get('Authorization', '')
        if not header:
            return False
        now, ip = time.time(), client()
        with bad_lock:
            recent = [t for t in bad_tokens.get(ip, []) if now - t < 900]
            if len(recent) >= 20:
                bad_tokens[ip] = recent
                return False
            if rx.config_token_ok(header):
                return True
            recent.append(now)
            bad_tokens[ip] = recent
        return False

    @app.route('/api/heartbeat/brokers', methods=['GET', 'PUT', 'DELETE'])
    def heartbeat_brokers():
        """The brokers SenseHive listens on (1.10). GET: signed-in users, the read token or the
        config token, never a password. PUT (a new list) and DELETE (back to the environment's
        list): HEARTBEAT_CONFIG_TOKEN only, which EdgeShell holds."""
        if request.method == 'GET':
            if not (allowed() or config_allowed()):
                return jsonify({'error': 'Authentication required'}), 401
            return jsonify(dict(rx.brokers_view(), editable=len(os.getenv('HEARTBEAT_CONFIG_TOKEN', '')) >= 32))
        if not config_allowed():
            return jsonify({'error': 'The broker list is changed from EdgeShell (HEARTBEAT_CONFIG_TOKEN)'}), 401
        try:
            if request.method == 'DELETE':
                view = rx.clear_brokers()
            else:
                data = request.get_json(silent=True) or {}
                view = rx.set_brokers(data.get('brokers'))
        except ValueError as e:
            # The reason goes to the incident log (status, signed-in users), never into the reply
            rx.incident('broker list refused', str(e)[:300])
            return jsonify({'success': False, 'error': 'The broker list is not valid; the reason is in the '
                                                       'heartbeat incidents (/api/heartbeat/status).'}), 400
        return jsonify(dict(view, success=True))

    @app.route('/api/heartbeat/join', methods=['GET', 'POST'])
    def heartbeat_join():
        """A join token for one node (signed-in users only, never the read-only
        token): pasted into the agent's setup.py on the node. GET: is it possible."""
        if not login_ok():
            return jsonify({'error': 'Authentication required'}), 401
        host, port, tls = rx.broker()
        info = {'enabled': rx.enabled, 'fleet': rx.fleet(), 'broker': host, 'port': port, 'tls': tls,
                'agent': 'https://github.com/855princekumar/mqtt-heartbeat-service'}
        if request.method == 'GET':
            return jsonify(info)
        if not rx.enabled:
            return jsonify({'success': False, 'error': 'The heartbeat receiver is off: set HEARTBEAT_MASTER_KEY '
                                                       '(or HEARTBEAT_MASTER_KEY=auto) and restart SenseHive.'}), 409
        data = request.get_json(silent=True) or {}
        bad_name = ('A node name is 1 to 63 letters, digits, dots, dashes or underscores, starting with a '
                    'letter or digit.')
        if 'nodes' in data:                                   # many at once, for a CSV
            nodes = data['nodes']
            if not isinstance(nodes, list) or not 1 <= len(nodes) <= JOIN_BULK_MAX:
                return jsonify({'success': False, 'error': f'Give 1 to {JOIN_BULK_MAX} node names.'}), 400
            names = [n.strip() if isinstance(n, str) else '' for n in nodes]
            bad = [n for n in names if not NODE_NAME.match(n)]
            if bad:
                return jsonify({'success': False, 'error': f'{bad_name} Not valid: {", ".join(bad[:5])[:200]}'}), 400
            if len(set(names)) != len(names):
                return jsonify({'success': False, 'error': 'A node name is listed twice.'}), 400
            known = set(rx.node_names()) | {n['name'] for n in rx.binned()}
            return jsonify({'success': True, 'tokens': [{'node': n, 'token': rx.join(n), 'known': n in known}
                                                        for n in names], **info})
        node = data.get('node')
        if not isinstance(node, str) or not NODE_NAME.match(node.strip()):
            return jsonify({'success': False, 'error': bad_name}), 400
        node = node.strip()
        known = node in rx.node_names() or any(n['name'] == node for n in rx.binned())
        return jsonify({'success': True, 'node': node, 'token': rx.join(node), 'known': known, **info})

    @app.route('/api/heartbeat/bin', methods=['GET', 'POST'])
    def heartbeat_bin():
        """The recycle bin: signed-in users only (never the read-only token)."""
        if not login_ok():
            return jsonify({'error': 'Authentication required'}), 401
        if request.method == 'GET':
            return jsonify({'nodes': rx.binned(), 'days': rx.bin_days})
        data = request.get_json(silent=True) or {}
        names = data.get('names')
        if not isinstance(names, list) or not names or len(names) > 5000 or \
                not all(isinstance(n, str) and 0 < len(n) <= 200 for n in names):
            return jsonify({'success': False, 'error': 'names must be a list of node names'}), 400
        action = data.get('action')
        if action == 'bin':
            n = rx.bin(names)
        elif action == 'restore':
            n = rx.restore(names)
        elif action == 'delete':
            n = rx.delete_forever(names)
        else:
            return jsonify({'success': False, 'error': 'action must be bin, restore or delete'}), 400
        return jsonify({'success': True, 'changed': n})

    @app.route('/api/heartbeat/nodes')
    def heartbeat_nodes():
        if not allowed():
            return jsonify({'error': 'Authentication required'}), 401
        return jsonify({'enabled': rx.enabled, 'connected': rx.connected, 'nodes': rx.nodes() if rx.enabled else []})

    @app.route('/api/heartbeat/minutes')
    def heartbeat_minutes():
        """Minutes (unix seconds) in which each node sent a verified heartbeat."""
        if not allowed():
            return jsonify({'error': 'Authentication required'}), 401
        since = max(number('since', rx.clock() - 3600), rx.clock() - rx.keep_days * 86400)
        return jsonify({'since': since, 'minutes': rx.minutes(since) if rx.enabled else {}})

    @app.route('/api/heartbeat/events')
    def heartbeat_events():
        if not allowed():
            return jsonify({'error': 'Authentication required'}), 401
        return jsonify({'events': rx.events(number('since', 0), limit=1000) if rx.enabled else []})

    @app.route('/api/heartbeat/history')
    def heartbeat_history():
        """One node's heartbeats, breaks and uptime over 1m, 1h, 1d, 7d or 30d,
        or between since and until (Unix seconds, 1.9.1)."""
        if not allowed():
            return jsonify({'error': 'Authentication required'}), 401
        name, rng = request.args.get('node', ''), request.args.get('range', '1h')
        custom = 'since' in request.args or 'until' in request.args
        if custom:
            since, until = number('since', None), number('until', None)
            if since is None or until is None:
                return jsonify({'error': 'give both since and until (Unix seconds)'}), 400
        elif rng not in RANGES:
            return jsonify({'error': 'range must be one of ' + ', '.join(RANGES)}), 400
        if not rx.enabled or name not in rx.node_names():
            return jsonify({'error': 'Unknown node'}), 404
        if custom:
            try:
                return jsonify(rx.history(name, None, since=since, until=until))
            except ValueError:
                return jsonify({'error': 'the period must be between 1 minute and %d days' % (MAX_PERIOD // 86400)}), 400
        return jsonify(rx.history(name, rng))

    @app.route('/api/heartbeat/export.csv')
    def heartbeat_export():
        """CSV of beats, minutes or events for nodes=a,b (or all) between since and until."""
        if not allowed():
            return jsonify({'error': 'Authentication required'}), 401
        what = request.args.get('what', 'beats')
        if what not in CSV_KINDS:
            return jsonify({'error': 'what must be one of ' + ', '.join(CSV_KINDS)}), 400
        now = rx.clock()
        until = min(number('until', now), now)
        since = max(number('since', now - 86400), now - rx.keep_days * 86400)
        names = names_param() if rx.enabled else []
        if not names:
            return jsonify({'error': 'No matching nodes'}), 404
        body = rx.export_csv(names, since, until, what)
        stamp = time.strftime('%Y%m%d-%H%M', time.gmtime(now))
        label = names[0] if len(names) == 1 else f'{len(names)}-nodes'
        safe = ''.join(ch if ch.isalnum() or ch in '-_.' else '_' for ch in label)[:60]
        return Response(body, mimetype='text/csv', headers={
            'Content-Disposition': f'attachment; filename=heartbeats-{what}-{safe}-{stamp}.csv',
            'Cache-Control': 'no-store'})

    return rx
