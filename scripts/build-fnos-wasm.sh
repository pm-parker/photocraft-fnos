#!/usr/bin/env bash
# 重编译上游 photocraft-web wasm（路线 2：原版 UI + fnOS Services 注入）。
#
#   scripts/build-fnos-wasm.sh [--src /tmp/pc-src] [--out .cache/fnos-wasm]
#
# 前置（一次性）：
#   rustup target add wasm32-unknown-unknown
#   cargo install --locked trunk            # v0.22.x
#   git clone --depth 1 -b v<上游版本> https://github.com/storytold/photocraft <src>
#
# 做什么：
#   1. 对 <src> 应用 patches/ 下的 .patch（git apply --check 先验证，已应用则跳过）
#   2. 拷贝 patches/fnos.rs.new → apps/photocraft-web/src/fnos.rs（新文件，无 patch 形式）
#   3. trunk build（释放版，wasm32-unknown-unknown）
#   4. 产出 photocraft-web_bg.wasm 到 --out（build.sh 检测到它就替换缓存站里的上游 wasm）
#
# wasm 名字固定为 photocraft-web_bg.wasm（上游 trunk 产物同名），保证 index.html/boot 模块零改动。
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SRC="${SRC:-/tmp/pc-src}"
OUT="${OUT:-$ROOT/.cache/fnos-wasm}"
while [ $# -gt 0 ]; do
  case "$1" in
    --src) SRC="$2"; shift 2 ;;
    --out) OUT="$2"; shift 2 ;;
    *) echo "unknown arg: $1" >&2; exit 2 ;;
  esac
done

[ -d "$SRC/.git" ] || { echo "build-fnos-wasm: $SRC 不是 git 仓库（先 clone 上游源码）" >&2; exit 1; }
command -v trunk >/dev/null || { echo "build-fnos-wasm: trunk 不在 PATH（cargo install --locked trunk）" >&2; exit 1; }
rustup target list --installed | grep -q wasm32-unknown-unknown || {
  echo "build-fnos-wasm: 缺 wasm32-unknown-unknown（rustup target add wasm32-unknown-unknown）" >&2; exit 1; }

cd "$SRC"

# 0. craft-i18n：嵌入翻译目录（缺失时界面强制英文）。锁上游 flatpak 固定的 commit e56d26244。
I18N_DIR="${CRAFT_I18N_DIR:-$ROOT/.cache/craft-i18n}"
I18N_REV="e56d26244bbac099bfd42e23fb12f78a4be418a7"
if [ ! -d "$I18N_DIR/.git" ]; then
  echo "[i18n] shallow clone craft-i18n @ $I18N_REV → $I18N_DIR"
  rm -rf "$I18N_DIR"; mkdir -p "$(dirname "$I18N_DIR")"
  git clone --depth 1 https://github.com/storytold/craft-i18n "$I18N_DIR"
  ( cd "$I18N_DIR" && git fetch --depth 1 origin "$I18N_REV" && git checkout --detach FETCH_HEAD ) \
    || { echo "build-fnos-wasm: 无法检出 craft-i18n $I18N_REV（网络断时用已有 $I18N_DIR 缓存重试）" >&2; }
fi
export CRAFT_I18N_DIR="$I18N_DIR"
export CRAFT_I18N_REQUIRED=1

echo "[i18n] CRAFT_I18N_DIR=$CRAFT_I18N_DIR"

# 1. 应用 patches（幂等：已应用则跳过）
for p in "$ROOT"/patches/apps/photocraft-web/*.patch "$ROOT"/patches/apps/photocraft-web/src/*.patch \
         "$ROOT"/patches/crates/ui-egui/src/*.patch "$ROOT"/patches/crates/ui-egui/src/app/*.patch \
         "$ROOT"/patches/crates/ui-egui/src/canvas/*.patch; do
  [ -f "$p" ] || continue
  rel="${p#$ROOT/patches/}"; rel="${rel%.patch}"
  if git apply --check "$ROOT/patches/$rel.patch" 2>/dev/null; then
    git apply "$ROOT/patches/$rel.patch" && echo "[patch] applied $rel"
  else
    if git apply --reverse --check "$ROOT/patches/$rel.patch" 2>/dev/null; then
      echo "[patch] already applied: $rel"
    else
      echo "[patch] CANNOT apply (dirty tree?): $rel" >&2; exit 1
    fi
  fi
done

# 2. fnos.rs（新增文件，不进 patches 以免与 git apply 冲突）
cp "$ROOT/patches/fnos.rs.new" apps/photocraft-web/src/fnos.rs
echo "[patch] fnos.rs synced"

# 3. trunk build
#    注意：最终产物是 dist/web/photocraft-web-<hash>_bg.wasm（trunk 管线做完 wasm-bindgen
#    + wasm-opt：imports 已从 __wbindgen_placeholder__ 重写为胶水模块名，体积优化 3x）。
#    target/.../release/photocraft-web.wasm 是 bindgen 前的中间产物，直接用会炸
#    "Import #0 __wbindgen_placeholder__: module is not instantiated"。
echo "[trunk] building release wasm…"
(cd apps/photocraft-web && trunk build --release)
DIST="$SRC/dist/web"
WASM=$(ls "$DIST"/photocraft-web-*_bg.wasm 2>/dev/null | head -1)
[ -n "$WASM" ] || { echo "build-fnos-wasm: trunk 最终产物缺失（$DIST/photocraft-web-*_bg.wasm）" >&2; exit 1; }
# 4. 产出（wasm + 配套胶水 JS/snippets + index.html，wasm-bindgen 三件套必须同源编译）
#    胶水 JS 里 import 的 snippets 路径与 wasm 文件名都来自本次编译，缺一个运行时就炸 —— 版本漂移坑。
mkdir -p "$OUT"
cp "$WASM" "$OUT/photocraft-web_bg.wasm"
GLUE=$(ls "$DIST"/photocraft-web-*.js 2>/dev/null | head -1)
[ -n "$GLUE" ] || { echo "build-fnos-wasm: 胶水 JS 缺失（trunk dist=$DIST）" >&2; exit 1; }
cp "$GLUE" "$OUT/photocraft-web.js"
rm -rf "$OUT/snippets"; cp -r "$DIST/snippets" "$OUT/snippets"
[ -f "$DIST/index.html" ] && cp "$DIST/index.html" "$OUT/index.html"
echo "[done] $OUT: wasm $(du -h "$OUT/photocraft-web_bg.wasm" | cut -f1) + glue $(basename "$GLUE") + snippets $(find "$OUT/snippets" -type f | wc -l) files"
