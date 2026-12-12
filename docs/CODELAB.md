# Calling QNX message passing from Python with ctypes

> **Draft.** Written from MsgVeto's `qnx/qnxipc.py`. Re-check every step on your QNX 8.0 target
> (`python3 ipc_selftest.py` should print `IPC backend: qnx-native`) before publishing.

**What you'll build:** a Python server and client that talk through QNX's native microkernel
message passing (`MsgSend` / `MsgReceive` / `MsgReply`), with service discovery through
`name_attach` / `name_open`. No C compiler, no extension module: just Python's built-in `ctypes`
calling straight into `libc`.

**What you'll learn**
- How QNX's synchronous send/receive/reply model works and why it matters for real-time systems
- How to declare QNX kernel calls in `ctypes` so they're safe on 64-bit targets
- What a `name_attach()` server must handle besides your own messages (`_IO_CONNECT`, pulses)
- How priority inheritance through message passing protects high-priority work

**What you'll need**
- A QNX 8.0 target with Python 3 (QEMU x86_64 from `mkqnximage`, or a Raspberry Pi 5)
- SSH access as root (`name_attach` needs it on a default image)
- About 30 minutes

---

## 1. Why message passing?

On QNX almost everything, including drivers, filesystems and the network stack, is a separate
process, and they talk by sending each other messages through the microkernel. A message
exchange is **synchronous**:

```
client                       kernel                       server
  │ MsgSend(coid, msg) ───────►│                              │ MsgReceive(chid)  (RECEIVE-blocked)
  │ (SEND-blocked)             │──── copies msg ─────────────►│
  │ (REPLY-blocked)            │                              │ ...does the work...
  │◄─────────── copies reply ──│◄──────────── MsgReply(rcvid) │
  │ continues                  │                              │
```

Two properties make this great for safety-critical software:

1. **No buffering, no queues to overflow.** The kernel copies straight from the sender's buffer
   into the receiver's. The client stays blocked until it gets a reply.
2. **Priority inheritance.** The receiving thread runs at the *sender's* priority while it handles
   the message. A low-priority client can't make a server do work that preempts more important
   threads.

## 2. Load libc and declare the calls

Every call we need lives in QNX's `libc`. The most important step is declaring `argtypes` and
`restype` for each function. Without them, `ctypes` assumes `int` everywhere, which truncates
64-bit pointers and the 64-bit `rcvid_t` that `MsgReceive` returns.

```python
import ctypes, ctypes.util, os

libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.so", use_errno=True)

class name_attach_t(ctypes.Structure):          # from <sys/dispatch.h>
    _fields_ = [("dpp", ctypes.c_void_p),
                ("chid", ctypes.c_int),
                ("mntid", ctypes.c_int),
                ("zero", ctypes.c_int * 2)]

libc.name_attach.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint]
libc.name_attach.restype  = ctypes.POINTER(name_attach_t)
libc.name_open.argtypes   = [ctypes.c_char_p, ctypes.c_int]
libc.name_open.restype    = ctypes.c_int
libc.MsgReceive.argtypes  = [ctypes.c_int, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p]
libc.MsgReceive.restype   = ctypes.c_long       # rcvid_t is 64-bit
libc.MsgReply.argtypes    = [ctypes.c_long, ctypes.c_long, ctypes.c_void_p, ctypes.c_size_t]
libc.MsgReply.restype     = ctypes.c_int
libc.MsgError.argtypes    = [ctypes.c_long, ctypes.c_int]
libc.MsgError.restype     = ctypes.c_int
libc.MsgSend.argtypes     = [ctypes.c_int, ctypes.c_void_p, ctypes.c_size_t,
                             ctypes.c_void_p, ctypes.c_size_t]
libc.MsgSend.restype      = ctypes.c_long
libc.ConnectDetach.argtypes = [ctypes.c_int]
libc.ConnectDetach.restype  = ctypes.c_int

def oserror(what):
    e = ctypes.get_errno()
    return OSError(e, f"{what}: {os.strerror(e)}")
```

`use_errno=True` plus `ctypes.get_errno()` gives you the real `errno` after a failed call.

## 3. Choose a message format

A `name_attach()` server receives your messages *and* resource-manager messages from the system
(for example the `_IO_CONNECT` sent when a client calls `name_open()`). Those system messages
start with a 16-bit type between `_IO_BASE` (0x100) and `_IO_MAX` (0x1FF). So give your own
messages a header whose type is **above `_IO_MAX`**, and you can always tell them apart:

```python
import struct
SA_MSG_TYPE = 0x5A00                # our type: > _IO_MAX, never collides
HDR  = struct.Struct("<HHI")        # uint16 type, uint16 subtype, uint32 payload length
RLEN = struct.Struct("<I")          # replies: uint32 length + payload
MAX_MSG = 64 * 1024
```

## 4. The server

