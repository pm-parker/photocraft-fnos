#!/usr/bin/env bash
# save 路径诊断：OS 写能力 + 服务进程 ACL 环境变量
D=/tmp/pc-studio-out
ls -ld "$D"
runuser -u photocraft -- touch "$D/.wtest" && echo OS-WRITE-OK && rm -f "$D/.wtest" || echo OS-WRITE-FAIL
P=$(pgrep -f "photocraft/server.py" | head -1)
echo "--- server proc env (PC_*) ---"
tr '\0' '\n' < "/proc/$P/environ" | grep -E "^PC_|^GRANT" || echo "(none)"
echo "--- trim ACL for $D as server sees it ---"
