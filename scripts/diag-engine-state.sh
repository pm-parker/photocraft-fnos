#!/usr/bin/env bash
# 引擎进程状态：存活时长 + 内存（用户报打开慢）
PIDS=$(pgrep -f "photocraft-cli serve" | tr '\n' ' ')
echo "engine pids: $PIDS"
for p in $PIDS; do
  ps -o pid,etime,%mem,rss,args -p "$p" --no-headers 2>/dev/null | cut -c1-120
done
free -m | head -2
echo "=== 45.psd open 耗时实测（现有引擎） ==="
python3 - <<'PY'
import json, socket, time
s = socket.socket(socket.AF_UNIX); s.settimeout(90)
s.connect("/vol1/@appcenter/photocraft/app.sock")
def send(o): s.sendall((json.dumps(o)+"\n").encode())
def rl(tmo=90):
    s.settimeout(tmo); buf=b""
    while not buf.endswith(b"\n"):
        buf += s.recv(65536)
    return buf.decode(errors="replace").strip()
send({"t":"ping","ref":0}); print("ping:", rl(10)[:80])
t0=time.time()
send({"t":"open","path":"/vol1/1000/Photos/45.psd","ref":1})
r = rl(90)
print("open %.2fs: %.120s" % (time.time()-t0, r))
t0=time.time()
send({"t":"render","view":{"x":0,"y":0,"w":900,"h":700},"scale":0.5,"rev":-1,"ref":2})
r2 = rl(90)
print("render %.2fs: %.80s" % (time.time()-t0, r2))
PY
