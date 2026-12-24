#!/usr/bin/env bash
# 147 「孩子」目录完整 ACL（找 named user 条目：fnOS 授权是否把 photocraft 加进去）
getfacl -p '/vol1/1000/孩子' 2>/dev/null
