#!/usr/bin/env bash
# 一键门禁：语法 → SDK → 服务端回归 → Studio 壳回归。任何一步失败即停。
# 用法：scripts/check.sh          # 全套（约 10s）
#       scripts/check.sh --fast   # 只做语法 + SDK（编辑后、部署前的最小检查）
#
# 为什么有这个脚本：0.27.0 调试时两次把 studio.html 改出语法错误（ICONS 对象体错位、
# 孤儿碎片），本地没跑校验就部署，用户看到白屏/工具栏消失。大段编辑后必须过门禁再部署。
set -euo pipefail
cd "$(dirname "$0")/.."
APP=fpk-native/app
FAST=0; [ "${1:-}" = "--fast" ] && FAST=1
fail=0
step() { printf '%-44s' "$1"; }

# ---------- 1. Python 语法 ----------
for f in "$APP"/server.py "$APP"/engine.py "$APP"/studio.py "$APP"/ws.py; do
  step "py-compile $(basename "$f")"
  if python3 -m py_compile "$f" 2>/tmp/pc-check.err; then echo "ok"; else echo "FAIL"; cat /tmp/pc-check.err; fail=1; fi
done

# ---------- 2. 内嵌 JS 语法（studio.html / fnos-bridge.js / fnos-early.js / turbo-boot.js）----------
step "js-check studio.html (inline <script>)"
# 提取所有非 JSON、非 module 类型的 <script> 块逐块 node --check
if python3 - <<'PY' 2>/tmp/pc-check.err
import re,subprocess,sys,tempfile,os
html=open('fpk-native/app/studio.html',encoding='utf-8').read()
blocks=re.findall(r'<script(?P<attrs>[^>]*)>(?P<body>.*?)</script>',html,re.S)
bad=0
for attrs,body in blocks:
    if 'application/json' in attrs or not body.strip(): continue
    with tempfile.NamedTemporaryFile('w',suffix='.js',delete=False,encoding='utf-8') as t:
        t.write(body); p=t.name
    r=subprocess.run(['node','--check',p],capture_output=True,text=True)
    os.unlink(p)
    if r.returncode:
        bad+=1; print(r.stderr[:800],file=sys.stderr)
sys.exit(1 if bad else 0)
PY
then echo "ok"; else echo "FAIL"; cat /tmp/pc-check.err; fail=1; fi

for f in "$APP"/fnos-bridge.js "$APP"/fnos-early.js "$APP"/turbo-boot.js; do
  step "node --check $(basename "$f")"
  if node --check "$f" 2>/tmp/pc-check.err; then echo "ok"; else echo "FAIL"; cat /tmp/pc-check.err; fail=1; fi
done

# ---------- 3. SDK 完整性 ----------
step "fnos-sdk.js integrity"
if bash scripts/sync-fnos-sdk.sh --check >/dev/null 2>/tmp/pc-check.err; then echo "ok"; else echo "FAIL"; cat /tmp/pc-check.err; fail=1; fi

[ "$FAST" = 1 ] && { [ $fail = 0 ] && echo "✅ fast check 通过" || { echo "❌ fast check 失败"; exit 1; }; exit 0; }

# ---------- 4. 服务端回归（Unix socket，真 server.py）----------
step "test-server-local.sh"
if out=$(bash scripts/test-server-local.sh 2>&1); then echo "ok  ($(echo "$out" | grep -o '[0-9]*/[0-9]* passed'))"; else echo "FAIL"; echo "$out" | tail -20; fail=1; fi

# ---------- 5. Studio 壳回归（协议层，需外置引擎 + 夹具，只能在测试机跑）----------
# 引擎二进制不随包（0.30.1 起，见 build.sh 说明）；测试机上用 PC_ENGINE_CLI 指向引擎路径，
# 未设置或不可执行时跳过（SKIP 不是失败）。
PC_ENGINE="${PC_ENGINE_CLI:-}"
if [ -x "$PC_ENGINE" ] && [ -n "${PC_FIXTURE:-}" ]; then
  step "test-studio-local.py"
  if out=$(python3 scripts/test-studio-local.py "$PC_FIXTURE" 2>&1); then
    echo "ok"; else echo "FAIL"; echo "$out" | tail -20; fail=1; fi
else
  echo "test-studio-local.py                        SKIP（未设 PC_ENGINE_CLI 或 PC_FIXTURE；测试机上补跑）"
fi

echo
if [ $fail = 0 ]; then
  echo "✅ 本地门禁通过，可以 build + 部署"
  [ -x "$PC_ENGINE" ] || echo "   提醒：Studio 协议回归需在测试机补跑（PC_ENGINE_CLI=... scripts/test-studio-local.py）"
else echo "❌ 有门禁失败，禁止部署"; exit 1; fi
