#!/usr/bin/env bash
# 直接调 trim.file.checkUserACL 验证 403 根因（在 NAS 上以 root 跑）
T=$(cat /proc/$(pgrep -f "photocraft/server.py" | head -1)/environ | tr '\0' '\n' | grep ^TRIM_API_TOKEN= | cut -d= -f2)
python3 - "$T" <<'PYEOF'
import json, socket, sys, time, http.client
body = json.dumps({"reqId": str(time.time_ns()), "req": "trim.file.checkUserACL",
                   "appName": "photocraft",
                   "data": {"uid": 1000, "path": "/vol1/1000/Photos/45.psd"}}).encode()
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM); s.settimeout(5)
s.connect("/var/run/trim_open_gateway_apiscope.socket")
c = http.client.HTTPConnection("localhost")
c.sock = s
c.request("POST", "/api/v1/trimapp", body=body,
          headers={"Content-Type": "application/json", "Authorization": "Bearer " + sys.argv[1]})
r = c.getresponse()
print(r.status, r.read().decode()[:400])
PYEOF
