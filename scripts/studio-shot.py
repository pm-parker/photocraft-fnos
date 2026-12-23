#!/usr/bin/env python3
"""Studio 壳的本地视觉回归：起一个 mock 引擎 WS 服务（真协议格式、真实 inspect 数据），
用 Playwright 打开 studio.html，模拟打开文档 → 截图各面板状态。

用法：scripts/studio-shot.py [out-dir]
产物：<out-dir>/studio-{01-open,02-layers,03-adjust,04-history}.png
退出码 0 = 截图全部生成；非 0 = 页面 JS 报错。
"""
import base64, hashlib, json, os, sys, threading, struct
from http.server import HTTPServer, BaseHTTPRequestHandler

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP = os.path.join(ROOT, "fpk-native", "app")
OUT = sys.argv[1] if len(sys.argv) > 1 else "/tmp/studio-shots"
try:
    os.makedirs(OUT, exist_ok=True)
except OSError as exc:
    print("无法创建输出目录 %s: %s" % (OUT, exc), file=sys.stderr)
    sys.exit(1)

# ---- 真实文档形态：45.psd（9 层，含 pixel/fill/group 类型），inspect 字段按引擎实际返回 ----
DOC = {"width": 4500, "height": 3000, "revision": 1, "activeLayer": 9,
       "layers": [
           {"id": 1, "name": "Bg", "kind": "pixel", "visible": True, "opacity": 1.0, "bounds": [0, 0, 4500, 3000]},
           {"id": 2, "name": "Shadow", "kind": "pixel", "visible": True, "opacity": 0.85, "bounds": [800, 1600, 2900, 2900]},
           {"id": 3, "name": "Van", "kind": "pixel", "visible": True, "opacity": 1.0, "bounds": [300, 500, 4200, 2700]},
           {"id": 4, "name": "Side color", "kind": "fill", "visible": True, "opacity": 1.0, "bounds": [300, 500, 4200, 2700]},
           {"id": 5, "name": "Hood", "kind": "pixel", "visible": True, "opacity": 0.6, "bounds": [2200, 500, 4200, 1400]},
           {"id": 6, "name": "Side (Double-click to edit)", "kind": "smart_object", "visible": True, "opacity": 1.0, "bounds": [300, 500, 4200, 2700]},
           {"id": 7, "name": "Roof (Double-click to edit)", "kind": "smart_object", "visible": True, "opacity": 1.0, "bounds": [2200, 1100, 4200, 2700]},
           {"id": 8, "name": "Highlights", "kind": "pixel", "visible": True, "opacity": 0.45, "bounds": [3500, 500, 4200, 2700]},
           {"id": 9, "name": "Lights ON", "kind": "pixel", "visible": False, "opacity": 1.0, "bounds": [0, 0, 0, 0]},
       ],
       "history": ["Open", "Master Opacity Change", "Master Opacity Change", "Layer Order"],
       "canUndo": True, "canRedo": False, "snapshots": []}

PNG_1x1 = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


def _make_frame_png(w=320, h=214):
    """生成测试帧：深灰底 + 棋盘格 + 红块（区分真渲染与占位）。纯 zlib+struct 手拼 PNG。"""
    import zlib
    rows = []
    for y in range(h):
        row = [0]  # filter none
        for x in range(w):
            if (x // 20 + y // 20) % 2 == 0:
                row += [40, 40, 44]
            else:
                row += [52, 52, 58]
        rows.append(bytes(row))
    raw = zlib.compress(b"".join(rows), 6)
    def chunk(typ, data):
        c = struct.pack(">I", len(data)) + typ + data
        return c + struct.pack(">I", zlib.crc32(typ + data) & 0xFFFFFFFF)
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", raw) + chunk(b"IEND", b""))


FRAME_PNG = _make_frame_png()


class H(BaseHTTPRequestHandler):
    def log_message(self, format, *args):  # noqa: A002 - 基类签名要求同名参数
        pass
    def do_GET(self):
        path = self.path.split("?")[0]
        if path.endswith("/studio/ws"):
            return self.upgrade()
        if path.endswith("/studio/") or path.endswith("/studio"):
            self.serve(os.path.join(APP, "studio.html"))
        elif path == "/engine-meta/commands.json":
            self.serve(os.path.join(APP, "engine-meta", "commands.json"))
        elif path == "/favicon.ico":
            self.send_response(204); self.end_headers()
        else:
            self.send_response(404); self.end_headers()
    def serve(self, f):
        try:
            data = open(f, "rb").read()
        except OSError as exc:
            self.send_error(500, str(exc)); return
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8" if f.endswith(".html") else "application/json")
        self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)
    def upgrade(self):
        key = self.headers.get("Sec-WebSocket-Key", "")
        acc = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()  # RFC 6455 §4.2.2 固定算法，非安全用途
        self.send_response(101, "Switching Protocols")
        self.send_header("Upgrade", "websocket"); self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", acc); self.end_headers()
        self.wfile.flush()
        push(self, {"t": "ready", "uid": 1000, "displayName": "admin"})
        # 读循环（客户端帧 mask）
        try:
            while True:
                b = self.rfile.read(2)
                if len(b) < 2: break
                op = b[0] & 0x0f; ln = b[1] & 0x7f; mask = b[1] & 0x80
                if ln == 126: ln = struct.unpack(">H", self.rfile.read(2))[0]
                elif ln == 127: ln = struct.unpack(">Q", self.rfile.read(8))[0]
                mk = self.rfile.read(4) if mask else None
                payload = self.rfile.read(ln)
                if mk: payload = bytes(c ^ mk[i % 4] for i, c in enumerate(payload))
                if op == 8: break
                if op == 9:  # ping → pong（控制帧，回相同 payload）
                    self.send_frame(payload, op=10); continue
                if op == 1: handle(self, json.loads(payload.decode()))
        except (ConnectionError, BrokenPipeError):
            pass


    def send_frame(self, data, op=1):
        """服务端→客户端帧不 mask（RFC 6455）。"""
        hdr = bytes([0x80 | op])
        n = len(data)
        if n < 126: hdr += bytes([n])
        elif n < 65536: hdr += bytes([126]) + struct.pack(">H", n)
        else: hdr += bytes([127]) + struct.pack(">Q", n)
        try:
            self.wfile.write(hdr + data); self.wfile.flush()
        except Exception:
            pass


