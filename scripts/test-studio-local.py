#!/usr/bin/env python3
"""Studio WS 协议本地回归：真实引擎 + Unix socket，验证 open/exec/render/save 全链路。

用法：PC_TEST_SOCK=/tmp/pc-test.sock scripts/test-studio-local.py <fixture.psd-or-png>
前置：server.py 已在本地跑（PC_TEST_ACL_ROOTS 指向夹具目录与 PC_TEST_OUT）。
"""
import base64
import json
import os
import socket
import struct
import sys
import time


class Msg:
    """一条 WS 消息。obj 恒为 dict（二进制帧或解析失败时为 {}），payload 为原始字节。"""

    def __init__(self, op, payload, ms):
        self.op = op
        self.payload = payload
        self.ms = ms
        self.obj = {}
        if op == 1:
            try:
                parsed = json.loads(payload)
                if isinstance(parsed, dict):
                    self.obj = parsed
                else:
                    self.obj = {"_raw": parsed}
            except ValueError:
                self.obj = {"_raw": payload.decode("utf-8", "replace")}

    @property
    def t(self):
        return self.obj.get("t")

    @property
    def ref(self):
        return self.obj.get("ref")

    def __repr__(self):
        return "Msg(op=%d, %s)" % (self.op, self.obj if self.op == 1 else "%d bytes" % len(self.payload))


FIXTURE = sys.argv[1]
SOCK = os.environ.get("PC_TEST_SOCK", "/tmp/pc-test.sock")
OUT_DIR = os.environ.get("PC_TEST_OUT", "/tmp/pc-studio-out")
try:
    os.makedirs(OUT_DIR, exist_ok=True)
except OSError as exc:
    sys.stderr.write("cannot create %s: %s\n" % (OUT_DIR, exc))
    sys.exit(2)

c = socket.socket(socket.AF_UNIX)
c.connect(SOCK)
key = base64.b64encode(os.urandom(16)).decode()
c.sendall(("GET /app/photocraft/studio/ws HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
           f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n"
           "X-Trim-Userid: 1000\r\nX-Trim-Username: tester\r\n\r\n").encode())
buf = b""
while b"\r\n\r\n" not in buf:
    buf += c.recv(4096)
head, rest = buf.split(b"\r\n\r\n", 1)
if b" 101 " not in head.split(b"\r\n")[0]:
    sys.stderr.write("handshake failed: %r\n" % head[:200])
    sys.exit(2)
print("✅ handshake 101")


def recv_exact(n):
    global rest
    while len(rest) < n:
        chunk = c.recv(65536)
        if not chunk:
            raise EOFError("socket closed")
        rest += chunk
    out, rest = rest[:n], rest[n:]
    return out


def send_frame(op, data):
    hdr = bytes([0x80 | op])
    n = len(data)
    mk = os.urandom(4)
    if n < 126:
        hdr += bytes([0x80 | n])
    elif n < 65536:
        hdr += bytes([0x80 | 126]) + struct.pack(">H", n)
    else:
        hdr += bytes([0x80 | 127]) + struct.pack(">Q", n)
    c.sendall(hdr + mk + bytes(d ^ mk[i % 4] for i, d in enumerate(data)))


def send(obj):
    send_frame(0x1, json.dumps(obj).encode())


def recv_msg():
    """读一条完整消息（处理 ping 自动回 pong、分片续帧）。"""
    t0 = time.time()
    payload = b""
    while True:
        b1, b2 = recv_exact(2)
        fin, op = b1 & 0x80, b1 & 0x0F
        ln = b2 & 0x7F
        if ln == 126:
            ln = struct.unpack(">H", recv_exact(2))[0]
        elif ln == 127:
            ln = struct.unpack(">Q", recv_exact(8))[0]
        mk = recv_exact(4) if b2 & 0x80 else None
        data = recv_exact(ln)
        if mk:
            data = bytes(d ^ mk[i % 4] for i, d in enumerate(data))
        if op == 0x9:
            send_frame(0xA, data)
            continue
        if op == 0xA:
            continue
        payload += data
        if fin:
            return Msg(op, payload, (time.time() - t0) * 1000)


