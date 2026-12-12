#!/usr/bin/env python3
"""
make_video.py - record the dashboard demo as an MP4 with a voice-over.

    ./run_local.sh                       # in another terminal: the stack must be running
    python3 tools/make_video.py          # -> video/msgveto_demo.mp4

Narration lines are in tools/narration.json (one per demo scene). Clips are cached in
video/narration/ as NN_<hash of text>.mp3; a missing clip is spoken with the macOS `say` voice.
Drop in your own recording under the same name to replace it.

Recording: headless Chrome is driven over the DevTools protocol (a tiny stdlib WebSocket client
below), and the page's own demo steps (playStep) are run one by one. Each scene lasts at least as
long as its narration, and each clip is placed at the moment its scene started, so audio and video
stay in sync however fast the LLM answers. Needs Google Chrome and ffmpeg.

Options: --url, --size 1920x1080, --narration-only, --out PATH
"""
import argparse, base64, hashlib, json, os, shutil, socket, struct, subprocess, sys, tempfile, threading, time
import urllib.parse, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "video"
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"


# ---------------------------------------------------------------- narration
def duration(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                       capture_output=True, text=True, check=True)
    return float(r.stdout.strip())


def tts_say(text, out):
    aiff = out.with_suffix(".aiff")
    subprocess.run(["say", "-r", "178", "-o", str(aiff), text], check=True)
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(aiff), "-ar", "44100", str(out)], check=True)
    aiff.unlink()


def narration():
    lines = json.loads((ROOT / "tools" / "narration.json").read_text())
    d = OUT / "narration"; d.mkdir(parents=True, exist_ok=True)
    clips = []
    for i, ln in enumerate(lines):
        out = d / f"{i + 1:02d}_{hashlib.sha1(ln['text'].encode()).hexdigest()[:12]}.mp3"
        if not out.exists():
            print(f"[voice] say: scene {ln['scene']}")
            tts_say(ln["text"], out)
        clips.append((out, duration(out)))
    print(f"[voice] {len(clips)} clips, {sum(c[1] for c in clips):.1f} s of speech")
    return clips


