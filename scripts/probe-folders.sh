#!/usr/bin/env bash
# 探测授权目录查询 API（getSharedAccessibleFolders / getUserAccessibleFolders）+ scope 现状
T=$(cat /proc/$(pgrep -f "photocraft/server.py" | head -1)/environ | tr '\0' '\n' | grep ^TRIM_API_TOKEN= | cut -d= -f2)
echo "--- config/resource ---"
cat /vol1/@appcenter/photocraft/config/resource 2>/dev/null | head -20
echo "--- API probes ---"
python3 - "$T" <<'PYEOF'
import json, socket, sys, time, http.client
def call(req, data):
    body = json.dumps({'reqId': str(time.time_ns()), 'req': req, 'appName': 'photocraft', 'data': data}).encode()
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM); s.settimeout(5)
    s.connect('/var/run/trim_open_gateway_apiscope.socket')
    c = http.client.HTTPConnection('localhost'); c.sock = s
    c.request('POST', '/api/v1/trimapp', body=body, headers={'Content-Type': 'application/json', 'Authorization': 'Bearer ' + sys.argv[1]})
    out = c.getresponse().read().decode()
    print(req, data, '->', out[:300])
    s.close()
call('trim.file.getUserAccessibleFolders', {})
call('trim.file.getSharedAccessibleFolders', {})
call('trim.file.path', {'path': '/vol1/1000/Photos'})
call('trim.file.userAcl', {'uid': 1000, 'path': '/vol1/1000/Photos/45.psd'})
PYEOF
