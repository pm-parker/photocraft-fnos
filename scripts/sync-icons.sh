#!/usr/bin/env bash
# 从上游源码仓库抽取官方品牌图标到 fpk/（web release zip 里没有图标，需要源码仓库）。
#
#   scripts/sync-icons.sh [上游源码目录]
#
# 默认在 /tmp/photocraft 找已有 clone；没有则浅克隆 main 分支。
# 上游图标：assets/app-icon/photocraft.ico（16..256 九档 PNG）
#   docs: https://github.com/storytold/photocraft/tree/main/assets/app-icon
# 产出：fpk/ICON.PNG (64)、fpk/ICON_256.PNG (256)、fpk/app/ui/images/icon_{64,256}.png
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PKG="$ROOT/fpk"
SRC="${1:-/tmp/photocraft}"
REPO="storytold/photocraft"

if [ ! -f "$SRC/assets/app-icon/photocraft.ico" ]; then
  echo "[sync-icons] $SRC 没有上游源码，浅克隆…"
  rm -rf "$SRC"
  git clone --depth 1 "https://github.com/${REPO}.git" "$SRC"
fi

ICO="$SRC/assets/app-icon/photocraft.ico"
[ -f "$ICO" ] || { echo "sync-icons: $ICO 不存在（上游结构变了？）" >&2; exit 1; }

python3 - "$ICO" "$PKG" <<'PY'
import struct, sys, io
from PIL import Image
ico_path, pkg = sys.argv[1], sys.argv[2]
data = open(ico_path, "rb").read()
n = struct.unpack("<H", data[4:6])[0]
imgs = {}
for i in range(n):
    off = 6 + i * 16
    b = data[off:off + 16]
    w, h = b[0], b[1]
    size, offdata = struct.unpack("<II", data[off + 8:off + 16])
    w = w or 256; h = h or 256
    imgs[(w, h)] = (offdata, size)
def extract(size):
    so, sz = imgs[(size, size)]
    return Image.open(io.BytesIO(data[so:so + sz]))
for size, outs in [(64, ["ICON.PNG", "app/ui/images/icon_64.png"]),
                   (256, ["ICON_256.PNG", "app/ui/images/icon_256.png"])]:
    im = extract(size).convert("RGBA")
    assert im.size == (size, size), f"ico 内无 {size}x{size} 档：{sorted(imgs)}"
    for o in outs:
        im.save(f"{pkg}/{o}", optimize=True)
        print(f"[sync-icons] {o}: {im.size} {im.mode}")
PY
echo "[sync-icons] ok — 来自 $ICO"
