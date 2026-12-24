"""Listening on several heartbeat brokers at once (1.9).

Nodes fail over between brokers one at a time, so SenseHive listens on all of them:
one MQTT client per broker, each with its own watchdog, all feeding one state.
A message heard over two brokers counts once; a broken broker never disturbs the others."""
import json
import time

import pytest

import heartbeat
from test_heartbeat import MASTER, TOKEN, api, sealed
from test_heartbeat_health import FakePaho, Loop

SECRET = 'pw-Very-Secret-4711'
TWO = json.dumps([
    {'host': 'mqtt-a.example.com', 'port': 8883, 'tls': True, 'name': 'primary',
     'username': 'hive', 'password': SECRET},
    {'host': 'mqtt-b.example.com', 'port': 443, 'tls': True, 'transport': 'websockets', 'path': '/ws',
     'username': 'hive2', 'password': SECRET + '-b'},
])


class Msg:
    def __init__(self, topic, payload):
        self.topic, self.payload = topic, payload


class FakeWsPaho(FakePaho):
    """FakePaho that also takes a transport and websocket options, and remembers its login."""

    def __init__(self, transport='tcp'):
        super().__init__()
        self.transport, self.ws_path, self.tls, self.login = transport, None, False, None

    def ws_set_options(self, path='/mqtt', headers=None):
        self.ws_path = path

    def tls_set(self, *a, **k):
        self.tls = True

    def username_pw_set(self, user, password=None):
        self.login = (user, password)


@pytest.fixture
def multi(make_app):
    FakePaho.made = []
    sh = make_app(HEARTBEAT_MASTER_KEY=MASTER.hex(), HEARTBEAT_API_TOKEN=TOKEN, HEARTBEAT_BROKERS=TWO)
    r = sh.heartbeat_receiver
    now = [time.time()]
    r.clock = lambda: now[0]
    r.now, r.sh = now, sh
    r._factory = FakeWsPaho
    r._connect()
    return r


def up(link):
    c = link.client
    c.on_connect(c, None, {}, 0)
    return c


def deliver(link, topic, payload):
    """A message as paho hands it to one broker's client."""
    return link.client.on_message(link.client, None, Msg(topic, payload))


# ---------------------------------------------------------------- the setting

def test_brokers_are_parsed_with_defaults():
    got = heartbeat.parse_brokers(json.dumps([{'host': 'a.example.com', 'port': 1883},
                                              {'host': '10.0.0.5', 'port': 9001, 'tls': False,
                                               'transport': 'websockets', 'name': 'lab broker'}]))
    assert got[0] == {'name': '', 'host': 'a.example.com', 'port': 1883, 'tls': True, 'transport': 'tcp',
                      'path': '/mqtt', 'username': '', 'password': '', 'enabled': True}
    assert got[1]['transport'] == 'websockets' and got[1]['tls'] is False and got[1]['name'] == 'lab broker'
    assert heartbeat.parse_brokers('') == [] and heartbeat.parse_brokers('  ') == [] and heartbeat.parse_brokers('[]') == []


@pytest.mark.parametrize('value', [
    'not json',
    '{"host": "a.example.com", "port": 1883}',                              # not a list
    json.dumps([{'host': f'b{i}.example.com', 'port': 1883} for i in range(9)]),   # more than 8
    json.dumps(['a.example.com']),
    json.dumps([{'host': 'bad host!', 'port': 1883}]),
    json.dumps([{'host': 'a.example.com'}]),
    json.dumps([{'host': 'a.example.com', 'port': 0}]),
    json.dumps([{'host': 'a.example.com', 'port': 65536}]),
    json.dumps([{'host': 'a.example.com', 'port': '8883'}]),
    json.dumps([{'host': 'a.example.com', 'port': True}]),
    json.dumps([{'host': 'a.example.com', 'port': 1883, 'tls': 'yes'}]),
    json.dumps([{'host': 'a.example.com', 'port': 1883, 'transport': 'udp'}]),
    json.dumps([{'host': 'a.example.com', 'port': 1883, 'path': 'no-slash'}]),
    json.dumps([{'host': 'a.example.com', 'port': 1883, 'colour': 'red'}]),
    json.dumps([{'host': 'a.example.com', 'port': 1883, 'name': '<b>x</b>'}]),
    json.dumps([{'host': 'a.example.com', 'port': 1883}, {'host': 'A.example.com', 'port': 1883}]),
])
def test_a_bad_value_is_refused_without_repeating_it(value):
    with pytest.raises(ValueError) as e:
        heartbeat.parse_brokers(value)
    assert 'HEARTBEAT_BROKERS' in str(e.value)


