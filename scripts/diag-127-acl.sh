#!/usr/bin/env bash
# 127 上 Photos 文件 ACL 如何让 photocraft(988) 可读
stat -c '%A %U %G' /vol1/1000/Photos/01-login.png
getfacl -p /vol1/1000/Photos/01-login.png 2>/dev/null
getfacl -p /vol1/1000/Photos 2>/dev/null | sed -n '1,12p'
