#!/usr/bin/env bash
# server.py 本体是否还活着 + socket 文件状态
ls -la /vol1/@appcenter/photocraft/app.sock 2>&1
ps aux | grep -E "server.py" | grep -v grep | head -3
ss -x | grep app.sock | head -3
tail -3 /vol1/@appcenter/photocraft/debug.log | cut -c1-200
