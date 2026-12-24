#!/usr/bin/env bash
# 生产机 curl 带头探针（避免多层引号地狱）
curl -s --unix-socket /vol1/@appcenter/photocraft/app.sock \
  'http://localhost/app/photocraft/api/nas/status' \
  -H "X-Trim-Userid: 1000" \
  -H "X-Trim-Username: admin" \
  -H "X-Trim-Isadmin: true"
echo
