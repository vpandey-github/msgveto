"""
qnxipc.py - tiny message-passing layer for MsgVeto.

On QNX 8.0 this uses the *native* QNX microkernel IPC through ctypes:
    name_attach() / name_open()      -> service discovery
    MsgReceive() / MsgReply()        -> server side (synchronous, priority-inherited)
    MsgSend()                        -> client side (send-receive-reply)

On any other OS (your laptop, for development) it falls back to Unix domain
sockets with the same API, so the exact same process code runs in both places.

API
    srv = Server("safeagent/gate");  rcvid, data = srv.receive();  srv.reply(rcvid, b"...")
    cli = Client("safeagent/gate");  reply = cli.send(b"...")

Wire format (both backends)
    request : uint16 type=SA_MSG_TYPE | uint16 subtype=0 | uint32 length | payload
    reply   : uint32 length | payload
SA_MSG_TYPE is above _IO_MAX, so it never collides with QNX resource-manager
(_IO_*) messages that name_attach() servers also receive.
"""
import os
import platform
import socket
import struct
import threading
import time
import queue

SA_MSG_TYPE = 0x5A00          # custom message type, > _IO_MAX (0x1FF)
HDR = struct.Struct("<HHI")   # type, subtype, length  (8 bytes)
RLEN = struct.Struct("<I")    # reply length prefix
MAX_MSG = 64 * 1024

IS_QNX = platform.system().upper().startswith("QNX") and os.environ.get("SAFEAGENT_FORCE_SOCKETS") != "1"
BACKEND = "qnx-native" if IS_QNX else "unix-sockets"


# --------------------------------------------------------------------------
# QNX native backend (ctypes -> libc kernel calls)
# --------------------------------------------------------------------------
if IS_QNX:
    import ctypes
    import ctypes.util

    _libc_path = ctypes.util.find_library("c") or "libc.so"
    try:
        libc = ctypes.CDLL(_libc_path, use_errno=True)
    except OSError:
        libc = ctypes.CDLL(None, use_errno=True)

    _IO_CONNECT = 0x100
    _IO_BASE = 0x100
    _IO_MAX = 0x1FF
    _PULSE_CODE_DISCONNECT = -33
    EOK, EINVAL, ENOSYS = 0, 22, 89

    class name_attach_t(ctypes.Structure):  # <sys/dispatch.h>
        _fields_ = [("dpp", ctypes.c_void_p),
                    ("chid", ctypes.c_int),
                    ("mntid", ctypes.c_int),
                    ("zero", ctypes.c_int * 2)]

    libc.name_attach.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint]
    libc.name_attach.restype = ctypes.POINTER(name_attach_t)
    libc.name_open.argtypes = [ctypes.c_char_p, ctypes.c_int]
    libc.name_open.restype = ctypes.c_int
    libc.MsgReceive.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p]
    libc.MsgReceive.restype = ctypes.c_long          # rcvid_t
    libc.MsgReply.argtypes = [ctypes.c_long, ctypes.c_long, ctypes.c_void_p, ctypes.c_size_t]
    libc.MsgReply.restype = ctypes.c_int
    libc.MsgError.argtypes = [ctypes.c_long, ctypes.c_int]
    libc.MsgError.restype = ctypes.c_int
    libc.MsgSend.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t]
    libc.MsgSend.restype = ctypes.c_long
    libc.ConnectDetach.argtypes = [ctypes.c_int]
    libc.ConnectDetach.restype = ctypes.c_int

    def _err(what):
        e = ctypes.get_errno()
        return OSError(e, f"{what}: {os.strerror(e)}")

    class Server:
        def __init__(self, name):
            self.name = name
            self.att = libc.name_attach(None, name.encode(), 0)
            if not self.att:
                raise _err(f"name_attach({name})")
            self.chid = self.att.contents.chid
            self.buf = ctypes.create_string_buffer(MAX_MSG)

        def receive(self):
            while True:
                rcvid = libc.MsgReceive(self.chid, self.buf, MAX_MSG, None)
                if rcvid == -1:
                    raise _err("MsgReceive")
                raw = self.buf.raw
                if rcvid == 0:  # pulse
                    code = struct.unpack_from("<b", raw, 4)[0]
                    if code == _PULSE_CODE_DISCONNECT:
                        scoid = struct.unpack_from("<i", raw, 16)[0]
                        libc.ConnectDetach(scoid)
                    continue
                mtype, _sub, length = HDR.unpack_from(raw, 0)
                if mtype == _IO_CONNECT:            # client did name_open()
                    libc.MsgReply(rcvid, EOK, None, 0)
                    continue
                if _IO_BASE < mtype <= _IO_MAX:      # other resmgr messages
                    libc.MsgError(rcvid, ENOSYS)
                    continue
                if mtype != SA_MSG_TYPE or length > MAX_MSG - HDR.size:
                    libc.MsgError(rcvid, EINVAL)
                    continue
                return rcvid, raw[HDR.size:HDR.size + length]

        def reply(self, rcvid, data: bytes):
            out = RLEN.pack(len(data)) + data
            if libc.MsgReply(rcvid, EOK, out, len(out)) == -1:
                raise _err("MsgReply")

    class Client:
        def __init__(self, name):
            self.name = name
            self.coid = libc.name_open(name.encode(), 0)
            if self.coid == -1:
                raise _err(f"name_open({name})")
            self.rbuf = ctypes.create_string_buffer(MAX_MSG)
            self.lock = threading.Lock()

        def send(self, data: bytes) -> bytes:
            msg = HDR.pack(SA_MSG_TYPE, 0, len(data)) + data
            with self.lock:   # MsgSend blocks this thread until the server replies
                if libc.MsgSend(self.coid, msg, len(msg), self.rbuf, MAX_MSG) == -1:
                    raise _err("MsgSend")
                raw = self.rbuf.raw
            (n,) = RLEN.unpack_from(raw, 0)
            return raw[RLEN.size:RLEN.size + n]


