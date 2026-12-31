#!/usr/bin/env bash
# 从上游 craft-fonts 仓库生成本地字体子集（.cache/pc-fonts/fonts/）。
# 全量 99MiB 太大；fnOS 用户主场景保留 CJK（简中/日文）+ 各字体声明的 Latn。
# 用法：scripts/sync-craft-fonts.sh [--all]   (--all = 全量拷贝)
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SRC="${CRAFT_FONTS_DIR:-/tmp/craft-fonts}"
OUT="$ROOT/.cache/pc-fonts/fonts"
ALL=0
[ "${1:-}" = "--all" ] && ALL=1

[ -f "$SRC/fonts/manifest.txt" ] || {
  echo "sync-craft-fonts: $SRC/fonts/manifest.txt 不存在（先 git clone https://github.com/storytold/craft-fonts $SRC）" >&2
  exit 1
}

mkdir -p "$OUT"
KEEP_PREFIXES="noto-sans-cjk-sc lxgw-wenkai-lite biz-ud-pgothic shippori-mincho biz-ud-mincho"

count=0
bytes=0
while IFS= read -r ln; do
  case "$ln" in
    '#'*) printf '%s\n' "$ln" >> "$OUT/manifest.txt" ; continue ;;
    "") printf '%s\n' "$ln" >> "$OUT/manifest.txt" ; continue ;;
  esac
  rel="$(echo "$ln" | awk -F' \\| ' '{print $3}')"
  [ -n "$rel" ] || continue
  dir="$(echo "$rel" | cut -d/ -f2)"
  if [ "$ALL" = 1 ] || echo "$KEEP_PREFIXES" | grep -qw "$dir"; then
    printf '%s\n' "$ln" >> "$OUT/manifest.txt"
    mkdir -p "$ROOT/.cache/pc-fonts/$(dirname "$rel")"
    cp "$SRC/$rel" "$ROOT/.cache/pc-fonts/$rel"
    count=$((count+1))
    # 文件大小：Linux stat -c %s / macOS stat -f %z（fnOS 与 macOS 开发机都能跑）
    bytes=$((bytes+$(stat -c %s "$SRC/$rel" 2>/dev/null || stat -f %z "$SRC/$rel")))
  fi
done < "$SRC/fonts/manifest.txt"

echo "[fonts] kept $count files, $((bytes/1048576))MiB -> $OUT"
