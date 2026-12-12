#!/bin/sh
# start_qnx.sh - launch MsgVeto on a QNX 8.0 target (QEMU or Raspberry Pi 5).
# Uses QNX's `on` utility to give each process a real-time priority:
#   vehicle_ctrl  priority 40  (safety-critical control loop)
#   gatekeeper    priority 30  (safety decisions)
#   bridge        priority 10  (untrusted network / AI traffic, normal priority)
# Fleet: set SAFEAGENT_CARS=2 or 3 to run a vehicle + gatekeeper per car.
# Optional: set USE_APS=1 to also place the AI-facing bridge in its own
# adaptive partition (requires the APS scheduler module in your QNX image).
cd "$(dirname "$0")"
PY=${PY:-python3}
LOG=${LOG:-/tmp/safeagent}
SAFEAGENT_CARS=${SAFEAGENT_CARS:-1}
export SAFEAGENT_CARS
mkdir -p "$LOG"

if [ "$USE_APS" = "1" ] && command -v aps >/dev/null 2>&1; then
    aps create -b 60 Control 2>/dev/null
    aps create -b 20 AI 2>/dev/null
    CTRL="on -X aps=Control"; AIP="on -X aps=AI"
    echo "[start] adaptive partitions: Control 60%, AI 20%"
else
    CTRL="on"; AIP="on"
fi

car=1
while [ "$car" -le "$SAFEAGENT_CARS" ]; do
    $CTRL -p 40 $PY vehicle_ctrl.py --car "$car" > "$LOG/vehicle$car.log" 2>&1 &
    car=$((car + 1))
done
sleep 1
car=1
while [ "$car" -le "$SAFEAGENT_CARS" ]; do
    $CTRL -p 30 $PY gatekeeper.py --car "$car" > "$LOG/gate$car.log" 2>&1 &
    car=$((car + 1))
done
sleep 1
$AIP  -p 10 $PY bridge.py       > "$LOG/bridge.log" 2>&1 &
sleep 1
echo "[start] MsgVeto running. Logs in $LOG. Check with: pidin -p python3 (or: pidin | grep python)"
cat "$LOG"/*.log
