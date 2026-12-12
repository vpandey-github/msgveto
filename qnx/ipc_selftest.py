#!/usr/bin/env python3
"""
ipc_selftest.py - run this FIRST on your QNX target (Day 1 check).

Verifies that Python can call QNX native message passing through ctypes:
name_attach -> name_open -> MsgSend -> MsgReceive -> MsgReply, and measures
the round-trip time. While it runs, the name is visible under /dev/name/local/.
"""
import platform
import threading
import time

import qnxipc

NAME = "safeagent/selftest"


def server(ready):
    srv = qnxipc.Server(NAME)
    ready.set()
    while True:
        rcvid, data = srv.receive()
        srv.reply(rcvid, b"pong:" + data)


def main():
    print(f"OS: {platform.system()} {platform.release()}  machine: {platform.machine()}")
    print(f"IPC backend: {qnxipc.BACKEND}")
    ready = threading.Event()
    threading.Thread(target=server, args=(ready,), daemon=True).start()
    ready.wait(5)
    cli = qnxipc.connect(NAME)
    assert cli.send(b"hello") == b"pong:hello", "unexpected reply"
    n = 2000
    t0 = time.perf_counter()
    for i in range(n):
        cli.send(b"x" * 64)
    us = (time.perf_counter() - t0) / n * 1e6
    print(f"OK: {n} send/receive/reply round trips, {us:.1f} us average ({qnxipc.BACKEND})")
    if qnxipc.IS_QNX:
        print("Native QNX message passing works. Try: ls /dev/name/local/safeagent")


if __name__ == "__main__":
    main()
