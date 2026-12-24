"""The broker list changed from EdgeShell (1.10): PUT /api/heartbeat/brokers with
HEARTBEAT_CONFIG_TOKEN. SenseHive keeps the list, listens on the brokers switched on,
never sends a password back, and keeps a password it already has when none is sent."""
import json

import pytest

from test_heartbeat import MASTER, TOKEN
from test_heartbeat_multi_broker import SECRET, TWO, FakeWsPaho, multi  # noqa: F401  (fixture)

CONFIG = 'c' * 40


def call(sh, method, body=None, token=CONFIG):
    c = sh.app.test_client()
    return c.open('/api/heartbeat/brokers', method=method, json=body,
                  headers={'Authorization': f'Bearer {token}'} if token else {})


@pytest.fixture
def hive(make_app, monkeypatch):
    sh = make_app(HEARTBEAT_MASTER_KEY=MASTER.hex(), HEARTBEAT_API_TOKEN=TOKEN, HEARTBEAT_BROKERS=TWO,
                  HEARTBEAT_CONFIG_TOKEN=CONFIG)
    rx = sh.heartbeat_receiver
    rx._factory = FakeWsPaho
    rx._connect()
    return sh


NEW = [{'host': 'mqtt-a.example.com', 'port': 8883, 'tls': True, 'name': 'primary', 'username': 'hive'},
       {'host': 'broker.emqx.io', 'port': 8883, 'tls': True, 'name': 'EMQX'},
       {'host': 'mqtt-b.example.com', 'port': 443, 'tls': True, 'transport': 'websockets', 'path': '/ws',
        'username': 'hive2', 'enabled': False}]


def test_the_list_is_read_without_passwords(hive):
    for tok in (TOKEN, CONFIG):
        d = call(hive, 'GET', token=tok).get_json()
        assert d['source'] == 'environment' and len(d['brokers']) == 2 and d['editable'] is True
        assert SECRET not in json.dumps(d) and d['brokers'][0]['has_password'] is True
    assert call(hive, 'GET', token=None).status_code == 401


def test_only_the_config_token_changes_it(hive):
    assert call(hive, 'PUT', {'brokers': NEW}, token=TOKEN).status_code == 401       # the read token cannot
    assert call(hive, 'PUT', {'brokers': NEW}, token=None).status_code == 401
    assert call(hive, 'DELETE', token=TOKEN).status_code == 401
    assert hive.heartbeat_receiver.source == 'environment'


def test_a_new_list_is_used_kept_and_keeps_passwords_not_sent(hive, make_app, tmp_path):
    rx = hive.heartbeat_receiver
    old_a = rx.links[0]
    d = call(hive, 'PUT', {'brokers': NEW}).get_json()
    assert d['success'] and d['source'] == 'edgeshell'
    assert [(b['host'], b['enabled']) for b in d['brokers']] == [
        ('mqtt-a.example.com', True), ('broker.emqx.io', True), ('mqtt-b.example.com', False)]
    assert [link.host for link in rx.links] == ['mqtt-a.example.com', 'broker.emqx.io']   # off: not listened on
    assert rx.links[0] is old_a                                  # unchanged broker: same connection, no gap
    assert rx.links[0].conf['password'] == SECRET                # kept: no password was sent
    assert rx.links[1].client.connected_to == ('broker.emqx.io', 8883)
    assert SECRET not in json.dumps(d)
    # kept across a restart
    again = make_app(db_file=tmp_path / 'test.db', HEARTBEAT_MASTER_KEY=MASTER.hex(), HEARTBEAT_BROKERS=TWO,
                     HEARTBEAT_CONFIG_TOKEN=CONFIG).heartbeat_receiver
    assert again.source == 'edgeshell' and [link.host for link in again.links] == ['mqtt-a.example.com', 'broker.emqx.io']


def test_a_changed_password_makes_a_new_connection(hive):
    rx = hive.heartbeat_receiver
    old_a = rx.links[0]
    body = [dict(NEW[0], password='another-one-123')]
    call(hive, 'PUT', {'brokers': body})
    assert rx.links[0] is not old_a and rx.links[0].client.login == ('hive', 'another-one-123')
    assert old_a.client is None                                  # the old connection was closed


@pytest.mark.parametrize('body', [{'brokers': []}, {'brokers': [dict(NEW[1], enabled=False)]},
                                  {'brokers': 'x'}, {'brokers': [{'host': 'bad host', 'port': 1}]}, {}])
def test_a_bad_list_changes_nothing(hive, body):
    rx = hive.heartbeat_receiver
    before = [link.host for link in rx.links]
    r = call(hive, 'PUT', body)
    assert r.status_code == 400 and r.get_json()['success'] is False and 'incidents' in r.get_json()['error']
    assert [link.host for link in rx.links] == before and rx.source == 'environment'
    assert rx.incidents(1)[0]['kind'] == 'broker list refused'


def test_delete_goes_back_to_the_environment(hive):
    call(hive, 'PUT', {'brokers': NEW})
    d = call(hive, 'DELETE').get_json()
    assert d['source'] == 'environment' and [b['host'] for b in d['brokers']] == ['mqtt-a.example.com', 'mqtt-b.example.com']


def test_without_a_config_token_nobody_can_change_it(make_app):
    sh = make_app(HEARTBEAT_MASTER_KEY=MASTER.hex(), HEARTBEAT_API_TOKEN=TOKEN, HEARTBEAT_BROKERS=TWO)
    assert call(sh, 'PUT', {'brokers': NEW}).status_code == 401
    assert call(sh, 'GET', token=TOKEN).get_json()['editable'] is False


def test_join_tokens_name_the_first_broker_switched_on(hive):
    call(hive, 'PUT', {'brokers': [dict(NEW[0], enabled=False), NEW[1]]})
    assert hive.heartbeat_receiver.broker()[0] == 'broker.emqx.io'
