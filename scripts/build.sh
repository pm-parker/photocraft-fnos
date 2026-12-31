#!/usr/bin/env bash
# PhotoCraft fnOS 一体化构建：下载上游 release 的 web 静态站 → 装入包目录 → fnpack 签名打包。
#
#   scripts/build.sh [--variant native|docker] [--nosign] [--tag v0.24.6] [--skip-download]
#
# --variant        native（默认，0.25.0+）：Python 原生进程 + 统一网关，包目录 fpk-native/
#                  docker（旧形态，0.24.x）：nginx:alpine 容器 + 独立端口，包目录 fpk/
# --tag            上游 GitHub release tag（默认取包 manifest 的 upstream_version，缺省回退到 version）
#                  包版本（manifest version）与上游版本解耦：仅改打包/图标时包版本递增而上游不变，
#                  manifest 用 upstream_version=x.y.z 记录对应的上游版本。
# --skip-download  复用已下载的静态站（本地调试；native/docker 共享同一份下载缓存）
# --nosign         不签名（本地调试包；应用中心安装时会提示确认缺少签名）
#
# 上游 release 资产：photocraft-web-<version>.zip，内含 photocraft-web-<version>/ 静态站
# （index.html + 分片 wasm + boot 模块）。public_url="./" 使其可挂任意路径前缀。
# 签名证书：fnpack cert import 过的开发者证书（~/.config/fnpack/certificates/）。
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DIST="$ROOT/dist"
CACHE="$ROOT/.cache/upstream-site"   # 静态站共享缓存，native/docker 复用同一次下载
CERT_DIR="${HOME}/.config/fnpack/certificates"
UPSTREAM_REPO="storytold/photocraft"

SIGN=1
SKIP_DOWNLOAD=0
TAG=""
VARIANT="native"
while [ $# -gt 0 ]; do
  case "$1" in
    --nosign) SIGN=0; shift ;;
    --skip-download) SKIP_DOWNLOAD=1; shift ;;
    --tag) TAG="$2"; shift 2 ;;
    --variant) VARIANT="$2"; shift 2 ;;
    *) echo "unknown arg: $1" >&2; exit 2 ;;
  esac
done

case "$VARIANT" in
  native) PKG="$ROOT/fpk-native"; WWW="$CACHE";  DOCKER_LAYOUT=0 ;;
  docker) PKG="$ROOT/fpk";        WWW="$PKG/app/docker/html"; DOCKER_LAYOUT=1 ;;
  *) echo "build.sh: --variant 只支持 native|docker" >&2; exit 2 ;;
esac

VERSION="$(sed -n 's/^version[[:space:]]*= *//p' "$PKG/manifest" | head -1)"
[ -n "$VERSION" ] || { echo "build.sh: $PKG/manifest 没有 version" >&2; exit 1; }
UPSTREAM_VERSION="$(sed -n 's/^upstream_version[[:space:]]*= *//p' "$PKG/manifest" | head -1)"
TAG="${TAG:-v${UPSTREAM_VERSION:-$VERSION}}"

# ---------- 1. 上游静态站（下载到共享缓存） ----------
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
  rm -rf "$CACHE" && mkdir -p "$CACHE"
  # zip 内有单层目录 photocraft-web-<version>/，取其内容；用 python zipfile（不一定有 unzip）
  python3 - "$ZIP" "$CACHE" <<'PY'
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
  echo "[download] ok: $(du -sh "$CACHE" | cut -f1) -> $CACHE"
fi
[ -f "$CACHE/index.html" ] || { echo "build.sh: $CACHE/index.html 不存在，先不加 --skip-download 运行" >&2; exit 1; }

# ---------- 1a. snippets 布局修复（native/docker 都需要） ----------
# 上游 zip 把 snippets/ 放在站点根，但 app/photocraft-web.js 以模块相对路径
# import './snippets/...'（相对自身 URL = /app/），必须让 /app/snippets/ 可达，
# 否则应用卡死在自带加载页（index/boot 正常、主模块 import 404 失败）。
# 注意不能用相对 symlink：容器挂载/chroot 场景 ../ 会逃出根；snippets 是百字节级碎片，直接复制。
if [ -d "$CACHE/snippets" ] && [ ! -e "$CACHE/app/snippets" ]; then
  cp -r "$CACHE/snippets" "$CACHE/app/snippets"
  echo "[fix] copied snippets -> app/snippets（上游 zip 布局与模块相对 import 矛盾）"
