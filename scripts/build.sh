#!/usr/bin/env bash
# PhotoCraft fnOS 一体化构建：下载上游 release 的 web 静态站 → 装入 fpk/app/docker/html → fnpack 签名打包。
#
#   scripts/build.sh [--nosign] [--tag v0.24.6] [--skip-download]
#
# --tag            上游 GitHub release tag（默认取 fpk/manifest 的 upstream_version，缺省回退到 version）
#                  包版本（manifest version）与上游版本解耦：仅改打包/图标时包版本递增而上游不变，
#                  manifest 用 upstream_version=x.y.z 记录对应的上游版本。
# --skip-download  复用已下载的 fpk/app/docker/html（本地调试）
# --nosign         不签名（本地调试包；应用中心安装时会提示确认缺少签名）
#
# 上游 release 资产：photocraft-web-<version>.zip，内含 photocraft-web-<version>/ 静态站
# （index.html + 分片 wasm + .gz 预压缩 + boot 模块）。public_url="./" 使其可挂任意路径前缀。
# 签名证书：fnpack cert import 过的开发者证书（~/.config/fnpack/certificates/）。
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PKG="$ROOT/fpk"
DIST="$ROOT/dist"
HTML="$PKG/app/docker/html"
CERT_DIR="${HOME}/.config/fnpack/certificates"
UPSTREAM_REPO="storytold/photocraft"

SIGN=1
SKIP_DOWNLOAD=0
TAG=""
while [ $# -gt 0 ]; do
  case "$1" in
    --nosign) SIGN=0; shift ;;
    --skip-download) SKIP_DOWNLOAD=1; shift ;;
    --tag) TAG="$2"; shift 2 ;;
    *) echo "unknown arg: $1" >&2; exit 2 ;;
  esac
done

VERSION="$(sed -n 's/^version[[:space:]]*= *//p' "$PKG/manifest" | head -1)"
[ -n "$VERSION" ] || { echo "build.sh: fpk/manifest 没有 version" >&2; exit 1; }
UPSTREAM_VERSION="$(sed -n 's/^upstream_version[[:space:]]*= *//p' "$PKG/manifest" | head -1)"
TAG="${TAG:-v${UPSTREAM_VERSION:-$VERSION}}"

# ---------- 1. 上游静态站 ----------
# 下载顺序：GitHub 直连 → 加速镜像（部分网络环境直连 release 不通，git 协议却正常）。
ASSET="photocraft-web-${TAG#v}.zip"
URL="https://github.com/${UPSTREAM_REPO}/releases/download/${TAG}/${ASSET}"
if [ "$SKIP_DOWNLOAD" = 0 ]; then
  TMP="$(mktemp -d)"
  trap 'rm -rf "$TMP"' EXIT
  ZIP="$TMP/$ASSET"
  downloaded=0
  for candidate in "$URL" "https://gh-proxy.com/$URL" "https://ghfast.top/$URL"; do
    echo "[download] trying $candidate"
    if curl --proto '=https' -fSL --retry 2 --max-time 300 -A photocraft-fnos -o "$ZIP" "$candidate" \
       && [ "$(head -c 2 "$ZIP" 2>/dev/null)" = "PK" ]; then
      downloaded=1; break
    fi
    rm -f "$ZIP"
  done
  [ "$downloaded" = 1 ] || { echo "build.sh: 上游 $ASSET 下载失败（直连与镜像均不通）" >&2; exit 1; }
  rm -rf "$HTML" && mkdir -p "$HTML"
  # zip 内有单层目录 photocraft-web-<version>/，取其内容；用 python zipfile（运行 fnpack 的机器必有 python，不一定有 unzip）
  python3 - "$ZIP" "$HTML" <<'PY'
import os, sys, zipfile
zip_path, html = sys.argv[1], sys.argv[2]
with zipfile.ZipFile(zip_path) as z:
    names = z.namelist()
    tops = sorted({n.split('/')[0] for n in names})
    if len(tops) != 1:
        sys.exit(f"build.sh: zip 顶层目录不唯一: {tops}")
    top = tops[0]
    for info in z.infolist():
        if info.is_dir():
            continue
        rel = info.filename[len(top) + 1:]
        if not rel or rel.startswith('/') or '..' in rel.split('/'):
            sys.exit(f"build.sh: zip 内非法路径: {info.filename}")
        dest = os.path.join(html, rel)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with z.open(info) as src, open(dest, 'wb') as out:
            while chunk := src.read(1 << 20):
                out.write(chunk)
