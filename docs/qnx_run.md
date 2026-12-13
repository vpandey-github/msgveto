# MsgVeto running on QNX 8.0

Real output from 2026-12-13. Target: QNX SDP 8.0, x86_64, in QEMU 11.1.4 on an Apple M4 Mac (software
emulation, 2 CPUs, 1 GB RAM), built as described in [QNX_SETUP.md, section 8](QNX_SETUP.md#8-apple-silicon-mac-docker--qemu).

## On the target

```
# uname -a
QNX msgveto 8.0.0 2024/12/01-16:49:11EST x86pc x86_64

# python3 --version
Python 3.11.7

# python3 ipc_selftest.py
OS: QNX 8.0.0  machine: x86pc
IPC backend: qnx-native
OK: 2000 send/receive/reply round trips, 281.1 us average (qnx-native)
Native QNX message passing works. Try: ls /dev/name/local/safeagent

# ls /dev/name/local/safeagent
gate
vehicle

# pidin -p python3 ar
     pid Arguments
 5898261 python3 vehicle_ctrl.py --car 1 
 5914646 python3 gatekeeper.py --car 1 
 5971991 python3 bridge.py 

# pidin -p python3
     pid tid name                         prio STATE          Blocked                     
 5898261   1 system/bin/python3            30r RECEIVE        1                           
 5898261   2 system/bin/python3            40r NANOSLEEP                                  
 5914646   1 system/bin/python3            10r RECEIVE        1                           
 5914646   2 system/bin/python3            30r NANOSLEEP                                  
 5971991   1 system/bin/python3            10r SIGWAITINFO                                
 5971991   2 system/bin/python3            10r REPLY          172045                      

# cat /tmp/safeagent/gate1.log /tmp/safeagent/bridge.log
[gate] 'safeagent/gate' up on QNX via qnx-native, pid 5914646
[bridge] listening on :7000 (QNX, qnx-native, pid 5971991)
[bridge] host connected from 10.0.2.2
```

What to look for:
- `IPC backend: qnx-native`: messages go through `MsgSend` / `MsgReceive` / `MsgReply`, not sockets.
- `gate` and `vehicle`: the two services registered with `name_attach`.
- `pidin` priorities: the vehicle's 50 Hz control loop (tid 2) runs at 40 and the gatekeeper's heartbeat (tid 2)
  at 30. Message threads (tid 1) show the priority of the client they last served, which is priority inheritance.

## The dashboard connected to it

Terminal output from the [demo video](https://youtu.be/xQODKVq7MVM), captured live from the target:

![QNX terminal](qnx_terminal.jpg)

The gatekeeper killed while the car is moving: the car drives on to the nearest place and parks. The header shows `QNX 8.0.0 · IPC: qnx-native`:

![Gatekeeper killed, car parking at the school](qnx_gatekeeper_killed.jpg)

## Measured in the demo recording

| | Result |
|---|---|
| Slowest gatekeeper decision | 16.1 ms (deadline 20 ms) |
| Missed deadlines | 0 |
| 50 Hz loop jitter (worst p99 shown in any scene) | 3.8 ms |
| Watchdog after killing the gatekeeper | fires 202 ms after the last heartbeat (limit 200 ms), then parks at the school |

This is emulation on a desktop OS, so timing depends on how busy the Mac is. The video is the cleanest
of several takes. In others macOS paused the VM long enough to cause false watchdog trips (up to 18 in one take)
or missed deadlines (up to 19 in another). The design fails safe there: a late decision is rejected and the car
stops, and a lost heartbeat makes it park. These numbers
say nothing about QNX timing on real hardware.
