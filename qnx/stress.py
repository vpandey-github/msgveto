#!/usr/bin/env python3
"""stress.py - burn CPU to show the control loop's timing holds up under load.
Usage: python3 stress.py [workers=4] [seconds=30]"""
import multiprocessing as mp, sys, time

def burn(until):
    x = 0
    while time.time() < until:
        x = (x * 31 + 7) % 1000003

if __name__ == "__main__":
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 4
    secs = float(sys.argv[2]) if len(sys.argv) > 2 else 30
    until = time.time() + secs
    ps = [mp.Process(target=burn, args=(until,)) for _ in range(n)]
    [p.start() for p in ps]; print(f"[stress] {n} workers for {secs:.0f}s", flush=True)
    [p.join() for p in ps]; print("[stress] done", flush=True)