PY
  [ -f "$HTML/index.html" ] || { echo "build.sh: zip 结构异常，html/index.html 缺失" >&2; exit 1; }
  # 上游 zip 把 snippets/ 放在站点根，但 app/photocraft-web.js 以模块相对路径
  # import './snippets/...'（相对自身 URL = /app/），必须让 /app/snippets/ 可达，
  # 否则应用卡死在自带加载页（index/boot 正常、主模块 import 404 失败）。
  # 注意不能用相对 symlink：容器内 html 挂在 /usr/share/nginx/html，../ 会逃出挂载点；
  # snippets 是生成代码碎片（百字节级），直接复制。
  if [ -d "$HTML/snippets" ] && [ ! -e "$HTML/app/snippets" ]; then
    cp -r "$HTML/snippets" "$HTML/app/snippets"
    echo "[fix] copied html/snippets -> html/app/snippets（上游 zip 布局与模块相对 import 矛盾）"
  fi
  echo "[download] ok: $(du -sh "$HTML" | cut -f1) -> $HTML"
fi
[ -f "$HTML/index.html" ] || { echo "build.sh: $HTML/index.html 不存在，先不加 --skip-download 运行" >&2; exit 1; }

# ---------- 1b. 图标校验 ----------
# 桌面图标读的是包根 ICON.PNG / ICON_256.PNG（见 docs/fnos-app-spec.md）；近乎全透明的图标会让桌面 fallback 到 fnOS 默认图。
python3 - "$PKG" <<'PY'
import sys, os
from PIL import Image
pkg = sys.argv[1]
for name, size in (("ICON.PNG", 64), ("ICON_256.PNG", 256)):
    p = os.path.join(pkg, name)
    im = Image.open(p).convert("RGBA")
    assert im.size == (size, size), f"{name} 尺寸 {im.size} 应为 {(size, size)}"
    a = im.getchannel("A")
    bbox = a.getbbox()
    assert bbox == (0, 0, size, size), f"{name} 未覆盖整幅（alpha bbox={bbox}），主体可能落在图外"
    opaque = sum(1 for v in a.getdata() if v >= 250) / (size * size)
    # 门槛只防“几乎全透明”的废图（那种约 0.02）；圆角方块设计四角透明，正常品牌图约 0.9+
    assert opaque >= 0.85, f"{name} 不透明像素比 {opaque:.2f} < 0.85，疑似空白/透明图，桌面会显示默认图标"
    print(f"[icon] {name}: {size}x{size} opaque={opaque:.3f} ok")
PY

# ---------- 2. fnpack ----------
command -v fnpack >/dev/null || {
  echo "fnpack 不在 PATH：从 https://developer.fnnas.com/docs/cli/fnpack 下载后放入 PATH，并 fnpack cert import 开发者证书" >&2
  exit 1
}
mkdir -p "$DIST"
rm -f "$PKG"/*.fpk
cd "$PKG"
if [ "$SIGN" = 1 ]; then
  [ -f "$CERT_DIR/developer.key" ] && [ -f "$CERT_DIR/developer.crt" ] || {
    echo "build.sh: 签名证书缺失 $CERT_DIR/developer.{key,crt}，或用 --nosign" >&2; exit 1; }
  # unshare -r 让 tar 内 uid 为 0：fnOS 解包后以 root 执行 cmd/*，非零 uid 的文件会被剥掉执行位（10238）
  if unshare -r --map-root-user true 2>/dev/null; then
    unshare -r --map-root-user fnpack build --directory "$PKG" --key "$CERT_DIR/developer.key" --cert "$CERT_DIR/developer.crt"
  else
    echo "unshare -r 不可用：退化为不签名构建" >&2; SIGN=0
  fi
fi
[ "$SIGN" = 1 ] || fnpack build --directory "$PKG" --nosign

# ---------- 3. 产出 ----------
FPK="$(ls -t "$PKG"/*.fpk 2>/dev/null | head -1)"
[ -n "$FPK" ] || { echo "build.sh: fnpack 没有产出 .fpk" >&2; exit 1; }
SUFFIX=""; [ "$SIGN" = 1 ] && SUFFIX="-signed"
OUT="$DIST/photocraft-${VERSION}${SUFFIX}.fpk"
mv -f "$FPK" "$OUT"
echo "[build] ok: $OUT ($(du -h "$OUT" | cut -f1), signed=$SIGN)"
