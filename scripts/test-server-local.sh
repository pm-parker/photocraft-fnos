#!/usr/bin/env bash
# 本地 Unix socket 回归：验证 server.py 的入口 301、缓存头、404 不缓存、路径穿越。
# 用法：scripts/test-server-local.sh
set -u
cd "$(dirname "$0")/.."
SOCK=/tmp/pc-test.sock
LOG=/tmp/pc-test.log
rm -f "$SOCK" "$LOG"
mkdir -p /tmp/pcwww/app && echo '<html>x</html>' > /tmp/pcwww/index.html && echo 'js' > /tmp/pcwww/a.js && echo 'w' > /tmp/pcwww/app/x.part-aa
SOCKET_PATH=$SOCK WWW_DIR=/tmp/pcwww python3 fpk-native/app/server.py 2>"$LOG" &
SRV=$!
sleep 0.8
python3 - <<'PY'
import socket
S='/tmp/pc-test.sock'
def req(raw):
    c=socket.socket(socket.AF_UNIX); c.connect(S); c.sendall(raw.encode()); c.settimeout(2)
    out=b''
    try:
        while True:
            b=c.recv(65536)
            if not b: break
            out+=b
    except Exception: pass
    c.close(); return out.decode(errors='replace')
H="Host: x\r\nConnection: close\r\n\r\n"
cases=[("入口无尾斜杠","GET /app/photocraft HTTP/1.1\r\n"+H,"301","/app/photocraft/"),
       ("入口带 query","GET /app/photocraft?x=1 HTTP/1.1\r\n"+H,"301","/app/photocraft/?x=1"),
       ("HEAD 入口","HEAD /app/photocraft HTTP/1.1\r\n"+H,"301",None),
       ("首页","GET /app/photocraft/ HTTP/1.1\r\n"+H,"200","no-cache"),
       ("js","GET /app/photocraft/a.js HTTP/1.1\r\n"+H,"200","immutable"),
       ("part","GET /app/photocraft/app/x.part-aa HTTP/1.1\r\n"+H,"200","immutable"),
       ("404","GET /app/photocraft/none.js HTTP/1.1\r\n"+H,"404",None),
       ("穿越","GET /app/photocraft/../server.py HTTP/1.1\r\n"+H,"404",None),
       ("无前缀路径","GET /app/snippets/x/inline0.js HTTP/1.1\r\n"+H,"404",None),
       ("裸根路径","GET / HTTP/1.1\r\n"+H,"404",None)]
ok=0
for name,r,code,must in cases:
    out=req(r); first=out.split('\r\n')[0]
    hdr=[l for l in out.split('\r\n') if l.lower().startswith(('location','cache-control','content-type'))]
    good = (code in first) and (must is None or any(must in l for l in hdr)) and ('immutable' not in ' '.join(hdr) if code=='404' else True)
    ok+=good
    print(f"{'✅' if good else '❌'} {name:12s} {first:28s} {' | '.join(hdr)}")
print(f"\n{ok}/{len(cases)} passed")
PY
kill $SRV 2>/dev/null
echo "--- 耗时日志 ---"; cat "$LOG"; rm -f "$SOCK"
