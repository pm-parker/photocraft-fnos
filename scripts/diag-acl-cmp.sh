#!/usr/bin/env bash
# 127 vs 147 的 /vol1/1000 ACL 对比（找 fnOS 版本行为差异）
echo "=== 147 /vol1/1000 full ACL ==="
getfacl -p /vol1/1000 2>/dev/null
echo "=== named users/groups (non-base) ==="
getfacl -p /vol1/1000 2>/dev/null | grep -E "^user:[0-9]+|^group:[0-9]+" || echo "(none)"
echo "=== 147 fnOS version ==="
cat /usr/trim/etc/version 2>/dev/null || cat /etc/version 2>/dev/null || echo "unknown"
