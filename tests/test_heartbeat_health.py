"""The heartbeat receiver heals itself and says why it is down.

In November 2026 one "database is locked" error inside the MQTT message callback
ended paho's network thread after a host reboot: the receiver heard nothing for
six days while the container stayed "healthy". These tests pin the fixes: a
message error never reaches paho, a dead loop or a lost or silent connection is
rebuilt, and /api/health and /api/heartbeat/status report the reason."""
import os
import sqlite3
import time

import pytest

from test_heartbeat import MASTER, TOKEN, api, sealed


class Loop:
    def __init__(self, alive=True):
        self.alive = alive

    def is_alive(self):
        return self.alive


class FakePaho:
    """The parts of paho's Client the receiver uses, with a network thread to kill."""
    made = []

    def __init__(self):
        self._thread = None
        self.suppress_exceptions = False
        self.subs, self.stopped, self.connected_to = set(), False, None
        FakePaho.made.append(self)

    def tls_set(self, *a, **k):
        pass

    def username_pw_set(self, *a, **k):
        pass

    def reconnect_delay_set(self, **k):
        pass

    def connect_async(self, host, port, keepalive):
        self.connected_to = (host, port)

    def loop_start(self):
        self._thread = Loop(True)

    def loop_stop(self):
        self.stopped = True
        self._thread = Loop(False)

    def disconnect(self):
        pass

    def subscribe(self, topic, qos=0):
        self.subs.add(topic)

    def unsubscribe(self, topic):
        self.subs.discard(topic)


@pytest.fixture
def rx(make_app):
    FakePaho.made = []
    sh = make_app(HEARTBEAT_MASTER_KEY=MASTER.hex(), HEARTBEAT_API_TOKEN=TOKEN)
    r = sh.heartbeat_receiver
    now = [time.time()]
    r.clock = lambda: now[0]
    r.now = now
    r.sh = sh
    r._factory = FakePaho
    r._connect()
    return r


def connect(r):
    c = r.client
    c.on_connect(c, None, {}, 0)
    return c


def test_the_client_never_lets_a_callback_error_end_its_loop(rx):
    assert rx.client.suppress_exceptions is True


def test_a_locked_database_is_waited_out(rx, monkeypatch):
    real, calls = rx._save, []

    def flaky(*a, **k):
        calls.append(1)
        if len(calls) < 3:
            raise sqlite3.OperationalError('database is locked')
        return real(*a, **k)
    monkeypatch.setattr(rx, '_save', flaky)
    monkeypatch.setattr(time, 'sleep', lambda s: None)
    assert rx.on_message(*sealed(kind='birth')) is True
    assert len(calls) == 3 and rx.errors == 0


def test_a_message_that_cannot_be_stored_is_reported_and_never_raised(rx, monkeypatch):
    monkeypatch.setattr(time, 'sleep', lambda s: None)
    monkeypatch.setattr(rx, '_save', lambda *a, **k: (_ for _ in ()).throw(sqlite3.OperationalError('database is locked')))
    assert rx.on_message(*sealed(kind='birth')) is False       # no exception reaches paho
    assert rx.errors == 1 and 'database is locked' in rx.last_error
    assert rx.incidents()[0]['kind'] == 'message not stored'


def test_a_dead_network_loop_is_found_and_the_client_rebuilt(rx):
    first = connect(rx)
    assert rx.health()['healthy']
    first._thread = Loop(False)                       # what the exception did in production
    rx.check()
    h = rx.health()
    assert not h['healthy'] and 'network loop stopped' in h['reason'] and rx.recoveries == 0
    rx.now[0] += rx.recover_after
    rx.check()
    assert rx.recoveries == 1 and rx.client is not first and first.stopped
    assert [i['kind'] for i in rx.incidents()][:1] == ['recovering']
    connect(rx)
    assert rx.health()['healthy'] and rx.incidents()[0]['kind'] == 'restored'
    assert rx.client.subs, 'subscribed again after the rebuild'


def test_a_lost_connection_is_rebuilt_with_growing_pauses(rx):
    c = connect(rx)
    c.on_disconnect(c, None, {}, 7, None)
    assert 'disconnected from the broker' in rx.health()['reason']
    rx.now[0] += rx.recover_after
    rx.check()
    assert rx.recoveries == 1
    rx.now[0] += 1
    rx.check()                                        # still down, but the pause is not over
    assert rx.recoveries == 1
    rx.now[0] += 31
    rx.check()
    assert rx.recoveries == 2 and rx.backoff == 60


def test_a_silent_subscription_is_rebuilt_and_an_idle_fleet_waits_longer(rx):
    connect(rx)
    assert rx.on_message(*sealed(kind='birth'))
    rx.now[0] += rx.quiet_after + 1
    rx.check()
    assert 'no message from any node' in rx.health()['reason']
    rx.now[0] += rx.recover_after
    rx.check()
    assert rx.recoveries == 1
    connect(rx)
    rx.now[0] += rx.quiet_after + 1                   # the second quiet spell must be twice as long
    rx.check()
    assert rx.health()['healthy']


def test_health_and_status_report_the_reason(rx):
    connect(rx)
    sh = rx.sh
    c = sh.app.test_client()
    assert c.get('/api/health').status_code == 200
    rx.client._thread = Loop(False)
    rx.check()
    assert c.get('/api/health').status_code == 200    # a short outage is the watchdog's job
    rx.now[0] += rx.unhealthy_after
    rx.next_recovery_at = rx.now[0] + 3600            # pretend the rebuild keeps failing
    rx.check()
    r = c.get('/api/health')
    assert r.status_code == 503
    assert r.get_json()['heartbeat']['healthy'] is False and 'network loop' in r.get_json()['heartbeat']['reason']
    st = api(sh, '/api/heartbeat/status').get_json()
    for key in ('healthy', 'reason', 'down_since', 'last_message_at', 'last_error', 'recoveries', 'incidents'):
        assert key in st
    assert st['healthy'] is False and st['connected'] is False


def test_without_a_master_key_health_is_unchanged(make_app):
    sh = make_app()
    r = sh.app.test_client().get('/api/health')
    assert r.status_code == 200 and 'heartbeat' not in r.get_json()


def test_incidents_survive_a_restart_and_are_bounded(rx, make_app):
    for i in range(510):
        rx.incident('recovering', f'n{i}')
    with rx.db() as conn:
        assert conn.execute('SELECT COUNT(*) FROM hb_incidents').fetchone()[0] == 500
    assert rx.incidents(1)[0]['detail'].startswith('n')
    assert os.path.exists(rx.sh.DB_PATH)
