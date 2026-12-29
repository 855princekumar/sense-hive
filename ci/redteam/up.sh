#!/bin/sh
# Start (or stop) a disposable SenseHive or broker on 127.0.0.1 for edge-redteam.
#
#   ci/redteam/up.sh app [PORT]       SenseHive built from version-1.0 (the image cd.yml ships), default 5000
#   ci/redteam/up.sh broker [PORT]    Mosquitto 2.0 with ci/redteam/mosquitto.conf (login required), default 1883.
#                                     A throwaway login is made and handed to edge-redteam as
#                                     EDGE_REDTEAM_MQTT_USERNAME / _PASSWORD, written to "$GITHUB_ENV"
#                                     in CI or to the file named by REDTEAM_ENV_FILE locally
#   ci/redteam/up.sh down [PORT...]   remove the containers this script started (on those ports)
#
# Only for CI and a local test machine. Both containers publish on 127.0.0.1 only, and
# SenseHive's data broker is pointed at 127.0.0.1 inside its own container, so nothing
# reaches the internet. Passwords and keys are random per start and never printed.
set -eu

MOSQUITTO_IMAGE=eclipse-mosquitto:2.0.20     # the version ci.yml's quick-start jobs use
cd "$(dirname "$0")/../.."

random_hex() { head -c 16 /dev/urandom | od -An -tx1 | tr -d ' \n'; }

wait_port() {
    for _ in $(seq 1 60); do
        if python3 -c "import socket,sys; socket.create_connection(('127.0.0.1', int(sys.argv[1])), 1).close()" "$1" 2>/dev/null \
           || python -c "import socket,sys; socket.create_connection(('127.0.0.1', int(sys.argv[1])), 1).close()" "$1" 2>/dev/null; then
            return 0
        fi
        sleep 1
    done
    echo "nothing answers on 127.0.0.1:$1" >&2
    return 1
}

case "${1:-}" in
app)
    port="${2:-5000}"
    name="sensehive-redteam-app-$port"
    docker build -q -t sensehive:redteam version-1.0 >/dev/null
    docker rm -f "$name" >/dev/null 2>&1 || true
    docker run -d --name "$name" -p "127.0.0.1:$port:5000" \
        -e SECRET_KEY="$(random_hex)$(random_hex)" \
        -e DEFAULT_BROKER_HOST=127.0.0.1 -e SENSEHIVE_FORCE_BROKER=true \
        sensehive:redteam >/dev/null
    wait_port "$port"
    echo "SenseHive on http://127.0.0.1:$port ($name)"
    ;;
broker)
    port="${2:-1883}"
    name="sensehive-redteam-mq-$port"
    docker rm -f "$name" >/dev/null 2>&1 || true
    # a throwaway login, hashed by mosquitto_passwd inside the container; never printed
    mq_password="$(random_hex)"
    env_file="${GITHUB_ENV:-${REDTEAM_ENV_FILE:-}}"
    if [ -n "$env_file" ]; then
        printf 'EDGE_REDTEAM_MQTT_USERNAME=sensehive\nEDGE_REDTEAM_MQTT_PASSWORD=%s\n' "$mq_password" >> "$env_file"
    else
        echo "no GITHUB_ENV or REDTEAM_ENV_FILE: the login is not kept, the mqtt pack can only try anonymously" >&2
    fi
    docker create --name "$name" -p "127.0.0.1:$port:1883" -e MQ_PASSWORD="$mq_password" "$MOSQUITTO_IMAGE" \
        sh -c 'mosquitto_passwd -b -c /mosquitto/config/passwd sensehive "$MQ_PASSWORD" && unset MQ_PASSWORD &&
               chown mosquitto:mosquitto /mosquitto/config/passwd && chmod 600 /mosquitto/config/passwd &&
               exec mosquitto -c /mosquitto/config/redteam.conf' >/dev/null
    docker cp ci/redteam/mosquitto.conf "$name:/mosquitto/config/redteam.conf"
    docker start "$name" >/dev/null
    wait_port "$port"
    echo "Mosquitto (login required) on 127.0.0.1:$port ($name)"
    ;;
down)
    shift
    [ $# -gt 0 ] || set -- 5000 1883
    for port in "$@"; do
        docker rm -f "sensehive-redteam-app-$port" "sensehive-redteam-mq-$port" >/dev/null 2>&1 || true
    done
    ;;
*)
    echo "usage: $0 app [PORT] | broker [PORT] | down [PORT...]" >&2
    exit 2
    ;;
esac
