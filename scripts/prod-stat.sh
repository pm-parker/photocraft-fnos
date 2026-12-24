#!/usr/bin/env bash
# 生产机 stat 探针（URL 编码路径）
curl -s --unix-socket /vol1/@appcenter/photocraft/app.sock \
  'http://localhost/app/photocraft/nas/stat?path=/vol1/1000/Photos' \
  -H "X-Trim-Userid: 1000" \
  -H "X-Trim-Username: admin"
echo
