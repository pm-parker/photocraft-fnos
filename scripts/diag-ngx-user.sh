#!/usr/bin/env bash
# 用户（Mac Safari/Chrome，192.168.11.159 附近）最近一次真实 PhotoCraft 会话全记录
grep "photocraft" /usr/trim/nginx/logs/access.log | grep -vE "Python-urllib|HeadlessChrome|diag" | tail -40
