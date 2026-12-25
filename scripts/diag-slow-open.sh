#!/usr/bin/env bash
# 用户报「右键打开一直读取很慢」——看引擎进程与最近日志
echo "=== engine processes ==="
ps aux | grep -E "serve|photocraft" | grep -v grep | head -8
echo "=== recent log (non-json lines) ==="
tail -8 /vol1/@appcenter/photocraft/debug.log
echo "=== log json tail: ts/stage only ==="
grep -o '"ts": [0-9.]*, "uid": [0-9]*, "ua": "[^"]*", "stage": "[a-z_]*"' /vol1/@appcenter/photocraft/debug.log | tail -6
