#!/usr/bin/env bash
# 构建并部署到测试机（192.168.11.127）一条命令。
# 用法：scripts/deploy-test.sh [version-r]
#   默认部署 native 变体；可选参数为版本 -r 后缀（必须纯数字，fnpack 要求 x.y.z-r，如 1 → 0.27.0-1）
#
# 流程：本地门禁（--fast）→ build → scp 到测试机 → uninstall+install（install-fpk 不升级）
# 密码经 scripts/fnos-sudo.sh 的 stdin 通道，不落盘不进日志。
set -euo pipefail
cd "$(dirname "$0")/.."
HOST=h523034406@192.168.11.127
SUFFIX="${1:-}"

echo "=== 1/4 本地门禁 ==="
bash scripts/check.sh --fast

echo "=== 2/4 构建 ==="
if [ -n "$SUFFIX" ]; then
  # 临时改版本号，构建完还原
  cp fpk-native/manifest /tmp/manifest.bak
  trap 'cp /tmp/manifest.bak fpk-native/manifest' EXIT
  CUR=$(grep -oiP '^[[:space:]]*version[[:space:]]*=[[:space:]]*[\d.]+[[:space:]]*$' fpk-native/manifest | head -1 | grep -oP '[\d.]+' | head -1)
  [ -n "$CUR" ] || { echo "manifest 里没有 version=" >&2; exit 1; }
  sed -i -E "s/^[[:space:]]*version[[:space:]]*=.*$/version=${CUR}-${SUFFIX}/" fpk-native/manifest
fi
bash scripts/build.sh --variant native --skip-download
FPK=$(ls -t dist/photocraft-*-signed.fpk | head -1)
echo "产物：$FPK ($(du -h "$FPK" | cut -f1))"
[ -n "$SUFFIX" ] && sed -i -E "s/^[[:space:]]*version[[:space:]]*=.*$/version=${CUR}/" fpk-native/manifest
trap - EXIT

echo "=== 3/4 传输 ==="
MD5L=$(md5sum "$FPK" | cut -d' ' -f1)
scp -q -o BatchMode=yes "$FPK" "$HOST:/tmp/deploy.fpk"
MD5R=$(ssh -o BatchMode=yes "$HOST" "md5sum /tmp/deploy.fpk | cut -d' ' -f1")
[ "$MD5L" = "$MD5R" ] || { echo "md5 不一致：$MD5L / $MD5R" >&2; exit 1; }
echo "md5 一致：$MD5L"

echo "=== 4/4 安装（uninstall + install，CLI 不支持升级）==="
# 注意：整条命令必须包进 bash -c（sudo -S 只把首参当命令）；且不能用 stdin 喂脚本（sudo 会吃掉它）
bash scripts/fnos-sudo.sh test \
  "appcenter-cli uninstall photocraft >/dev/null 2>&1; appcenter-cli install-fpk /tmp/deploy.fpk 2>&1 | tail -2; echo '--- status ---'; appcenter-cli status photocraft"
echo "✅ 部署完成。打开 http://192.168.11.127:5666/app/photocraft/ 验证（Studio 路径加 /studio/）"
