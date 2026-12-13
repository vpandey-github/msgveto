# Running MsgVeto on QNX 8.0 (laptop only, QEMU)

> Exact installer screens and tool flags change between releases. Treat the commands
> below as the usual path, and check QNX's own "QNX Everywhere" getting-started guide
> when something differs.
>
> On an Apple Silicon Mac, follow [section 8](#8-apple-silicon-mac-docker--qemu) instead of sections 2 to 6.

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

## 8. Apple Silicon Mac (Docker + QEMU)
Tested on an M4 Mac on 2026-12-13. QNX's build tools don't run on macOS, so Docker builds the
image and Homebrew QEMU runs it. Use an **x86_64** image: it needs only the base SDP, while
`aarch64le` also needs the separate QEMU startup and virtio block packages.

### 8.1 Install
1. Docker Desktop, and `brew install qemu`.
2. QNX Software Center for macOS. If macOS blocks the installer, use
   **System Settings → Privacy & Security → Open Anyway**.
3. In Software Center: log in, activate the licence, then **Add Installation → QNX SDP 8.0** into
   `~/qnx800`. Check that `~/qnx800/host/linux/x86_64/usr/bin/qcc` exists; if not, add
   **QNX SDP Host Tools (Linux 64-bit)** under **Manage Installation → Available**.

### 8.2 Create the build container
```sh
git clone https://gitlab.com/qnx/projects/docker-mac.git && cd docker-mac/docker-mac
sed -i '' 's/ubuntu:20.04/ubuntu:22.04/' Dockerfile   # Python 3.11 is gone for 20.04
bash docker-build-qnx-image.sh

mkdir -p ~/qnxprojects/keys ~/qnxprojects/targets/msgveto-x86/local/snippets
ssh-keygen -t ed25519 -N '' -f ~/qnxprojects/keys/qnx_vm
docker create -it --name qnx-build --platform linux/amd64 \
  -v ~/qnx800:/home/$USER/qnx800 -v ~/qnxprojects:/home/$USER/qnxprojects \
  -v ~/.qnx/license:/home/$USER/.qnx/license \
  qnx800:latest /bin/bash --rcfile /usr/local/qnx/.qnxbashrc
docker start qnx-build
```
This replaces QNX's `docker-create-container.sh`, which mounts your whole home folder and runs
privileged. Keep the licence folder writable, or the QNX tools hang.

### 8.3 Fix the clock, then build
Under emulation `startup-x86` measures the CPU clock as about 98.6 MHz, but QEMU's runs at 1 GHz.
QNX time then runs about 10x fast and every proposal fails with `R8_DEADLINE`. Set the real value
(don't raise `SAFEAGENT_DEADLINE_US` to hide it):
```sh
echo '#define __STARTUP_OPTS__ -f ,1000000000' \
  > ~/qnxprojects/targets/msgveto-x86/local/snippets/definitions.custom

docker exec -i qnx-build bash -s <<'EOF'
export LC_ALL=C
source $HOME/qnx800/qnxsdp-env.sh
cd $HOME/qnxprojects/targets/msgveto-x86
mkqnximage --type=qemu --arch=x86_64 --hostname=msgveto --python=yes --force \
  --ssh-ident=$HOME/qnxprojects/keys/qnx_vm.pub --noprompt --clean --build </dev/null
EOF
```
Rebuilding wipes the VM's `/data`, so repeat the copy in 8.5 afterwards.

### 8.4 Boot
```sh
cd ~/qnxprojects/targets/msgveto-x86
qemu-system-x86_64 -smp 2 -cpu max -accel tcg,thread=multi -m 1G \
  -drive file=output/disk-qemu.vmdk,if=ide,id=drv0 \
  -netdev user,id=net0,hostfwd=tcp:127.0.0.1:2222-:22,hostfwd=tcp:127.0.0.1:7010-:7000 \
  -device virtio-net-pci,netdev=net0,mac=52:54:00:b4:ae:64 \
  -object rng-random,filename=/dev/urandom,id=rng0 -device virtio-rng-pci,rng=rng0 \
  -kernel output/ifs.bin -display none -serial file:output/serial.log -monitor none
```
It boots in about 10 seconds. Leave it running and use another terminal.

### 8.5 Copy, start and connect
This image has no `sudo`; the SSH key logs you in as `root`.
```sh
# from the repo root
alias qnx='ssh -p 2222 -i ~/qnxprojects/keys/qnx_vm root@127.0.0.1'
tar --exclude __pycache__ --no-xattrs -cf - qnx | qnx 'mkdir -p /data/msgveto && cd /data/msgveto && cat > q.tar && tar -xf q.tar && rm q.tar'
qnx 'cd /data/msgveto/qnx && python3 ipc_selftest.py'       # expect: IPC backend: qnx-native
qnx 'cd /data/msgveto/qnx && sh start_qnx.sh </dev/null'
python3 host/server.py --qnx 127.0.0.1:7010                 # http://localhost:8080
```
If SSH reports a changed host key, run `ssh-keygen -R '[127.0.0.1]:2222'`.

### 8.6 What to expect
One car, 40 proposals: median decision 6 ms, worst 14.6 ms (limit 20 ms), none missed. Killing the
gatekeeper triggered the watchdog after 212 ms. These figures are from software emulation, not real
hardware. Fleet mode and `stress.py` haven't been tested on this setup.

Emulation is only as steady as your Mac. Under heavy load (for example while screen recording) macOS can
pause the VM for over 200 ms. QNX then sees a late heartbeat, so the watchdog parks the car, or a decision
misses its 20 ms deadline. That is the fail-safe working, but close other heavy apps before a demo. Count the
stops with `grep -c WATCHDOG: /tmp/safeagent/vehicle1.log`.
