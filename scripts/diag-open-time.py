#!/usr/bin/env python3
"""直连 server.py 的 engine JSON-RPC（app.sock）测 open/render 耗时。
协议：JSON-RPC over unix socket，{"id":n,"method":...,"params":{...}}，每行一个应答。
（注意：不是 studio WS 的 {"t":...,"ref":...} 协议——那层已由 e2e/回归覆盖。）
"""
import json, socket, sys, time

SOCK = sys.argv[1] if len(sys.argv) > 1 else "/vol1/@appcenter/photocraft/app.sock"
s = socket.socket(socket.AF_UNIX); s.settimeout(150)
s.connect(SOCK)
f = s.makefile("rwb")

def call(i, method, params=None, tmo=150):
    req = {"id": i, "method": method}
    if params is not None:
        req["params"] = params
    t0 = time.time()
    f.write((json.dumps(req) + "\n").encode()); f.flush()
    s.settimeout(tmo)
    line = f.readline()
    return time.time() - t0, line.decode(errors="replace").strip()

dt, r = call(1, "ping")
print("ping %.2fs: %.80s" % (dt, r))
dt, r = call(2, "doc.open", {"path": "/vol1/1000/Photos/45.psd", "approveHighMemory": True})
print("doc.open %.2fs: %.140s" % (dt, r))
dt, r = call(3, "doc.render", {"view": {"x": 0, "y": 0, "w": 900, "h": 700}, "scale": 0.5, "rev": -1}, tmo=120)
print("doc.render %.2fs: %d bytes" % (dt, len(r)))
