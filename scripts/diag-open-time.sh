#!/usr/bin/env bash
# 引擎冷启动 + doc.open + render 全耗时（用户报慢的精确复现）
python3 - <<'PY'
import json, socket, time
s = socket.socket(socket.AF_UNIX); s.settimeout(120)
s.connect("/vol1/@appcenter/photocraft/app.sock")
def send(o): s.sendall((json.dumps(o)+"\n").encode())
def rl(tmo=120):
    s.settimeout(tmo); buf=b""
    try:
        while not buf.endswith(b"\n"):
            b = s.recv(1<<16)
            if not b: break
            buf += b
    except socket.timeout:
        return "<<TIMEOUT %ds>>" % tmo
    return buf.decode(errors="replace").strip()
t0=time.time()
send({"t":"open","path":"/vol1/1000/Photos/45.psd","approveHighMemory":True,"ref":1})
print("open %.2fs: %.140s" % (time.time()-t0, rl()[:140]))
t0=time.time()
send({"t":"render","view":{"x":0,"y":0,"w":900,"h":700},"scale":0.5,"rev":-1,"ref":2})
r = rl()
n = "binary:%d" % len(r)
print("render %.2fs: %s" % (time.time()-t0, n if r.startswith("{") else r[:60]))
PY
