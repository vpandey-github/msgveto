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
Then from another terminal: `ssh qnxuser@<qnx-ip>` (the quick-start image's user; password `qnxuser`, with `sudo` for root).

## 3. Check Python on the target (DAY 1, the most important check)
```sh
python3 --version
```
- **If it prints a version:** continue.
- **If not:** rebuild the image with Python included (see `mkqnximage --help`), use the
  QNX ports Python build (search github.com/qnx-ports), or use the Raspberry Pi 5
  quick-start image. MsgVeto needs Python 3 on the target.

## 4. Copy and self-test
```sh
# on your laptop
scp -r qnx qnxuser@<qnx-ip>:/tmp/msgveto
ssh qnxuser@<qnx-ip>
cd /tmp/msgveto
python3 ipc_selftest.py
```
Expected: `IPC backend: qnx-native` and `Native QNX message passing works.`
If `name_attach` fails, run it with `sudo`. If ctypes can't find libc, please open an issue with the error message.

## 5. Start MsgVeto on QNX
```sh
sudo sh start_qnx.sh           # real-time priorities need root
                               # or: sudo USE_APS=1 sh start_qnx.sh   (adaptive partitioning, if available)
                               # fleet: sudo SAFEAGENT_CARS=3 sh start_qnx.sh  (vehicle + gatekeeper per car)
ls /dev/name/local/safeagent   # -> gate  vehicle      (proof of name_attach)
pidin | grep python            # processes, priorities 40 / 30 / 10, thread states
```

## 6. Connect the dashboard from your laptop
```sh
python3 host/server.py --qnx <qnx-ip>:7000
# open http://localhost:8080 -> header should show "QNX 8.0.0" and "IPC: qnx-native"
```
If the port isn't reachable, check the VM networking mode (bridged/tap vs user-mode NAT).
With user-mode NAT, forward a host port to guest port 7000 (e.g. QEMU
`-netdev user,id=net0,hostfwd=tcp:127.0.0.1:7010-:7000`) and connect with `--qnx 127.0.0.1:7010`
(on macOS, port 7000 is taken by AirPlay).

## 7. Record proof for the submission
- Terminal: `uname -a`, `ipc_selftest.py`, `ls /dev/name/local/safeagent`, `pidin`.
- Dashboard header showing QNX + qnx-native.
- Optional: run `python3 stress.py 4 30` on the target during the demo and show the jitter tile.
