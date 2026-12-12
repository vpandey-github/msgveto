# Running MsgVeto on QNX 8.0 (laptop only, QEMU)

> Exact installer screens and tool flags change between releases. Treat the commands
> below as the usual path, and check QNX's own "QNX Everywhere" getting-started guide
> when something differs.

## 1. Get QNX (free, non-commercial)
1. Create a myQNX account and request a free non-commercial licence through **QNX Everywhere**
   (https://qnx.devpost.com links to it under "Getting started").
2. Install the **QNX Software Center**, then install **QNX SDP 8.0** with your licence.
3. Linux host is easiest. On Windows, use the QNX Developer Desktop or WSL/VM as the QNX docs describe.

## 2. Boot a QNX 8.0 virtual target in QEMU
SDP 8.0 ships a helper, `mkqnximage`, that builds and runs QEMU images.
```sh
source ~/qnx800/qnxsdp-env.sh          # path depends on where you installed SDP
mkdir -p ~/qnxvm && cd ~/qnxvm
mkqnximage --help                      # check the options for your version
mkqnximage --type=qemu --arch=x86_64 --python=yes  # if your version has a python option
mkqnximage --run                       # boots the VM; note its IP address
```
Then from another terminal: `ssh root@<qnx-ip>`.

## 3. Check Python on the target (DAY 1, the most important check)
```sh
python3 --version
```
- **If it prints a version:** continue.
- **If not:** rebuild the image with Python included (see `mkqnximage --help`), use the
  QNX ports Python build (search github.com/qnx-ports), or use the Raspberry Pi 5
  quick-start image if you can borrow a Pi. Sort this out before writing more code.

## 4. Copy and self-test
```sh
# on your laptop
scp -r qnx root@<qnx-ip>:/tmp/safeagent
ssh root@<qnx-ip>
cd /tmp/safeagent
python3 ipc_selftest.py
```
Expected: `IPC backend: qnx-native` and `Native QNX message passing works.`
If `name_attach` fails, run as root. If ctypes can't find libc, tell me the error and I'll adjust `qnxipc.py`.

## 5. Start MsgVeto on QNX
```sh
./start_qnx.sh                 # or: USE_APS=1 ./start_qnx.sh   (adaptive partitioning, if available)
                               # fleet: SAFEAGENT_CARS=3 ./start_qnx.sh  (vehicle + gatekeeper per car)
ls /dev/name/local/safeagent   # -> gate  vehicle      (proof of name_attach)
pidin | grep python            # processes, priorities 40 / 30 / 10, thread states
```

## 6. Connect the dashboard from your laptop
```sh
python3 host/server.py --qnx <qnx-ip>:7000
# open http://localhost:8080 -> header should show "QNX 8.0.0" and "IPC: qnx-native"
```
If the port isn't reachable, check the VM networking mode (bridged/tap vs user-mode NAT).
With user-mode NAT you need a port forward for 7000.

## 7. Record proof for the submission
- Terminal: `uname -a`, `ipc_selftest.py`, `ls /dev/name/local/safeagent`, `pidin`.
- Dashboard header showing QNX + qnx-native.
- Optional: run `python3 stress.py 4 30` on the target during the demo and show the jitter tile.
