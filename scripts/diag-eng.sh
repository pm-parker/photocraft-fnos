#!/usr/bin/env bash
# 引擎进程卡死检查：旧引擎僵住？ps + free 一次看全
PIDS=$(pgrep -f "photocraft-cli serve" | tr '\n' ' ')
echo "pids: $PIDS"
for p in $PIDS; do ps -o pid=,etime=,%mem=,rss=,stat= -p "$p" --no-headers 2>/dev/null; done
free -m | sed -n '2p'