def expect(pred, timeout=30.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        m = recv_msg()
        if pred(m):
            m.ms = (time.time() - t0) * 1000
            return m
    raise TimeoutError("expected message not arrived")


ok = 0
total = 0


def check(name, cond, extra=""):
    global ok, total
    total += 1
    ok += bool(cond)
    print(("✅" if cond else "❌"), name, extra)


def is_reply(m, ref):
    return m.op == 1 and m.ref == ref and m.t in ("ok", "err", "saved")


m = expect(lambda m: m.op == 1 and m.t == "ready")
check("ready", m.obj.get("uid") == 1000, json.dumps(m.obj)[:80])

# ---- open ----
t0 = time.time()
send({"t": "open", "ref": 1, "path": os.path.abspath(FIXTURE)})
m = expect(lambda m: is_reply(m, 1))
open_ms = (time.time() - t0) * 1000
check("open", m.t == "ok", "%.0fms %s" % (open_ms, json.dumps(m.obj)[:160]))
if m.t == "err":
    sys.exit(1)
doc = expect(lambda m: m.op == 1 and m.t == "doc")
ins = doc.obj.get("inspect") or {}
layers = ins.get("layers") or []
check("doc inspect pushed", "layers" in ins, "layers=%d rev=%s" % (len(layers), ins.get("revision")))

# ---- frame: text header + binary PNG ----
fr = expect(lambda m: m.op == 1 and m.t == "frame")
check("frame header", fr.obj.get("w", 0) > 0 and fr.obj.get("h", 0) > 0,
      "%sx%s bytes=%s %.0fms" % (fr.obj.get("w"), fr.obj.get("h"), fr.obj.get("bytes"), fr.ms))
png = expect(lambda m: m.op == 2)
check("frame png", png.payload[:8] == b"\x89PNG\r\n\x1a\n" and len(png.payload) == fr.obj.get("bytes"),
      "%d bytes" % len(png.payload))

# ---- exec: 选像素层 → invert → rev 前进 → 帧变化 ----
# 夹具激活层是 Fill 层（invert 不可用，引擎会明确报错），先 layer.select 到 Background 像素层
bg = next((l["id"] for l in layers if l["kind"] == "Pixel"), None)
if bg is not None:
    send({"t": "exec", "ref": 11, "cmd": "layer.select", "params": {"layer": bg}})
    m = expect(lambda m: is_reply(m, 11))
    check("exec layer.select", m.t == "ok", "layer=%s %.0fms" % (bg, m.ms))
    expect(lambda m: m.op == 1 and m.t == "doc")
    expect(lambda m: m.op == 1 and m.t == "frame")
    expect(lambda m: m.op == 2)
else:
    check("layer.select skipped (no pixel layer)", True)
send({"t": "exec", "ref": 2, "cmd": "image.adjustments.invert"})
m = expect(lambda m: is_reply(m, 2))
check("exec invert", m.t == "ok", "%.0fms" % m.ms)
doc2 = expect(lambda m: m.op == 1 and m.t == "doc")
ins2 = doc2.obj.get("inspect") or {}
check("rev advanced", ins2.get("revision", 0) > ins.get("revision", 0),
      "rev %s -> %s" % (ins.get("revision"), ins2.get("revision")))
expect(lambda m: m.op == 1 and m.t == "frame")
png2 = expect(lambda m: m.op == 2)
check("frame after edit differs", png2.payload != png.payload)

# ---- undo ----
send({"t": "exec", "ref": 3, "cmd": "edit.undo"})
m = expect(lambda m: is_reply(m, 3))
check("exec undo", m.t == "ok", "%.0fms" % m.ms)
expect(lambda m: m.op == 1 and m.t == "doc")
expect(lambda m: m.op == 1 and m.t == "frame")
expect(lambda m: m.op == 2)

# ---- layer.setProps visible（对第一层切换，不论 kind）----
if layers:
    lid = layers[0]["id"]
    want = not layers[0]["visible"]
    send({"t": "exec", "ref": 4, "cmd": "layer.setProps", "params": {"layer": lid, "visible": want}})
    m = expect(lambda m: is_reply(m, 4))
    check("exec layer.setProps", m.t == "ok", json.dumps(m.obj)[:120])
    doc3 = expect(lambda m: m.op == 1 and m.t == "doc")
    vis = {l["id"]: l["visible"] for l in (doc3.obj.get("inspect") or {}).get("layers", [])}
    check("layer visible flipped", vis.get(lid) == want, "layer %s visible=%s" % (lid, vis.get(lid)))
    expect(lambda m: m.op == 1 and m.t == "frame")
    expect(lambda m: m.op == 2)
else:
    check("layer.setProps skipped (no layers)", True)

# ---- explicit render ----
send({"t": "render", "ref": 5})
fr3 = expect(lambda m: m.op == 1 and m.t == "frame")
expect(lambda m: m.op == 2)
m = expect(lambda m: m.ref == 5 and m.t in ("ok", "err"))
check("explicit render ok", m.t == "ok", "%.0fms" % fr3.ms)

# ---- save（跨目录：夹具目录 != OUT_DIR，走 tmp+move 路径）----
out_path = os.path.join(OUT_DIR, "studio-save-%d.png" % int(time.time()))
send({"t": "save", "ref": 6, "path": out_path})
m = expect(lambda m: is_reply(m, 6))
check("save", m.t == "saved" and os.path.exists(out_path), "%.0fms size=%s" % (m.ms, m.obj.get("size")))
if os.path.exists(out_path):
    try:
        with open(out_path, "rb") as fh:
            magic = fh.read(8)
    except OSError as exc:
        magic = b""
        print("read back failed:", exc)
    check("saved is PNG", magic == b"\x89PNG\r\n\x1a\n")
    send({"t": "save", "ref": 7, "path": out_path})
    m = expect(lambda m: is_reply(m, 7))
    if m.t == "err" and m.obj.get("code") == "busy":
        time.sleep(1.0)  # saved 应答后 _push_doc 仍在后台（瞬态 busy 窗口），稍候重发
        send({"t": "save", "ref": 7, "path": out_path})
        m = expect(lambda m: is_reply(m, 7))
    check("save existing → exists", m.t == "err" and m.obj.get("code") == "exists", json.dumps(m.obj)[:100])

# ---- save 到系统路径必须拒绝 ----
send({"t": "save", "ref": 8, "path": "/etc/pc-evil.png"})
m = expect(lambda m: is_reply(m, 8))
check("save forbidden rejected", m.t == "err" and m.obj.get("code") in ("forbidden", "not_found"),
      json.dumps(m.obj)[:100])

# ---- 打开不存在的文件 ----
send({"t": "open", "ref": 9, "path": os.path.dirname(os.path.abspath(FIXTURE)) + "/__nope__.png"})
m = expect(lambda m: is_reply(m, 9))
check("open missing → not_found", m.t == "err" and m.obj.get("code") == "not_found", json.dumps(m.obj)[:100])

# ---- close + ping/pong ----
send({"t": "close", "ref": 10})
m = expect(lambda m: m.ref == 10 and m.t == "ok")
check("close", True)
send("ping")  # JSON 字符串形式
m = expect(lambda m: m.op == 1 and m.obj.get("_raw") == "pong")
check("ping/pong (json string)", True)
send_frame(0x1, b"ping")  # 裸文本形式
m = expect(lambda m: m.op == 1 and m.obj.get("_raw") == "pong")
check("ping/pong (raw text)", True)

send_frame(0x8, struct.pack(">H", 1000))
print("\n%d/%d passed" % (ok, total))
c.close()
sys.exit(0 if ok == total else 1)
