#!/usr/bin/env bash
# 用户最近一次 PhotoCraft 会话：真实下载速度（part-aa/ab + nas/read + studio ws）
tail -2000 /usr/trim/nginx/logs/access.log | grep -E "photocraft" | tail -30