# ---------------------------------------------------------------- DevTools over a minimal WebSocket
class CDP:
    def __init__(self, ws_url):
        u = urllib.parse.urlparse(ws_url)
        self.s = socket.create_connection((u.hostname, u.port))
        key = base64.b64encode(os.urandom(16)).decode()
        self.s.sendall((f"GET {u.path} HTTP/1.1\r\nHost: {u.hostname}:{u.port}\r\nUpgrade: websocket\r\n"
                        f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            buf += self.s.recv(4096)
        head, rest = buf.split(b"\r\n\r\n", 1)
        if b" 101 " not in head.split(b"\r\n")[0]:
            raise RuntimeError("WebSocket handshake failed: " + head[:80].decode(errors="replace"))
        self.rest = bytearray(rest)
        self.lock, self.n, self.pending, self.handlers = threading.Lock(), 0, {}, {}
        threading.Thread(target=self._loop, daemon=True).start()

    def _recv(self, n):
        while len(self.rest) < n:
            d = self.s.recv(1 << 20)
            if not d:
                raise EOFError
            self.rest += d
        out = bytes(self.rest[:n]); del self.rest[:n]; return out

    def _loop(self):
        msg = b""
        try:
            while True:
                b1, b2 = self._recv(2)
                n = b2 & 127
                if n == 126: n = struct.unpack(">H", self._recv(2))[0]
                elif n == 127: n = struct.unpack(">Q", self._recv(8))[0]
                data = self._recv(n)
                if b1 & 15 == 8: break
                if b1 & 15 in (9, 10): continue
                msg += data
                if not b1 & 128: continue
                m, msg = json.loads(msg), b""
                if "id" in m:
                    ev = self.pending.pop(m["id"], None)
                    if ev: ev[1] = m; ev[0].set()
                elif m.get("method") in self.handlers:
                    self.handlers[m["method"]](m.get("params", {}))
        except (EOFError, OSError):
            pass

    def send(self, method, params=None, wait=True, timeout=180):
        with self.lock:
            self.n += 1; i = self.n
            ev = [threading.Event(), None]; self.pending[i] = ev
            data = json.dumps({"id": i, "method": method, "params": params or {}}).encode()
            n, mask = len(data), os.urandom(4)
            hdr = bytes([0x81]) + (bytes([0x80 | n]) if n < 126 else bytes([0xFE]) + struct.pack(">H", n)
                                   if n < 65536 else bytes([0xFF]) + struct.pack(">Q", n)) + mask
            self.s.sendall(hdr + bytes(c ^ mask[k % 4] for k, c in enumerate(data)))
        if not wait:
            return None
        if not ev[0].wait(timeout):
            raise TimeoutError(method)
        if "error" in ev[1]:
            raise RuntimeError(f"{method}: {ev[1]['error']}")
        return ev[1].get("result", {})

    def js(self, expr, timeout=180):
        r = self.send("Runtime.evaluate", {"expression": expr, "awaitPromise": True, "returnByValue": True}, timeout=timeout)
        if "exceptionDetails" in r:
            raise RuntimeError("page error: " + json.dumps(r["exceptionDetails"])[:300])
        return r.get("result", {}).get("value")


def open_chrome(url, w, h, prof):
    port = 9333
    p = subprocess.Popen([CHROME, "--headless=new", f"--remote-debugging-port={port}", f"--user-data-dir={prof}",
                          f"--window-size={w},{h}", "--hide-scrollbars", "--force-device-scale-factor=1",
                          "--no-first-run", "--mute-audio", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(100):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=1) as r:
                pages = [t for t in json.load(r) if t.get("type") == "page" and url.split("?")[0] in t.get("url", "")]
            if pages:
                return p, CDP(pages[0]["webSocketDebuggerUrl"])
        except OSError:
            pass
        time.sleep(0.2)
    p.kill(); sys.exit("Chrome did not start (is Google Chrome installed?)")


# ---------------------------------------------------------------- record + assemble
def record(url, size, clips, out):
    w, h = map(int, size.split("x"))
    work = Path(tempfile.mkdtemp(prefix="msgveto_rec_"))
    frames, fdir = [], work / "frames"; fdir.mkdir()
    proc, cdp = open_chrome(url, w, h, work / "profile")
    try:
        for _ in range(100):
            if cdp.js("typeof playStep === 'function' && typeof FLEET === 'object' && Object.keys(FLEET).length > 0"):
                break
            time.sleep(0.2)
        else:
            sys.exit("Dashboard never received vehicle state: is ./run_local.sh running?")
        if cdp.js("DEMO.length") != len(clips):
            sys.exit(f"tools/narration.json has {len(clips)} lines but the page has {cdp.js('DEMO.length')} demo scenes")
        # off camera: get to the starting state, then clear old feed/chat replayed by the server
        cdp.js("(async () => { await DEMO[0].run(); await sleep(1500); })()")
        cdp.js("document.getElementById('feed').innerHTML = ''; document.getElementById('chat').innerHTML = '';"
               "document.getElementById('map-hint')?.classList.add('gone'); true")

        def on_frame(p):
            frames.append(time.time())
            (fdir / f"{len(frames):06d}.jpg").write_bytes(base64.b64decode(p["data"]))
            cdp.send("Page.screencastFrameAck", {"sessionId": p["sessionId"]}, wait=False)
        cdp.handlers["Page.screencastFrame"] = on_frame
        cdp.send("Page.enable")
        cdp.send("Page.startScreencast", {"format": "jpeg", "quality": 90, "maxWidth": w, "maxHeight": h, "everyNthFrame": 1})
        rec = {"on": True}

        def watchdog():                      # headless Chrome sometimes stops streaming: restart it
            while rec["on"]:
                time.sleep(0.5)
                if rec["on"] and frames and time.time() - frames[-1] > 1.5:
                    print("[rec] screencast stalled, restarting it", flush=True)
                    cdp.send("Page.stopScreencast", wait=False)
                    cdp.send("Page.startScreencast", {"format": "jpeg", "quality": 90, "maxWidth": w,
                                                      "maxHeight": h, "everyNthFrame": 1}, wait=False)
                    frames.append(frames[-1] + 1.0)              # placeholder: hold the last frame
                    (fdir / f"{len(frames):06d}.jpg").write_bytes((fdir / f"{len(frames) - 1:06d}.jpg").read_bytes())
        threading.Thread(target=watchdog, daemon=True).start()
        time.sleep(1.2)                                              # a moment of the calm dashboard first
        starts = []
        for i, (clip, dur) in enumerate(clips):
            t = time.time(); starts.append(t)
            print(f"[rec] scene {i + 1}/{len(clips)}  (narration {dur:.1f} s, {len(frames)} frames so far)", flush=True)
            cdp.js(f"(async () => {{ const r = ++demoRun; return await playStep({i}, r); }})()", timeout=240)
            time.sleep(max(0.0, t + dur + 0.9 - time.time()))
        time.sleep(1.5)
        cdp.js("stopDemo(); true")
        time.sleep(0.8)
        rec["on"] = False
        cdp.send("Page.stopScreencast")
        time.sleep(0.5)
    finally:
        proc.kill()
    if len(frames) < 10:
        sys.exit("No frames captured from Chrome")

    t0 = frames[0]
    lst = work / "frames.txt"
    with lst.open("w") as f:
        for k, ts in enumerate(frames):
            nxt = frames[k + 1] if k + 1 < len(frames) else ts + 0.5
            f.write(f"file '{fdir / f'{k + 1:06d}.jpg'}'\nduration {max(0.001, nxt - ts):.4f}\n")
        f.write(f"file '{fdir / f'{len(frames):06d}.jpg'}'\n")
    print(f"[video] {len(frames)} frames over {frames[-1] - t0:.1f} s, encoding...")

    cmd = ["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst)]
    for c, _ in clips:
        cmd += ["-i", str(c)]
    fil = ";".join(f"[{i + 1}:a]adelay={int((s - t0) * 1000) + 250}:all=1[a{i}]" for i, s in enumerate(starts))
    fil += ";" + "".join(f"[a{i}]" for i in range(len(clips))) + f"amix=inputs={len(clips)}:normalize=0:dropout_transition=0[a]"
    cmd += ["-filter_complex", fil, "-map", "0:v", "-map", "[a]",
            "-vf", f"fps=30,scale={w}:{h}:flags=lanczos,format=yuv420p", "-c:v", "libx264", "-preset", "medium",
            "-crf", "18", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(out)]
    subprocess.run(cmd, check=True)
    shutil.rmtree(work, ignore_errors=True)
    print(f"[done] {out}  ({duration(out):.1f} s, {out.stat().st_size / 1e6:.1f} MB)")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default="http://localhost:8080/?theme=light")
    ap.add_argument("--size", default="1920x1080")
    ap.add_argument("--out", default=str(OUT / "msgveto_demo.mp4"))
    ap.add_argument("--narration-only", action="store_true")
    a = ap.parse_args()
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            sys.exit(f"{tool} not found (brew install ffmpeg)")
    clips = narration()
    if a.narration_only:
        return
    if not Path(CHROME).exists():
        sys.exit("Google Chrome not found at " + CHROME)
    record(a.url, a.size, clips, Path(a.out))


if __name__ == "__main__":
    main()
