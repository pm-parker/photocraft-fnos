#!/usr/bin/env bash
# 校验 fnOS 官方 JS SDK（fpk-native/app/fnos-sdk.js）的完整性。
#
# 来源：飞牛开发者文档 developer.fnnas.com 的 JS SDK 下载（webpack UMD 压缩产物，~52KB 单行）。
#      该文件不在 fnOS 系统目录里（测试机 192.168.11.127 全盘 find 无命中），只能从文档站获取。
#      它是有价值的入库资产（入 git，不 ignore），每台 fnOS 版本对应一份；换版本时从文档站重新下载覆盖。
#
# 为什么需要校验：SDK 是单行压缩文件，`wc -l` 输出 0 很容易被误判为空文件；
# 而 0 字节/截断的 SDK 会让 fnos-bridge.js 的 `import { TrimApp }` 整体失败，
# 原版模式的 NAS 文件桥静默失效（无报错，只是按钮不工作）。build.sh 调用本脚本 --check 把关。
#
# 用法：scripts/sync-fnos-sdk.sh [--check]
#   --check  校验非空 + 含 TrimApp 导出；失败 exit 1（供 build.sh 调用）
#   无参数   同 --check，并打印来源说明
set -euo pipefail
cd "$(dirname "$0")/.."
DEST=fpk-native/app/fnos-sdk.js

fail() { echo "sdk: $*" >&2; exit 1; }

[ -f "$DEST" ] || fail "本地 $DEST 缺失。请从 developer.fnnas.com 的 JS SDK 下载并放到该路径"
[ -s "$DEST" ] || fail "$DEST 为 0 字节（截断）。请重新从文档站下载"
grep -q 'TrimApp' "$DEST" || fail "$DEST 不含 TrimApp 导出，疑似损坏。请重新从文档站下载"

SIZE=$(wc -c <"$DEST")
LINES=$(wc -l <"$DEST")
echo "sdk: $DEST 有效（${SIZE} 字节，${LINES} 行——单行压缩文件行数为 0 属正常）"
echo "sdk: 来源 developer.fnnas.com JS SDK；对应 fnOS 1.2.x。换 fnOS 大版本时重新下载覆盖。"