def push(h, obj):
    """发送一条 JSON 文本帧（协议与真服务端一致：text frame）。"""
    try:
        h.send_frame(json.dumps(obj).encode())
    except Exception:
        pass


def handle(h, m):
    t = m.get("t"); ref = m.get("ref")
    if t == "ping": return push(h, "pong")
    if t == "open":
        push(h, {"t": "ok", "ref": ref, "result": {"path": m.get("path")}, "path": m.get("path"),
                 "displayPath": m.get("path"), "openMs": 312})
        push(h, {"t": "doc", "inspect": DOC})
        push(h, {"t": "frame", "seq": 1, "w": 320, "h": 214, "rev": 1, "bytes": len(FRAME_PNG)}); h.send_frame(FRAME_PNG, op=2)
    elif t == "exec":
        d = dict(DOC); d["revision"] = DOC["revision"] + 1
        d["history"] = DOC["history"] + [m.get("cmd")]
        push(h, {"t": "ok", "ref": ref})
        push(h, {"t": "doc", "inspect": d})
    elif t == "render":
        push(h, {"t": "ok", "ref": ref, "result": {"seq": 2, "rev": 2}})
        push(h, {"t": "frame", "seq": 2, "w": 320, "h": 214, "rev": 2, "bytes": len(FRAME_PNG)}); h.send_frame(FRAME_PNG, op=2)
    elif t == "inspect":
        push(h, {"t": "ok", "ref": ref, "inspect": DOC})
    else:
        push(h, {"t": "err", "ref": ref, "message": "mock: unknown " + str(t)})


def main():
    srv = HTTPServer(("127.0.0.1", 0), H)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    from playwright.sync_api import sync_playwright
    errors = []
    with sync_playwright() as p:
        b = p.chromium.launch(executable_path="/tmp/cft/chrome-linux64/chrome")
        pg = b.new_page(viewport={"width": 1600, "height": 900})
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.on("console", lambda m: errors.append("console." + m.type + ": " + m.text) if m.type == "error" else None)
        pg.goto(f"http://127.0.0.1:{port}/app/photocraft/studio/?path=/vol1/1000/Photos/45.psd")
        pg.wait_for_selector("#layers .layer .thumb", timeout=10000)  # 真实图层行才有缩略图 canvas（占位行没有）
        pg.wait_for_timeout(400)
        pg.screenshot(path=f"{OUT}/studio-01-open.png")
        # 选中一个可见层
        pg.click("#layers .layer:nth-child(4)")
        pg.wait_for_timeout(300)
        pg.screenshot(path=f"{OUT}/studio-02-layers.png")
        pg.click("#tabs .tab[data-tab=adjust]")
        pg.click("#adjbtns button[data-adj=brightnessContrast]")
        pg.wait_for_timeout(300)
        pg.screenshot(path=f"{OUT}/studio-03-adjust.png")
        pg.click("#tabs .tab[data-tab=history]")
        pg.wait_for_timeout(300)
        pg.screenshot(path=f"{OUT}/studio-04-history.png")
        b.close()
    srv.shutdown()
    if errors:
        print("❌ 页面 JS 错误："); [print("   ", e) for e in errors[:10]]; return 2
    print(f"✅ 截图完成 → {OUT}/studio-0{{1..4}}-*.png"); return 0


if __name__ == "__main__":
    sys.exit(main())
