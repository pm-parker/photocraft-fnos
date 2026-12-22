#!/usr/bin/env bash
# GitHub 推送重试：通道恢复后自动建仓（若不存在）+ 推 main/tags。
# 用法: scripts/github-push-retry.sh [max_attempts]   默认 60 次 × 60s 间隔 ≈ 1 小时
set -uo pipefail
cd "$(dirname "$0")/.."

REPO="https://github.com/pm-parker/photocraft-fnos.git"
MAX="${1:-60}"
LOG=/tmp/github-push-retry.log
echo "$(date '+%F %T') retry loop start (max=$MAX)" >> "$LOG"

for i in $(seq 1 "$MAX"); do
  if timeout 20 git ls-remote --heads "$REPO" >/dev/null 2>&1; then
    echo "$(date '+%F %T') channel UP (attempt $i)" >> "$LOG"
    # 通道通：建仓（若已存在忽略报错）再推
    gh repo create pm-parker/photocraft-fnos --public --description "PhotoCraft fnOS edition: native app packaging for fnOS app store" 2>>"$LOG" || true
    if git push -u origin main --tags >>"$LOG" 2>&1; then
      echo "$(date '+%F %T') PUSH OK" >> "$LOG"
      exit 0
    fi
    echo "$(date '+%F %T') push failed, continue retrying" >> "$LOG"
  else
    echo "$(date '+%F %T') attempt $i: channel down" >> "$LOG"
  fi
  sleep 60
done
echo "$(date '+%F %T') give up after $MAX attempts" >> "$LOG"
exit 1
