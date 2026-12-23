#!/usr/bin/env python3
"""Studio WS 探针：完整握手 → open → exec → render → inspect，逐步打印（flush）。
用法: python3 pc-ws-probe.py <unix.sock> [psd路径]
每步超时独立，绝不互相卡死；退出码 0=全通。
"""
import base64, hashlib, json, os, socket, struct, sys, time

SOCK = sys.argv[1]
PSD = sys.argv[2] if len(sys.argv) > 2 else "/vol1/1000/Photos/45.psd"
UID = os.environ.get("PROBE_UID", "")
KEY = base64.b64encode(os.urandom(16)).decode()

def p(tag, msg):
    print("%s [%5.1fs] %s" % (tag, time.time() - T0, msg), flush=True)

T0 = time.time()
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.settimeout(10)
s.connect(SOCK)
p("conn", "connected")

# ---- WS 握手（HTTP Upgrade over unix socket）----
req = ("GET /app/photocraft/studio/ws HTTP/1.1\r\nHost: nas\r\nUpgrade: websocket\r\n"
       "Connection: Upgrade\r\nSec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n" % KEY)
if UID:
    req += "X-Trim-Userid: %s\r\nX-Trim-Username: probe\r\n" % UID
req += "\r\n"
s.sendall(req.encode())
buf = b""
s.settimeout(10)
while b"\r\n\r\n" not in buf:
    chunk = s.recv(4096)
    if not chunk:
        p("fail", "handshake EOF"); sys.exit(2)
    buf += chunk
head = buf.split(b"\r\n\r\n", 1)[0].decode(errors="replace")
p("hs", head.split("\r\n")[0] + " accept=" + ("yes" if base64.b64encode(hashlib.sha1((KEY + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode() in head else "NO"))
if " 101 " not in head.split("\r\n")[0]:
    p("fail", "no 101: " + head[:200]); sys.exit(2)
rest = buf.split(b"\r\n\r\n", 1)[1]  # 可能已带帧数据

def send_frame(obj):
    data = (json.dumps(obj) + "\n").encode()
    mask = os.urandom(4)
    hdr = bytes([0x81])
    n = len(data)
    if n < 126:
        hdr += bytes([0x80 | n])
    elif n < 65536:
        hdr += bytes([0x80 | 126]) + struct.pack(">H", n)
    else:
        hdr += bytes([0x80 | 127]) + struct.pack(">Q", n)
    s.sendall(hdr + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

pending = [rest]

def recv_frame(timeout):
    s.settimeout(timeout)
    def need(n):
        while len(pending[0]) < n:
            chunk = s.recv(65536)
            if not chunk:
                raise ConnectionError("EOF")
            pending[0] += chunk
    need(2)
    b0, b1 = pending[0][0], pending[0][1]
    ln = b1 & 0x7F
    off = 2
    if ln == 126:
        need(4); ln = struct.unpack(">H", pending[0][2:4])[0]; off = 4
    elif ln == 127:
        need(10); ln = struct.unpack(">Q", pending[0][2:10])[0]; off = 10
    need(off + ln)
    payload = pending[0][off:off + ln]
    pending[0] = pending[0][off + ln:]
    return payload

def call(msg, timeout, what):
    """按 ref 等待 ok/err/saved 应答；doc/frame 是服务端主动推送，吞掉并记录。"""
    p("send", "%s ref=%s" % (msg.get("t"), msg.get("ref")))
    send_frame(msg)
    ref = msg.get("ref")
    t0 = time.time()
    while True:
        try:
            raw = recv_frame(max(0.1, timeout - (time.time() - t0)))
        except (socket.timeout, TimeoutError):
            p("TIMEOUT", "%s after %.0fs" % (what, time.time() - t0))
            return None
        try:
            m = json.loads(raw.decode())
        except ValueError:
            p("recv", "non-json %.40s" % raw); continue
        t = m.get("t")
        if t in ("doc",):        # 主动推送：文档状态
            p("push", "doc rev=%s layers=%s" % (m.get("inspect", {}).get("revision"), len(m.get("inspect", {}).get("layers") or [])))
            continue
        if t == "frame":         # 主动推送：渲染帧
            p("push", "frame seq=%s %sx%s rev=%s %sB" % (m.get("seq"), m.get("w"), m.get("h"), m.get("rev"), m.get("bytes")))
            continue
        if m.get("ref") == ref:
            p("recv", "%s → %s in %.1fs: %.100s" % (what, t, time.time() - t0, raw.decode(errors="replace")))
            return m
        p("recv", "(unmatched ref=%s t=%s) %.60s" % (m.get("ref"), t, raw))

def call_retry(msg, timeout, what, retries=6, delay=0.5):
    """busy 时等待重试（服务端串行队列，open 后初始渲染会短暂占锁）。"""
    for i in range(retries):
        m = call(msg, timeout, what)
        if m is None:
            return None
        if m.get("t") == "err" and m.get("code") == "busy":
            p("busy", "%s 第%d次，等 %.1fs 重试" % (what, i + 1, delay))
            time.sleep(delay)
            continue
        return m
    p("fail", "%s 重试耗尽" % what)
    return None

# 业务序列：首帧可能是 ready（握手后立即推送）
first = call({"t": "open", "path": PSD, "ref": 1}, 60, "open")
if first is None:
    sys.exit(3)
# 等 open 后初始渲染的首帧推送（最多 15s）
frame_seen = False
s.settimeout(15)
t0 = time.time()
try:
    while time.time() - t0 < 15:
        raw = recv_frame(15 - (time.time() - t0))
        m = json.loads(raw.decode())
        if m.get("t") == "frame":
            frame_seen = True
            p("push", "首帧 seq=%s %sx%s rev=%s %sB (%.1fs)" % (m.get("seq"), m.get("w"), m.get("h"), m.get("rev"), m.get("bytes"), time.time() - t0))
            break
        p("push", "(等帧时收到 t=%s)" % m.get("t"))
except (socket.timeout, TimeoutError):
    p("warn", "15s 内未收到首帧推送")
r2 = call_retry({"t": "inspect", "ref": 2}, 15, "inspect")
active = (r2 or {}).get("result", {}).get("activeLayer")
r3 = call_retry({"t": "exec", "cmd": "layer.setProps", "params": {"layer": active, "opacity": 0.7}, "ref": 3}, 30, "exec.opacity")
r4 = call_retry({"t": "render", "ref": 4}, 30, "render")
ok = all(x is not None for x in (first, r2, r3, r4))
p("done", "ALL OK frame=%s" % frame_seen if ok and frame_seen else ("ALL OK（无帧推送）" if ok else "PARTIAL/FAIL"))
sys.exit(0 if (ok and frame_seen) else 4)
