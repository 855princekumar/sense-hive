"""SenseHive's own broker connection (heartbeat.Link, with its TLS settings) to an address, for
edge-redteam's tls pack: it must refuse a broker certificate it should not trust.

    python ci/tls_client.py HOST PORT
"""
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'version-1.0'))

import paho.mqtt.client as mqtt

import heartbeat as hb


class Receiver:
    """What a Link needs from SenseHive's receiver, and nothing else."""

    clock = staticmethod(time.time)

    def _factory(self, transport='tcp'):
        try:
            return mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, transport=transport)
        except AttributeError:                       # paho 1.x
            return mqtt.Client(transport=transport)

    def wanted_topics(self):
        return set()

    def on_message(self, *a, **k):
        pass

    def __getattr__(self, name):                     # anything else a Link touches: a no-op
        return lambda *a, **k: None


def main(host, port):
    link = hb.Link(Receiver(), {'host': host, 'port': int(port), 'tls': True, 'transport': 'tcp', 'path': '/mqtt',
                                'username': '', 'password': '', 'name': 'tls-check'})
    link.connect()                                   # exactly SenseHive's code: tls_set(), then connect
    time.sleep(6)
    if link.client:
        link.client.loop_stop()
    print(link.reason, file=sys.stderr)
    return 0 if link.connected else 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1], sys.argv[2]))
