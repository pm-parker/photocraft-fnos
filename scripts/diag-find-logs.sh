#!/usr/bin/env bash
# 找 fnOS nginx access log 位置（看浏览器真实下载速度与分片命中）
for d in /var/log/nginx /usr/trim/log/nginx /var/log/httpd /volume1/@logs/nginx; do
  [ -d "$d" ] && echo "DIR: $d" && ls -la "$d" | head -6
done
find /var/log /usr/trim -maxdepth 3 -name "*.log" 2>/dev/null | xargs ls -la 2>/dev/null | sort -k5 -rn | head -8
