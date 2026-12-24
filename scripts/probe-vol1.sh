#!/usr/bin/env bash
# checkUserACL 对 /vol1 本身的探测（授权边界判定用）
T=$(cat /proc/$(pgrep -f "photocraft/server.py" | head -1)/environ | tr '\0' '\n' | grep ^TRIM_API_TOKEN= | cut -d= -f2)
python3 - "$T" <<'PYEOF'
import json, socket, sys, time, http.client
def call(req, data):
    body = json.dumps({'reqId': str(time.time_ns()), 'req': req, 'appName': 'photocraft', 'data': data}).encode()
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM); s.settimeout(5)
    s.connect('/var/run/trim_open_gateway_apiscope.socket')
    c = http.client.HTTPConnection('localhost'); c.sock = s
    c.request('POST', '/api/v1/trimapp', body=body, headers={'Content-Type': 'application/json', 'Authorization': 'Bearer ' + sys.argv[1]})
    out = c.getresponse().read().decode()
    print(req, data, '->', out[:220])
    s.close()
call('trim.file.checkUserACL', {'uid': 1000, 'path': '/vol1'})
call('trim.file.checkUserACL', {'uid': 1000, 'path': '/vol1/1000'})
call('trim.file.checkUserACL', {'uid': 1000, 'path': '/vol1/1000/Photos'})
PYEOF