# --------------------------------------------------------------------------
# Fallback backend for development on Linux / macOS
# --------------------------------------------------------------------------
else:
    def _path(name):
        return os.path.join(os.environ.get("SAFEAGENT_RUN", "/tmp"), "sa-" + name.replace("/", "_") + ".sock")

    def _recv_exact(sock, n):
        buf = b""
        while len(buf) < n:
            chunk = sock.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("peer closed")
            buf += chunk
        return buf

    class Server:
        def __init__(self, name):
            self.name = name
            path = _path(name)
            if os.path.exists(path):
                os.unlink(path)
            self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.sock.bind(path)
            self.sock.listen(16)
            self.q = queue.Queue()
            self.waiting = {}
            self.next_id = 1
            self.lock = threading.Lock()
            threading.Thread(target=self._accept, daemon=True).start()

        def _accept(self):
            while True:
                conn, _ = self.sock.accept()
                threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

        def _serve(self, conn):
            try:
                while True:
                    mtype, _sub, length = HDR.unpack(_recv_exact(conn, HDR.size))
                    if mtype != SA_MSG_TYPE or length > MAX_MSG - HDR.size:
                        raise ConnectionError("bad message header")   # same limits as QNX path
                    data = _recv_exact(conn, length)
                    done = threading.Event()
                    with self.lock:
                        rcvid = self.next_id
                        self.next_id += 1
                        self.waiting[rcvid] = (conn, done)
                    self.q.put((rcvid, data))
                    done.wait()        # client stays "reply-blocked", like QNX
            except (ConnectionError, OSError):
                conn.close()

        def receive(self):
            return self.q.get()

        def reply(self, rcvid, data: bytes):
            with self.lock:
                conn, done = self.waiting.pop(rcvid)
            try:
                conn.sendall(RLEN.pack(len(data)) + data)
            except OSError as e:
                raise ConnectionError(f"client gone before reply: {e}") from e
            finally:
                done.set()

    class Client:
        def __init__(self, name):
            self.name = name
            self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.sock.connect(_path(name))
            self.lock = threading.Lock()

        def send(self, data: bytes) -> bytes:
            with self.lock:
                self.sock.sendall(HDR.pack(SA_MSG_TYPE, 0, len(data)) + data)
                (n,) = RLEN.unpack(_recv_exact(self.sock, RLEN.size))
                return _recv_exact(self.sock, n)


def service(kind, car=1):
    """QNX service name for one car's process. Car 1 keeps the original names
    (safeagent/vehicle, safeagent/gate); car N uses safeagent/vehicleN, safeagent/gateN."""
    return f"safeagent/{kind}" if int(car) == 1 else f"safeagent/{kind}{int(car)}"


def connect(name, retries=50, delay=0.1):
    """Open a client connection, waiting for the server to come up."""
    last = None
    for i in range(retries):
        try:
            return Client(name)
        except OSError as e:
            last = e
            if i < retries - 1:      # no pointless wait after the final attempt
                time.sleep(delay)
    raise last