```python
_IO_CONNECT, _IO_BASE, _IO_MAX = 0x100, 0x100, 0x1FF
_PULSE_CODE_DISCONNECT = -33
EOK, EINVAL, ENOSYS = 0, 22, 89

class Server:
    def __init__(self, name):
        self.att = libc.name_attach(None, name.encode(), 0)   # appears as /dev/name/local/<name>
        if not self.att:
            raise oserror(f"name_attach({name})")
        self.chid = self.att.contents.chid
        self.buf = ctypes.create_string_buffer(MAX_MSG)

    def receive(self):
        while True:
            rcvid = libc.MsgReceive(self.chid, self.buf, MAX_MSG, None)
            if rcvid == -1:
                raise oserror("MsgReceive")
            raw = self.buf.raw
            if rcvid == 0:                                  # a pulse, not a message
                code = struct.unpack_from("<b", raw, 4)[0]
                if code == _PULSE_CODE_DISCONNECT:          # a client went away
                    scoid = struct.unpack_from("<i", raw, 16)[0]
                    libc.ConnectDetach(scoid)
                continue
            mtype, _sub, length = HDR.unpack_from(raw, 0)
            if mtype == _IO_CONNECT:                        # client called name_open()
                libc.MsgReply(rcvid, EOK, None, 0)
                continue
            if _IO_BASE < mtype <= _IO_MAX:                 # other resmgr messages: not supported
                libc.MsgError(rcvid, ENOSYS)
                continue
            if mtype != SA_MSG_TYPE or length > MAX_MSG - HDR.size:
                libc.MsgError(rcvid, EINVAL)
                continue
            return rcvid, raw[HDR.size:HDR.size + length]

    def reply(self, rcvid, data: bytes):
        out = RLEN.pack(len(data)) + data
        if libc.MsgReply(rcvid, EOK, out, len(out)) == -1:
            raise oserror("MsgReply")
```

Three things a QNX server must get right, all handled above:

- **Pulses** (`rcvid == 0`) are small asynchronous notifications. The disconnect pulse tells
  you a client's connection is gone; detach its server connection id (`scoid`) or it leaks.
  In `struct _pulse` the `code` byte is at offset 4 and `scoid` at offset 16 on 64-bit targets.
- **`_IO_CONNECT`** arrives when a client calls `name_open()`. Reply `EOK` or the client's
  `name_open()` never returns.
- **Every message must be answered** with `MsgReply` or `MsgError`, otherwise the sender stays
  REPLY-blocked forever.

## 5. The client

```python
import threading

class Client:
    def __init__(self, name):
        self.coid = libc.name_open(name.encode(), 0)
        if self.coid == -1:
            raise oserror(f"name_open({name})")
        self.rbuf = ctypes.create_string_buffer(MAX_MSG)
        self.lock = threading.Lock()

    def send(self, data: bytes) -> bytes:
        msg = HDR.pack(SA_MSG_TYPE, 0, len(data)) + data
        with self.lock:                     # one reply buffer, so one MsgSend at a time
            if libc.MsgSend(self.coid, msg, len(msg), self.rbuf, MAX_MSG) == -1:
                raise oserror("MsgSend")
            raw = self.rbuf.raw
        (n,) = RLEN.unpack_from(raw, 0)
        return raw[RLEN.size:RLEN.size + n]
```

`MsgSend` blocks the calling thread until the server replies. That's the whole RPC.

## 6. Try it

Save the code above as `qnxipc_min.py` on the target, then:

```python
# server.py
from qnxipc_min import Server
srv = Server("demo/echo")
while True:
    rcvid, data = srv.receive()
    srv.reply(rcvid, b"echo: " + data)
```

```python
# client.py
import time
from qnxipc_min import Client
c = Client("demo/echo")
t = time.perf_counter_ns()
print(c.send(b"hello QNX"), (time.perf_counter_ns() - t) / 1000, "us")
```

```sh
python3 server.py &
ls /dev/name/local/demo        # -> echo   (proof that name_attach worked)
python3 client.py              # -> b'echo: hello QNX'  <round trip> us
pidin | grep python            # the server shows RECEIVE-blocked while idle
```

## 7. Use priority inheritance

Start the server at a high priority and clients at different priorities with QNX's `on` utility:

```sh
on -p 40 python3 server.py &
on -p 10 python3 client.py
```

While the server handles the prio-10 client's message, the server thread runs at **prio 10**, not
40, so an untrusted low-priority client can't make it starve other important work. MsgVeto
relies on this: AI traffic enters at prio 10 through `bridge.py`, the safety gatekeeper runs at
30 and the 50 Hz vehicle control loop at 40. However busy the AI gets, it can't delay the control loop.

## 8. Develop off-target

Keep the same `Server` / `Client` API and fall back to Unix domain sockets when not on QNX
(`platform.system()` doesn't start with `QNX`). MsgVeto does this in `qnx/qnxipc.py`, so the whole
system runs on a laptop for UI work and on QNX for real, with no code changes.

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| `name_attach` fails with `EPERM` | Run as root (or grant the ability with `procmgr` / security policy) |
| `name_open` hangs | Server isn't replying to `_IO_CONNECT` |
| Client hangs in `MsgSend` | Server received the message but never called `MsgReply`/`MsgError` |
| Garbage `rcvid`, random crashes | Missing `restype = c_long` on `MsgReceive` / `MsgSend` |
| `find_library("c")` returns `None` | Fallback to `"libc.so"` or `CDLL(None)` |

## Wrap-up

You called QNX microkernel IPC directly from Python: service discovery, synchronous
send/receive/reply, correct handling of connect and disconnect, and priority inheritance, with nothing but
`ctypes`. Full working code: `qnx/qnxipc.py` in the MsgVeto repository.
