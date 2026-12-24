#!/usr/bin/env bash
# 147 Photos 完整 ACL + 目录列表（root 能看，photocraft 能吗？）
echo "=== full ACL ==="
getfacl -p /vol1/1000/Photos 2>/dev/null
echo "=== runuser ls ==="
runuser -u photocraft -- ls /vol1/1000/Photos 2>&1 | head -4
echo "rc=$?"
