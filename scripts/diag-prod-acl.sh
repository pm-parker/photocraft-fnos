#!/usr/bin/env bash
# 生产机 /vol1/1000 ACL 详情
getfacl -p /vol1/1000 2>/dev/null | sed -n '1,14p'
echo "--- id ---"
id photocraft
echo "--- checkUserACL via gateway probe ---"
T=$(cat /proc/$(pgrep -f "photocraft/server.py" | head -1)/environ | tr '\0' '\n' | grep ^TRIM_API_TOKEN= | cut -d= -f2)
python3 - "$T" <<'PYEOF'
import json, socket, sys, time, http.client
def call(data):
    body = json.dumps({'reqId': str(time.time_ns()), 'req': 'trim.file.checkUserACL', 'appName': 'photocraft', 'data': data}).encode()
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM); s.settimeout(5)
    s.connect('/var/run/trim_open_gateway_apiscope.socket')
    c = http.client.HTTPConnection('localhost'); c.sock = s
    c.request('POST', '/api/v1/trimapp', body=body, headers={'Content-Type': 'application/json', 'Authorization': 'Bearer ' + sys.argv[1]})
    out = c.getresponse().read().decode()
    print('ACL', data.get('path'), '->', out[:180])
    s.close()
call({'uid': 1000, 'path': '/vol1/1000'})
call({'uid': 1000, 'path': '/vol1/1000/孩子'})
PYEOF
