#!/usr/bin/env bash
# 在 fnOS 机器上以 root 身份执行命令（密码经 stdin 传给 sudo -S，不出现在命令行/日志）。
#
#   scripts/fnos-sudo.sh [test|prod] 'command'    # 默认 test
#
# test → h523034406@192.168.11.127 (trim-91f5)
# prod → h523034406@192.168.11.147 (fnos，生产，谨慎操作)
#
# 密码存 scripts/.fnos-passwords.env（已 gitignore，禁止提交/外传）。
set -euo pipefail

TARGET="${1:-test}"
CMD="${2:-}"
[ -n "$CMD" ] || { echo "usage: $0 [test|prod] 'command'" >&2; exit 2; }

case "$TARGET" in
  test) HOST="h523034406@192.168.11.127" ;;
  prod) HOST="h523034406@192.168.11.147" ;;
  *) echo "$0: 未知目标 $TARGET（test|prod）" >&2; exit 2 ;;
esac

# shellcheck source=/dev/null
source "$(dirname "$0")/.fnos-passwords.env"
PW_VAR="PW_${TARGET}"
PW="${!PW_VAR:-}"
[ -n "$PW" ] || { echo "$0: .fnos-passwords.env 缺 ${PW_VAR}" >&2; exit 1; }

ssh -o BatchMode=yes "$HOST" "echo '$PW' | sudo -S -p '' bash -c '$CMD'"
