#!/usr/bin/env bash
# 探测 listVolumeRoots 各变体（在 NAS 上以 root 跑）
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
call('trim.file.listVolumeRoots', {})
call('trim.file.listVolumeRoots', {'uid': 1000})
call('trim.storage.listVolumeRoots', {})
call('trim.file.listRoots', {})
call('trim.file.list', {'path': '/vol1'})
PYEOF