fi

# ---------- 1b. 把静态站装入包目录 + 极速加载优化 ----------
# 极速加载优化（native 主线）：把上游 33 MiB gzip 大分片转成 24 个 ~1.4 MiB 独立 gzip 小分片，
# 配合 fpk-native/app/turbo-boot.js 实现 6 路并发 + DecompressionStream 自解压 + IndexedDB 永久缓存 + 进度条。
# 不发 Content-Encoding（HTTP 局域网 Chrome 不宣告 br，强塞会 Failed to fetch；与上游 *.part-* 同一原理）。
# 文件名带 wasm 内容 hash，版本变更即换名，可 immutable 一年。
TURBO_CACHE="$ROOT/.cache/turbo"
# 路线 2（0.28.0+）：上游 wasm 源码重编译（trunk + patches/fnos-services.patch），换掉缓存站里的上游 wasm。
# patched wasm 相对路径引用 boot/snippets 与上游一致，直接覆盖 photocraft-web_bg.wasm 即可；
# 文件名 hash 由 optimize-site.mjs 按内容重算，分片/引导模块自动对齐。
PATCHED_WASM="$ROOT/.cache/fnos-wasm/photocraft-web_bg.wasm"
if [ -f "$PATCHED_WASM" ]; then
  echo "[fnos] using patched wasm ($(du -h "$PATCHED_WASM" | cut -f1))"
  cp "$PATCHED_WASM" "$CACHE/photocraft-web_bg.wasm"
  # wasm-bindgen 三件套必须同源：胶水 JS + snippets 随 wasm 一起换，否则运行时
  # "module is not instantiated"（import 签名不匹配）。glue 引用固定名
  # photocraft-web_bg.wasm，snippets 路径相对 app/ 目录。
  PATCHED_GLUE="$ROOT/.cache/fnos-wasm/photocraft-web.js"
  if [ -f "$PATCHED_GLUE" ]; then
    cp "$PATCHED_GLUE" "$CACHE/app/photocraft-web.js"
    rm -rf "$CACHE/app/snippets" && cp -r "$ROOT/.cache/fnos-wasm/snippets" "$CACHE/app/snippets"
    echo "[fnos] glue JS + snippets synced ($(find "$ROOT/.cache/fnos-wasm/snippets" -type f | wc -l) files)"
  else
    echo "[fnos] WARN: patched glue JS 缺失（先跑新版 build-fnos-wasm.sh）— 沿用上游胶水，wasm 接口若变会崩" >&2
  fi
else
  echo "[fnos] no patched wasm at .cache/fnos-wasm/ — using upstream stock wasm"
fi

# 按需字体（craft-fonts）：wasm 启动后拉 fonts/manifest.txt（404 也容忍，但打了就零 404）。
# .cache/pc-fonts/fonts/ 由 scripts/sync-craft-fonts.sh 生成（CJK+Latin 子集，~38MiB）。
if [ -d "$ROOT/.cache/pc-fonts/fonts" ]; then
  rm -rf "$CACHE/fonts" && cp -r "$ROOT/.cache/pc-fonts/fonts" "$CACHE/fonts"
  echo "[fnos] fonts synced ($(find "$CACHE/fonts" -type f | wc -l) files, $(du -sh "$CACHE/fonts" | cut -f1))"
fi
if [ "$VARIANT" = native ]; then
  rm -rf "$PKG/app/www" && mkdir -p "$PKG/app/www"
  cp -a "$CACHE/." "$PKG/app/www/"
  command -v node >/dev/null || { echo "build.sh: 极速加载优化需要 node（用于 Brotli 压缩分片）" >&2; exit 1; }
  node scripts/optimize-site.mjs "$CACHE" "$PKG/app/www" "$TURBO_CACHE"
elif [ "$DOCKER_LAYOUT" = 1 ]; then
  rm -rf "$WWW" && mkdir -p "$WWW"
  cp -a "$CACHE/." "$WWW/"
fi

# ---------- 1c. 图标校验 ----------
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

