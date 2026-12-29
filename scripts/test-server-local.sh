#!/usr/bin/env bash
# 本地 Unix socket 回归：验证 server.py 的入口 301、缓存头、404 不缓存、路径穿越。
# 用法：scripts/test-server-local.sh
set -u
cd "$(dirname "$0")/.."
SOCK=/tmp/pc-test.sock
LOG=/tmp/pc-test.log
rm -f "$SOCK" "$LOG"
mkdir -p /tmp/pcwww/app/chunks && echo '<html>x</html>' > /tmp/pcwww/index.html && echo 'js' > /tmp/pcwww/a.js && printf 'w' > /tmp/pcwww/app/x.part-aa && printf '\x1f\x8b\x08\x00' > /tmp/pcwww/app/chunks/pc-0123456789abcdef-00.part && echo '{}' > /tmp/pcwww/app/chunks.json
# NAS 端点测试夹具（网关身份头在无 socket 模式下注入 admin——server.py 的 _get_gateway_user 直连 socket 时无头则 uid=None）
mkdir -p /tmp/nas-fixture/Photos && printf 'hello nas' > /tmp/nas-fixture/Photos/a.png && printf 'BBBB' > /tmp/nas-fixture/Photos/b.psd
# 未授权目录（OS 层 000 权限）：验证 _nas_list 的 EACCES→403 needAuth 语义（0.29.2）
mkdir -p /tmp/nas-fixture/Locked && printf 'secret' > /tmp/nas-fixture/Locked/x.png && chmod 000 /tmp/nas-fixture/Locked
# NAS 文件代理夹具：高压缩比文件（走 gzip）+ 随机文件（回退原字节）+ >2 片的大文件
mkdir -p /tmp/pcnas && head -c 300000 /dev/zero > /tmp/pcnas/zero.bin && head -c 200000 /dev/urandom > /tmp/pcnas/rand.bin && head -c 1500000 /dev/urandom > /tmp/pcnas/big.bin
SOCKET_PATH=$SOCK WWW_DIR=/tmp/pcwww PC_TEST_ACL_ROOTS=/tmp/pcnas:/tmp/nas-fixture PC_TEST_VOLUME_PREFIX=/tmp/ PC_GRANTS_PATH=/tmp/pc-test-grants.json python3 fpk-native/app/server.py 2>"$LOG" &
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
    c.close(); return out
req_bytes=req
def text(raw):
    return req_bytes(raw).decode(errors='replace')
def body(raw):
    r=req_bytes(raw); i=r.find(b'\r\n\r\n'); return (r[:i].decode(errors='replace'), r[i+4:])
def req(raw):
    return req_bytes(raw).decode(errors='replace')
import gzip as _gz
H="Host: x\r\nConnection: close\r\n\r\n"
HU="Host: x\r\nConnection: close\r\nX-Trim-Userid: 1000\r\nX-Trim-Isadmin: true\r\nX-Trim-Username: admin\r\n\r\n"
cases=[("入口无尾斜杠","GET /app/photocraft HTTP/1.1\r\n"+H,"301","/app/photocraft/"),
       ("入口带 query","GET /app/photocraft?x=1 HTTP/1.1\r\n"+H,"301","/app/photocraft/?x=1"),
       ("HEAD 入口","HEAD /app/photocraft HTTP/1.1\r\n"+H,"301",None),
       ("首页","GET /app/photocraft/ HTTP/1.1\r\n"+H,"200","no-cache"),
       ("js","GET /app/photocraft/a.js HTTP/1.1\r\n"+H,"200","immutable"),
       ("part 完整","GET /app/photocraft/app/x.part-aa HTTP/1.1\r\n"+H,"200","Accept-Ranges: bytes"),
       ("part Range a-b","GET /app/photocraft/app/x.part-aa HTTP/1.1\r\nRange: bytes=0-0\r\n"+H,"206","bytes 0-0/1"),
       ("part Range 越界","GET /app/photocraft/app/x.part-aa HTTP/1.1\r\nRange: bytes=99-\r\n"+H,"416",None),
       ("part Range 格式错","GET /app/photocraft/app/x.part-aa HTTP/1.1\r\nRange: bytes=abc\r\n"+H,"416",None),
       ("404","GET /app/photocraft/none.js HTTP/1.1\r\n"+H,"404",None),
       ("404 带 Range","GET /app/photocraft/none.part-aa HTTP/1.1\r\nRange: bytes=0-\r\n"+H,"404",None),
       ("turbo part 无编码头","GET /app/photocraft/app/chunks/pc-0123456789abcdef-00.part HTTP/1.1\r\n"+H,"200","Accept-Ranges: bytes"),
       ("chunks.json 不缓存","GET /app/photocraft/app/chunks.json HTTP/1.1\r\n"+H,"200","no-cache"),
       ("穿越","GET /app/photocraft/../server.py HTTP/1.1\r\n"+H,"404",None),
       ("无前缀路径","GET /app/snippets/x/inline0.js HTTP/1.1\r\n"+H,"404",None),
       ("裸根路径","GET / HTTP/1.1\r\n"+H,"404",None),
       # ---- NAS 文件代理：无 token / 无网关头时的拒绝路径 ----
       ("nas status 无头","GET /app/photocraft/api/nas/status HTTP/1.1\r\n"+H,"200",'"available": false'),
       ("nas file 无头","GET /app/photocraft/api/nas/file?path=/tmp/pcwww/index.html HTTP/1.1\r\n"+H,"401","unauthenticated"),
       # 本地回归开了 PC_TEST_ACL_ROOTS 旁路（覆盖 /tmp/pcnas），/tmp/pcwww 不在其中 → ACL 拒绝 → 403；生产无此变量走 trim API 返回 502
       ("nas file ACL 外路径","GET /app/photocraft/api/nas/file?path=/tmp/pcwww/index.html HTTP/1.1\r\n"+HU,"403","permission_denied"),
       ("nas save 无头","POST /app/photocraft/api/nas/save?path=/tmp/x.png HTTP/1.1\r\nContent-Length: 4\r\n"+H+"abcd","401","unauthenticated"),
       ("nas 非法路径","GET /app/photocraft/api/nas/file?path=relative.png HTTP/1.1\r\n"+HU,"400","invalid_path"),
       ("nas 禁系统路径","GET /app/photocraft/api/nas/file?path=/etc/passwd HTTP/1.1\r\n"+HU,"403","forbidden_path"),
       ("nas 未知子路由","GET /app/photocraft/api/nas/none HTTP/1.1\r\n"+HU,"404",None),
       ("api 不可缓存","GET /app/photocraft/api/nas/status HTTP/1.1\r\n"+H,"200","no-store")]
