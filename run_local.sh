#!/bin/sh
# run_local.sh - run the whole demo on your laptop (no QNX) for UI/AI development.
# The QNX-side processes fall back to Unix sockets instead of QNX message passing.
#
# The bridge listens on $SAFEAGENT_PORT (default 7001 here, because macOS's
# AirPlay Receiver usually holds 7000). On the QNX target the default stays 7000.
# Fleet: SAFEAGENT_CARS=3 ./run_local.sh starts a vehicle + gatekeeper per car (max 3).
cd "$(dirname "$0")"

SAFEAGENT_PORT=${SAFEAGENT_PORT:-7001}
SAFEAGENT_CARS=${SAFEAGENT_CARS:-1}
# macOS/Linux aren't real-time: under load (browser, LLM) the gatekeeper can stall ~200 ms and
# trip a false fail-safe. Locally allow 500 ms; on QNX the default stays 200 ms.
SAFEAGENT_WATCHDOG_MS=${SAFEAGENT_WATCHDOG_MS:-500}
export SAFEAGENT_PORT SAFEAGENT_CARS SAFEAGENT_WATCHDOG_MS

if ! python3 -c "import socket,sys; s=socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); s.bind(('0.0.0.0', int(sys.argv[1])))" "$SAFEAGENT_PORT" 2>/dev/null; then
    echo "[run_local] port $SAFEAGENT_PORT is already in use (an old MsgVeto still running?)."
    echo "            Stop it, or pick another port:  SAFEAGENT_PORT=7002 ./run_local.sh"
    exit 1
fi

trap 'kill 0' INT TERM EXIT
car=1
while [ "$car" -le "$SAFEAGENT_CARS" ]; do
    python3 qnx/vehicle_ctrl.py --car "$car" &
    car=$((car + 1))
done
sleep 0.5
car=1
while [ "$car" -le "$SAFEAGENT_CARS" ]; do
    python3 qnx/gatekeeper.py --car "$car" &
    car=$((car + 1))
done
sleep 0.5
python3 qnx/bridge.py       & sleep 0.5
python3 host/server.py --qnx 127.0.0.1:$SAFEAGENT_PORT "$@"