# ---------- 1d. native 专属校验 ----------
if [ "$VARIANT" = native ]; then
  [ -f "$PKG/app/server.py" ] || { echo "build.sh: fpk-native/app/server.py 缺失" >&2; exit 1; }
  # fnOS 深度集成层（0.26.0）：前端 SDK / 早期探针 / 桥 / 授权回调页
  for f in fnos-early.js fnos-bridge.js auth-callback.html; do
    [ -s "$PKG/app/$f" ] || { echo "build.sh: fpk-native/app/$f 缺失或为空" >&2; exit 1; }
  done
  # JS SDK 是单行压缩文件（wc -l = 0 属正常），必须校验内容而非存在性：0 字节时桥静默失效
  bash scripts/sync-fnos-sdk.sh --check
  # JS SDK 必须声明 micro_app=true，否则页面不按微应用环境加载，pickUserFile 不可用（docs: api/calling）
  grep -q '^micro_app=true' "$PKG/manifest" || {
    echo "build.sh: native manifest 缺 micro_app=true（JS SDK 前置）" >&2; exit 1; }
  # 后端 ACL 检查依赖 api-scope；缺声明会导致 trim.file.checkUserACL 被拒
  grep -q 'trim.file.userAcl' "$PKG/config/resource" || {
    echo "build.sh: config/resource 缺 trim.file.userAcl scope" >&2; exit 1; }
  # 文件入口必须声明 fileTypes，否则文件管理器右键不出现「打开方式」
  grep -q '"fileTypes"' "$PKG/app/ui/config" || {
    echo "build.sh: app/ui/config 缺 fileTypes 文件入口" >&2; exit 1; }
  # server.py 必须可执行、cmd 必须可执行（fnOS 以 root 执行 cmd/*）
  chmod +x "$PKG/app/server.py" "$PKG/cmd/"*
  grep -q '^install_dep_apps=python312' "$PKG/manifest" || {
    echo "build.sh: native manifest 缺 install_dep_apps=python312" >&2; exit 1; }
  # Studio 模式遗留层（engine.py / studio.py / ws.py / studio.html / engine-meta）。
  # 0.28.8 起 Studio 入口已下线（ui/config 无 photocraft.studio），这些文件随包保留以便复用，
  # 但**引擎二进制 bin/photocraft-cli 不再随包**：
  #   - 没有任何 UI 入口会启动引擎，装了也没人用；
  #   - 它是 musl 静态 ELF，只能绑一种 CPU 架构；而 manifest 是 platform=all，
  #     带 x86-64 二进制提交会被应用市场拒审（ARM 设备 Exec format error，0.30.0 审核反馈）。
  # 包内不含任何架构相关二进制 → 纯 Python + wasm，天然全架构可用。
  # 如需在测试机跑 Studio 协议回归，用 PC_ENGINE_CLI 指向本机引擎（engine.py 读取该变量）。
  for f in engine.py studio.py ws.py studio.html engine-meta/commands.json; do
    [ -f "$PKG/app/$f" ] || { echo "build.sh: fpk-native/app/$f 缺失（引擎适配层 / 浏览器壳）" >&2; exit 1; }
  done
  # 守门：bin/ 若残留（旧构建产物 / 手工拷入的引擎），包会重新带上单架构 ELF → 拒审。必须清掉。
  if [ -e "$PKG/app/bin" ]; then
    echo "[fnos] removing stray $PKG/app/bin（引擎二进制不随包，见上方说明）"
    rm -rf "$PKG/app/bin"
  fi
  # 运行时副产物（本地门禁/调试会生成），不该进包
  rm -rf "$PKG/app/__pycache__" "$PKG/app/debug.log" "$PKG/app/debug.log.1"
fi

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
OUT="$DIST/photocraft-${VERSION}-${VARIANT}${SUFFIX}.fpk"
# 归档内 uid 规范化：fnOS 以 root 执行 cmd/*，非 0 uid 的文件会被剥掉执行位。
# Linux 上 unshare -r 已在 fnpack 层解决；macOS 无 unshare，对 --nosign 包做后处理
#（签名包不能改归档，签名后请用 appcenter-cli 装机验证 cmd/main 可执行）。
if [ "$SIGN" = 0 ] && ! unshare -r --map-root-user true 2>/dev/null; then
  python3 scripts/fix-fpk-uid.py "$FPK" "$OUT"
else
  mv -f "$FPK" "$OUT"
fi
echo "[build] ok: $OUT ($(du -h "$OUT" | cut -f1), variant=$VARIANT, signed=$SIGN)"