def test_an_error_never_shows_the_password():
    bad = json.dumps([{'host': 'a.example.com', 'port': 99999, 'password': SECRET}])
    with pytest.raises(ValueError) as e:
        heartbeat.parse_brokers(bad)
    assert SECRET not in str(e.value)
    broken = '[{"host": "a.example.com", "port": 1883, "password": "' + SECRET + '"'      # cut JSON
    with pytest.raises(ValueError) as e:
        heartbeat.parse_brokers(broken)
    assert SECRET not in str(e.value)


@pytest.mark.parametrize('value', ['', '[]'])
def test_unset_or_empty_means_the_single_broker_as_before(make_app, value):
    sh = make_app(HEARTBEAT_MASTER_KEY=MASTER.hex(), HEARTBEAT_BROKERS=value, HEARTBEAT_BROKER='mq.example.com',
                  HEARTBEAT_PORT='1884', HEARTBEAT_TLS='false')
    rx = sh.heartbeat_receiver
    assert [(x.host, x.port, x.tls, x.transport) for x in rx.links] == [('mq.example.com', 1884, False, 'tcp')]
    assert rx.config_error == ''


def test_a_bad_setting_falls_back_to_the_single_broker_and_says_why(make_app, capsys):
    sh = make_app(HEARTBEAT_MASTER_KEY=MASTER.hex(), HEARTBEAT_BROKER='mq.example.com',
                  HEARTBEAT_BROKERS=json.dumps([{'host': 'a.example.com', 'port': 0, 'password': SECRET}]))
    rx = sh.heartbeat_receiver
    assert [(x.host, x.port) for x in rx.links] == [('mq.example.com', 8883)]
    assert 'port must be a number from 1 to 65535' in rx.config_error
    out = capsys.readouterr().out
    assert 'bad setting' in out and 'HEARTBEAT_BROKERS entry 1' in out and SECRET not in out


def test_each_broker_gets_its_own_client_transport_and_login(multi):
    a, b = multi.links
    assert a.client is not b.client
    assert (a.client.transport, a.client.ws_path, a.client.connected_to) == ('tcp', None, ('mqtt-a.example.com', 8883))
    assert (b.client.transport, b.client.ws_path, b.client.connected_to) == ('websockets', '/ws', ('mqtt-b.example.com', 443))
    assert a.client.tls and b.client.tls
    assert a.client.login == ('hive', SECRET) and b.client.login == ('hive2', SECRET + '-b')
    assert a.client.suppress_exceptions and b.client.suppress_exceptions


def test_a_join_token_still_names_one_broker_the_first(multi, monkeypatch):
    assert multi.broker() == ('mqtt-a.example.com', 8883, True)
    monkeypatch.setenv('HEARTBEAT_NODE_BROKER', 'public.example.com:8884')
    assert multi.broker() == ('public.example.com', 8884, True)


# ---------------------------------------------------------------- merging

def test_the_same_heartbeat_over_two_brokers_counts_once(multi):
    a, b = multi.links
    up(a)
    up(b)
    birth = sealed(kind='birth')
    assert deliver(a, *birth) is True
    assert deliver(b, *birth) is False                     # the copy over the second broker
    assert (multi.duplicates, multi.rejected, multi.flooded) == (1, 0, 0)
    multi.now[0] += 5
    beat = sealed(t=multi.now[0], s=time.time() - 30)
    assert deliver(b, *beat) is True                       # the node failed over: B first this time
    assert deliver(a, *beat) is False
    assert (multi.duplicates, multi.rejected, multi.flooded) == (2, 0, 0)
    with multi.db() as conn:
        assert conn.execute('SELECT COUNT(*) FROM hb_beats').fetchone()[0] == 2
        assert conn.execute('SELECT COUNT(*) FROM hb_events').fetchone()[0] == 1
    assert (a.messages, b.messages) == (2, 2)
    st = api(multi.sh, '/api/heartbeat/status').get_json()
    assert st['duplicates'] == 2 and st['rejected'] == 0 and st['nodes'] == 1


def test_a_replay_over_the_same_broker_is_still_rejected(multi):
    a, b = multi.links
    up(a)
    up(b)
    msg = sealed(kind='birth')
    assert deliver(a, *msg) is True
    assert deliver(a, *msg) is False
    assert (multi.duplicates, multi.rejected) == (0, 1)


def test_a_fast_heartbeat_from_another_message_is_still_flooding(multi):
    a, b = multi.links
    up(a)
    up(b)
    s = time.time() - 30
    assert deliver(a, *sealed(t=multi.now[0], s=s))
    assert not deliver(b, *sealed(t=multi.now[0] + 0.5, s=s))     # a new message, too soon
    assert (multi.duplicates, multi.flooded) == (0, 1)


def test_strangers_are_rejected_on_any_broker(multi):
    a, b = multi.links
    up(b)
    assert deliver(b, 'a/b', b'junk') is False
    assert (multi.rejected, multi.duplicates) == (1, 0)


# ---------------------------------------------------------------- health