G="X-Trim-Userid: 1000\r\nX-Trim-Username: tester\r\n"
cases += [
    ("me 无身份","GET /app/photocraft/me HTTP/1.1\r\n"+H,"200",None),
    ("stat 有身份","GET /app/photocraft/nas/stat?path=/tmp/nas-fixture/Photos/a.png HTTP/1.1\r\n"+G+H,"200","len\": 9"),
    ("stat 无身份","GET /app/photocraft/nas/stat?path=/tmp/nas-fixture/Photos/a.png HTTP/1.1\r\n"+H,"401",None),
    ("stat 越权路径","GET /app/photocraft/nas/stat?path=/etc/passwd HTTP/1.1\r\n"+G+H,"403",None),
    ("read 全文","GET /app/photocraft/nas/read?path=/tmp/nas-fixture/Photos/a.png HTTP/1.1\r\n"+G+H,"200","hello nas"),
    ("read Range","GET /app/photocraft/nas/read?path=/tmp/nas-fixture/Photos/a.png HTTP/1.1\r\nRange: bytes=0-3\r\n"+G+H,"206","bytes 0-3/9"),
    ("read 404","GET /app/photocraft/nas/read?path=/tmp/nas-fixture/Photos/none.png HTTP/1.1\r\n"+G+H,"404",None),
    ("list 目录","GET /app/photocraft/nas/list?dir=/tmp/nas-fixture/Photos HTTP/1.1\r\n"+G+H,"200","a.png"),
    ("list 未授权目录→403 needAuth","GET /app/photocraft/nas/list?dir=/tmp/nas-fixture/Locked HTTP/1.1\r\n"+G+H,"403","needAuth"),
    ("pick 页","GET /app/photocraft/nas/pick?mode=open HTTP/1.1\r\n"+G+H,"200","fnosPick"),
    # ---- 动态授权边界（0.30.0）----
    ("grant 无身份","POST /app/photocraft/api/nas/grant HTTP/1.1\r\nContent-Length: 22\r\n"+H+"{\"path\":\"/vol1/x/y\"}","401","unauthenticated"),
    ("grant 非法路径","POST /app/photocraft/api/nas/grant HTTP/1.1\r\nContent-Length: 19\r\n"+G+H+"{\"path\":\"relative\"}","400","invalid_path"),
    ("grant 系统路径拒绝","POST /app/photocraft/api/nas/grant HTTP/1.1\r\nContent-Length: 22\r\n"+G+H+"{\"path\":\"/etc/passwd\"}","400","invalid_path"),
    ("grant 不存在目录→403","POST /app/photocraft/api/nas/grant HTTP/1.1\r\nContent-Length: 32\r\n"+G+H+"{\"path\":\"/tmp/pcwww/secret-dir\"}","403","needAuth"),
    ("grant fixture目录→200","POST /app/photocraft/api/nas/grant HTTP/1.1\r\nContent-Length: 34\r\n"+G+H+"{\"path\":\"/tmp/nas-fixture/Photos\"}","200","persisted"),
    ("grant 落盘验证","GET /app/photocraft/api/nas/status HTTP/1.1\r\n"+H,"200","available"),
    # 动态集合解锁验证：grant 后 browse 新目录（之前不在任何授权根内）→ 200；
    # 未 grant 的对照目录（在 PC_TEST_ACL_ROOTS 内但 grant_roots 只含 nas-fixture？——
    # 注意 test 模式 grant_roots 也读 PC_TEST_ACL_ROOTS，故 /tmp/pcnas 也在边界内，
    # 这条只是验证边界判定不误伤；真正的「集合解锁」由函数级单测覆盖）
    ("grant 后 list fixture→200","GET /app/photocraft/nas/list?dir=/tmp/nas-fixture/Photos HTTP/1.1\r\n"+G+H,"200","a.png"),
]
ok=0
for name,r,code,must in cases:
    out=req(r); first=out.split('\r\n')[0]; bodytxt=out.split('\r\n\r\n',1)[-1]
    hdr=[l for l in out.split('\r\n') if l.lower().startswith(('location','cache-control','content-type','accept-ranges','content-range','content-encoding'))]
    good = (code in first) and (must is None or any(must in l for l in hdr) or must in bodytxt) and ('immutable' not in ' '.join(hdr) if code in ('404','416') else True) and sum(1 for l in hdr if l.lower().startswith('accept-ranges'))<=1
    ok+=good
    print(f"{'✅' if good else '❌'} {name:12s} {first:28s} {' | '.join(hdr)}")
