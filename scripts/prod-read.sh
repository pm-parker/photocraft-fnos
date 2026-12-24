#!/usr/bin/env bash
# 生产机 read 探针：读 Photos 下第一个 jpg 前 32 字节（206 分片头）
F=$(find /vol1/1000/Photos -name '*.jpg' 2>/dev/null | head -1)
P=$(python3 -c "import urllib.parse,sys; print(urllib.parse.quote(sys.argv[1]))" "$F")
echo "file: $F"
curl -s --unix-socket /vol1/@appcenter/photocraft/app.sock \
  "http://localhost/app/photocraft/nas/read?path=$P" \
  -H "X-Trim-Userid: 1000" -H "X-Trim-Username: admin" \
  -H "Range: bytes=0-31" -o /dev/null -w "read: %{http_code} %{size_download}B\n"