def test_one_broker_down_keeps_the_receiver_connected_and_healthy(multi):
    a, b = multi.links
    up(a)
    cb = up(b)
    cb.on_disconnect(cb, None, {}, 7, None)
    h = multi.health()
    assert h['connected'] is True and h['healthy'] is True and h['reason'] == ''
    by_name = {x['name']: x for x in h['brokers']}
    assert set(by_name) == {'primary', 'mqtt-b.example.com'}
    assert by_name['primary']['connected'] and by_name['primary']['healthy'] and by_name['primary']['reason'] == ''
    gone = by_name['mqtt-b.example.com']
    assert not gone['connected'] and not gone['healthy'] and 'disconnected from the broker' in gone['reason']
    assert (gone['port'], gone['transport'], gone['tls']) == (443, 'websockets', True)
    st = api(multi.sh, '/api/heartbeat/status').get_json()
    assert st['connected'] is True and st['healthy'] is True and len(st['brokers']) == 2
    assert api(multi.sh, '/api/heartbeat/nodes').get_json()['connected'] is True
    assert multi.sh.app.test_client().get('/api/health').status_code == 200


def test_all_brokers_down_names_each_one(multi):
    a, b = multi.links
    for link in (a, b):
        c = up(link)
        c.on_disconnect(c, None, {}, 7, None)
    h = multi.health()
    assert h['connected'] is False and h['healthy'] is False
    assert 'primary: disconnected' in h['reason'] and 'mqtt-b.example.com: disconnected' in h['reason']
    assert api(multi.sh, '/api/heartbeat/nodes').get_json()['connected'] is False


def test_passwords_never_appear_in_status_logs_or_incidents(multi, capsys):
    a, b = multi.links
    up(a)
    b.client._thread = Loop(False)
    multi.check()
    multi.now[0] += multi.recover_after
    multi.check()                                          # a rebuild: printed and kept as an incident
    text = api(multi.sh, '/api/heartbeat/status').get_data(as_text=True)
    assert SECRET not in text and 'password' not in text and 'username' not in text
    assert 'hive' not in json.dumps(json.loads(text)['brokers'])
    assert SECRET not in capsys.readouterr().out
    assert SECRET not in json.dumps(multi.incidents()) and SECRET not in repr(b)


def test_recovering_one_broker_leaves_the_other_alone(multi):
    a, b = multi.links
    ca, cb = up(a), up(b)
    cb._thread = Loop(False)                               # B's network thread died
    multi.check()
    assert a.healthy() and not b.healthy() and 'network loop stopped' in b.reason
    multi.now[0] += multi.recover_after
    multi.check()
    assert b.recoveries == 1 and b.client is not cb and cb.stopped
    assert a.recoveries == 0 and a.client is ca and not ca.stopped and a.connected
    inc = multi.incidents()
    assert inc[0]['kind'] == 'recovering' and inc[0]['detail'].startswith('mqtt-b.example.com: ')
    up(b)
    assert b.healthy() and b.client.subs and multi.incidents()[0]['kind'] == 'restored'
    assert multi.recoveries == 1


def test_an_idle_spare_broker_is_not_rebuilt_while_another_hears_the_fleet(multi):
    a, b = multi.links
    up(a)
    up(b)
    s = multi.now[0] - 30
    for _ in range(4):                                      # the fleet talks over A only
        multi.now[0] += multi.quiet_after / 2
        assert deliver(a, *sealed(t=multi.now[0], s=s))
        multi.check()
    assert a.healthy() and b.healthy() and multi.recoveries == 0


def test_each_broker_reports_its_own_duplicates_and_last_message_age(multi):
    """What the dashboard's Brokers panel shows: per broker, the copies it heard of
    messages already taken over another broker, and how long ago its last message came
    (on the server's clock). Never a login."""
    a, b = multi.links
    up(a)
    up(b)
    st = api(multi.sh, '/api/heartbeat/status').get_json()
    for broker in st['brokers']:
        assert broker['last_message_seconds'] is None and broker['messages'] == 0 and broker['duplicates'] == 0
    birth = sealed(kind='birth')
    assert deliver(a, *birth) is True
    assert deliver(b, *birth) is False                     # a copy: counted on B, the broker that heard it again
    multi.now[0] += 42
    st = api(multi.sh, '/api/heartbeat/status').get_json()
    by_name = {x['name']: x for x in st['brokers']}
    primary, second = by_name['primary'], by_name['mqtt-b.example.com']
    assert (primary['duplicates'], second['duplicates'], st['duplicates']) == (0, 1, 1)
    assert (primary['messages'], second['messages']) == (1, 1)
    assert primary['last_message_seconds'] == 42 and second['last_message_seconds'] == 42
    assert all(set(x).isdisjoint({'username', 'password'}) for x in st['brokers'])
    assert SECRET not in json.dumps(st)