print(f"\n{ok}/{len(cases)} passed")

# ---- NAS 文件代理：meta / 分片 / gzip / 回退 / 越界 ----
import json, urllib.parse as _up
P='/app/photocraft/api/nas/file?path='+_up.quote('/tmp/pcnas/zero.bin')
q=f'GET {P}&meta=1 HTTP/1.1\r\n{HU}'
hdr,b=body(q); j=json.loads(b)
print(('✅' if j.get('size')==300000 else '❌'), 'nas meta size', j.get('size'))
q=f'GET {P}&part=0&psize=100000 HTTP/1.1\r\n{HU}'
hdr,b=body(q)
ok = 'X-PC-Gzip: 1' in hdr and _gz.decompress(b)==b'\x00'*100000
print(('✅' if ok else '❌'), 'nas part0 gzip→解压一致', len(b), 'bytes')
q=f'GET {P}&part=2&psize=100000 HTTP/1.1\r\n{HU}'
hdr,b=body(q)
ok = 'X-PC-Gzip: 1' in hdr and len(_gz.decompress(b))==100000 and 'X-PC-Part-Index: 2' in hdr
print(('✅' if ok else '❌'), 'nas 末片 (part2)')
q=f'GET {P}&part=3&psize=100000 HTTP/1.1\r\n{HU}'
print(('✅' if '416' in text(q).split('\r\n')[0] else '❌'), 'nas part 越界→416')
q='GET /app/photocraft/api/nas/file?path='+_up.quote('/tmp/pcnas/rand.bin')+'&part=0&psize=200000 HTTP/1.1\r\n'+HU
hdr,b=body(q)
ok = 'X-PC-Gzip: 0' in hdr and len(b)==200000 and b==open('/tmp/pcnas/rand.bin','rb').read()
print(('✅' if ok else '❌'), 'nas 随机字节→回退原字节 (X-PC-Gzip: 0)')
q='GET /app/photocraft/api/nas/file?path='+_up.quote('/tmp/pcnas/big.bin')+'&part=1&psize=524288 HTTP/1.1\r\n'+HU
hdr,b=body(q)
raw=_gz.decompress(b) if 'X-PC-Gzip: 1' in hdr else b   # 随机内容 gzip 无收益→服务端回退原字节，两种都合法
ok = raw==open('/tmp/pcnas/big.bin','rb').read()[524288:1048576] and 'X-PC-Part-Index: 1' in hdr
print(('✅' if ok else '❌'), 'nas 多片中段对齐 (big.bin part1 == [512K,1M))', 'gzip' if 'X-PC-Gzip: 1' in hdr else 'raw')

# ---- Studio 壳页面与命令表 ----
q='GET /app/photocraft/studio HTTP/1.1\r\n'+HU
hdr,_=body(q)
print(('✅' if '302' in hdr.split('\r\n')[0] and '/studio/' in hdr else '❌'), 'studio 入口 302 → /studio/')
q='GET /app/photocraft/studio/ HTTP/1.1\r\n'+HU
hdr,b=body(q)
ok = '200' in hdr.split('\r\n')[0] and 'no-cache' in hdr.lower() and b'PhotoCraft Studio' in b and b'studio/ws' in b
print(('✅' if ok else '❌'), 'studio.html 200 + no-cache + 含 WS 地址', len(b), 'bytes')
q='GET /app/photocraft/studio/engine-meta/commands.json HTTP/1.1\r\n'+HU
hdr,b=body(q)
try:
    cmds=json.loads(b); ok = '200' in hdr.split('\r\n')[0] and isinstance(cmds,list) and any(c['id']=='paint.stroke' for c in cmds)
except Exception: ok=False
print(('✅' if ok else '❌'), 'engine-meta/commands.json 200 + JSON 数组含 paint.stroke')
q='GET /app/photocraft/studio/../server.py HTTP/1.1\r\n'+HU
print(('✅' if '404' in text(q).split('\r\n')[0] else '❌'), 'studio 路径穿越 → 404')
PY
kill $SRV 2>/dev/null
echo "--- 耗时日志 ---"; cat "$LOG"; rm -f "$SOCK"
