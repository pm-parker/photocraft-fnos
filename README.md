# PhotoCraft for fnOS

[PhotoCraft](https://github.com/storytold/photocraft) 的飞牛 fnOS 专版——把这款专业级网页图像编辑器打包成 fnOS 原生应用，可安装到飞牛 NAS 并发布到飞牛应用市场。

PhotoCraft 本身是 Rust/WebAssembly 应用，全部编辑在浏览器本地完成，照片不上传、不出内网。本仓库只做 fnOS 适配，不改上游代码。**面向用户的功能介绍见 [docs/intro.md](docs/intro.md)**，本文面向开发与维护者。

## 界面预览

| | |
| --- | --- |
| ![启动页·加载中](screenshots/01-splash-77pct.png) |
| 启动页：神奈川冲浪里 + 分片传输进度（zstd 分片 + 本地缓存，二次打开秒进） |
| ![编辑场景](screenshots/02-edit-psd.png) |
| 93MB 载具 mockup PSD 直接打开：完整图层/混合模式/属性面板，NAS 原文件直读 |
| ![打开文件加载弹窗](screenshots/04-open-overlay.png) |
| 打开大文件：Photoshop 启动画面式加载弹窗，真实传输进度与速率 |
| ![NAS 文件对话框](screenshots/03-file-dialog-home.png) |
| File›Open 对接 NAS 目录树：应用内浏览 NAS 目录（中文界面） |
| ![系统授权引导页](screenshots/05-auth-page.png) |
| 飞牛用户授权模型：未授权目录一键弹出系统授权页，允许后自动重列 |


## 专版能力总览（相对上游官网版的增量）

### NAS 文件链路（核心价值）

| 能力 | 实现要点 | 版本 |
| --- | --- | --- |
| 文件管理器右键「用 PhotoCraft 编辑」 | `ui/config` 的 `photocraft.editor` 条目 + 20 种 `fileTypes` 关联，`?path=` 参数直达原版 UI | 0.26.0+ |
| File›Open / Save 对接 NAS | wasm 侧 `fnos.rs` 拦截原版文件对话框，自研 `nas/pick` 对话框（目录树浏览 / 手输名 / 覆盖二次确认 / Esc 取消 / postMessage 同源校验） | 0.28.0+ / 0.29.5 |
| Ctrl+S 写回原路径 | `nas/write` 原子写 + 409 同名自动改名（name-1.ext），失败回退浏览器下载 | 0.26.0+ |
| 保存冲突保护 | 目标已存在先提示「覆盖」再二次点击（防误覆盖），服务端永不静默覆盖 | 0.29.5 |
| 未授权目录授权闭环 | 403 needAuth → `authorizeUserFile`（宿主内系统弹窗 / 独立浏览器 openAppAuth 路由授权页）→ 成功自动重试；失败透出具体原因 | 0.29.2 / 0.29.6 / 0.29.7 |

### 加载与性能

| 能力 | 实现要点 | 版本 |
| --- | --- | --- |
| 极速加载器 turbo-boot | zstd 分片（37MB→18MB）+ IndexedDB 本地缓存 + gzip 老包兼容 + 魔数校验 | 0.25.x→v3 |
| PS 式启动页 | 神奈川冲浪里背景 + 品牌区 + 金色进度条，250ms 内出首帧，520ms 淡出转场 | 0.29.0 |
| 打开文件加载弹窗 | 16:9 卡片复用启动页视觉，传输真实百分比+速率，解析阶段 indeterminate 扫动 | 0.29.3 |
| 大文件分片并发 | 8MiB 分片 × 6 路并发 + 重试，绕开网关单流瓶颈（实测 20MB 38s→3s） | 0.28.8 |
| 中文界面 | craft-i18n 内嵌翻译目录（锁上游 flatpak commit），跟随浏览器语言 | 0.29.4 |
| 启动页纯净 | Home 只显示菜单栏（悬浮工具选项栏不再残留） | 0.29.4 |
| start screen 去外链 | Learn/Website/Discord/GitHub 仅 Home 展示 | 0.28.9 |
| CJK 字体子集 | craft-fonts 中文子集，避免全量字体下载 | 0.28.x |

### 架构与适用范围

- **包内不含任何 CPU 架构相关二进制**：服务端是纯 Python（stdlib），编辑器是 wasm，在浏览器里跑。
- manifest `platform=all` 名副其实，x86_64 与 ARM 设备均可安装使用。
- 旧版 Studio 模式的 NAS 引擎 `photocraft-cli`（x86-64 musl ELF）自 **0.30.1 起不再随包**——该模式 0.28.8 已下线，没有入口会用到它；带着它提交曾导致应用市场拒审（ARM 设备 Exec format error）。
- `build.sh` 会主动清理 `app/bin/`，避免旧构建产物把单架构 ELF 带回包里。

### 安全与权限

- **统一网关接入**：无独立端口，复用 NAS 域名与登录态；未登录请求到不了应用
- **会话鉴权**：所有 NAS 文件请求带 fnOS 会话 token，服务端校验
- **三层 ACL**：`grant_roots`（`trim.file.listVolumeRoots` 用户可见根）→ browse 边界判定（`/vol1` 边界目录本身不可读但子路径可放行，实测结论）→ OS 权限探针裁决（fnOS `checkUserACL` 对授权空间外不可靠，以 OS 实际探针为准，fail-closed）
- **消息同源校验**：pick 对话框 postMessage 收紧 `location.origin`；授权接力只接受顶层自身与本应用同源 iframe

### 历史形态（已下线）

- **Studio 模式**（0.27.0–0.28.7）：NAS 引擎进程 + 浏览器壳，大 PSD 零上传秒开。0.28.8 起下线——原版 UI 直读 NAS 已覆盖全部能力，右键唯一入口指向原版 UI（`engine.py`/`ws.py`/`studio.py` 与 `engine-meta/commands.json` 保留在仓库，可随时复用）
- **Docker 版**（0.24.x）：nginx:alpine 容器形态，`--variant docker` 可复打

## 两种打包形态

| | Native（主线，v0.25+） | Docker（归档，v0.24.x） |
| --- | --- | --- |
| 服务进程 | python3 静态服务器（fnOS 托管 PID） | nginx:alpine 容器 |
| 运行时依赖 | `python312`（fnOS 应用中心自动安装） | Docker 服务 |
| 访问入口 | 统一网关 `/app/photocraft`（同域名 https、NAS 登录态保护） | 独立端口 `http://NAS:端口` |
| 安装向导 | 无需选端口 | 自定义端口 |
| 适用 | fnOS 1.1.3100+ | 需要 Docker 的环境 |

## 版本线速览

- **0.30.1** 应用市场审核修复：移除随包的 x86-64 引擎二进制，包内无架构相关文件
- **0.30.0** 用户授权目录持久化为动态 grant roots（修复新装机右键打开仍提示未授权）
- **0.29.7** 授权失败原因透出（toast + console 现场）
- **0.29.6** 修复独立浏览器里「授权此目录」无反应（iframe 消息来源白名单 + openAppAuth 路由授权兜底）
- **0.29.5** 对话框加固：取消/Esc 关闭修复（postMessage 空串协议）、手输名确认、覆盖二次确认、targetOrigin 收紧
- **0.29.4** Home 隐藏悬浮选项栏 + 内置中文翻译
- **0.29.3** 打开文件 PS 启动画面式加载弹窗
- **0.29.2** 目录授权接线（502→403 needAuth→授权 UI→自动重试）
- **0.29.1/0.29.0** 启动页排版修复 / PS 式启动页 + zstd 分片管线
- **0.28.8/0.28.9** 分片并发化（38s→3s）/ 下线 Studio 入口、去外链、移除悬浮 NAS 按钮
- **0.28.5–0.28.7** pick 页三修 / save 权限 OS 探针裁决 / engine-ready 标志
- **0.28.0** 原版界面直读直写 NAS（右键/Ctrl+S/File 对话框/冲突检测）
- **0.27.0** Studio 模式（已下线，见上）
- **0.26.x** NAS 文件链 v1 + 路径语义化 + 中文路径 400 修复
- **0.25.x** 去 Docker 化 → fnOS 原生应用 + turbo-boot 极速加载器
- **0.24.x** Docker 版（归档）

## 仓库结构

```text
photocraft-fnos/
├── fpk-native/                 # Native 版包源码（主线）
│   ├── manifest                # version=包版本 / upstream_version=上游版本，独立递增
│   ├── ICON.PNG / ICON_256.PNG # 官方品牌图标（scripts/sync-icons.sh 从上游抽取）
│   ├── app/
│   │   ├── server.py           # 静态服务器 + NAS 文件代理（stat/read/list/write/pick）+ 三层 ACL（纯 stdlib，Unix socket）
│   │   ├── nas_pick.py         # 自研文件对话框页（open/save 双模式、授权 UI、覆盖确认）
│   │   ├── fnos-sdk.js         # 飞牛官方 JS SDK（developer.fnnas.com 下载；单行压缩 wc -l=0 属正常）
│   │   ├── fnos-early.js       # 尽早注入的桥（启动页/缓存前置）
│   │   ├── fnos-bridge.js      # NAS 桥：openNasPath/saveNasPath/pick/授权接力/toast/路由授权
│   │   ├── turbo-boot.js       # 极速加载器 v3（zstd 分片 + IndexedDB 缓存 + PS 启动页）
│   │   ├── auth-callback.html  # openAppAuth 路由授权回调页
│   │   ├── engine.py / ws.py / studio.py  # Studio 模式遗留（0.28.8 起下线，保留可复用；引擎二进制不随包，见下）
│   │   ├── engine-meta/commands.json  # 引擎全量命令 schema（1040 条）
│   │   ├── www/                # 上游静态站（build.sh 装入，不入 Git）
│   │   └── ui/                 # 桌面入口 config（main/editor 两入口 + fileTypes 右键关联）
│   ├── cmd/                    # 生命周期脚本（main 以 PID 托管 server.py，透传 PC_GRANT_ROOTS 等）
│   └── config/
├── fpk/                        # Docker 版包源码（归档，--variant docker 可复打）
├── patches/                    # 上游补丁（fnos.rs 文件对话框拦截、start screen 改造、frame.rs 启动页纯净、i18n 接线等）
├── scripts/
│   ├── check.sh                # 本地门禁：语法+SDK 完整性+服务端回归（部署前必绿）
│   ├── build.sh                # --variant native|docker，下载上游 → fnpack 签名打包
│   ├── build-fnos-wasm.sh      # 重编 wasm（craft-i18n 内嵌 / patches 应用 / canvas 子目录 glob）
│   ├── deploy-test.sh          # 门禁→构建→传输→装测试机一条龙
│   ├── e2e-fnos.py / e2e-prod.py / e2e-click.py / e2e-splash.py  # Playwright 真机回归（测试机 127 / 生产机 147）
│   ├── sync-fnos-sdk.sh        # fnos-sdk.js 完整性校验（防 0 字节/截断，build.sh 已接入）
│   ├── sync-icons.sh           # 上游图标更新时重新抽取
│   ├── fnos-sudo.sh            # 测试机/生产机远程 root 执行（密码在本地 gitignore 文件）
│   └── test-server-local.sh    # server.py Unix socket 回归（301/缓存头/Range/404/穿越）
├── dist/                       # 构建产物（.fpk，不入 Git）
└── docs/
    ├── workflow.md             # ★ 开发与发布流程（新会话从这开始）
    ├── fnos-app-spec.md        # fnOS 应用打包规范速查 + 踩坑记录
    ├── intro.md                # ★ 面向用户的专版介绍（应用市场文案源）
    ├── release.md              # 发布流程
    └── github-env-diagnosis.md # GitHub 通道环境诊断
```

## 构建

```bash
scripts/check.sh                             # 本地门禁（约10s，改完代码必跑）
scripts/build.sh --variant native --skip-download   # 缓存完整时必加 --skip-download
scripts/deploy-test.sh                       # 门禁+构建+传输+装测试机一条龙
```

流程细节、fnOS 坑位速查与发布清单见 [docs/workflow.md](docs/workflow.md)。

```bash
scripts/build.sh                          # Native 版（默认）→ dist/photocraft-<ver>-native-signed.fpk
scripts/build.sh --variant docker         # Docker 版 → dist/photocraft-<ver>-docker-signed.fpk
scripts/build.sh --skip-download          # 复用已下载的静态站（.cache/upstream-site）
scripts/build.sh --nosign                 # 本地调试包
scripts/sync-icons.sh                     # 上游图标更新时重新抽取
scripts/build-fnos-wasm.sh                # 重编 wasm（改 patches/ 或 i18n 后）
```

前提：`fnpack` 在 PATH，并已 `fnpack cert import` 开发者证书。

## 安装

应用中心 → 手动安装 → 选择 `.fpk`。Native 版装完即出现在桌面（`/app/photocraft`），无端口配置。详见 [docs/release.md](docs/release.md)。

安装后首次使用未授权目录时，应用会弹出 fnOS 系统授权引导页（显示目录名与位置），点「允许」即可把该目录授权给 PhotoCraft——这是 fnOS 用户授权模型的正常流程，授权结果持久生效。

## 已验证的环境与回归

- fnOS 1.2.1202 x86_64（测试机 127 + 生产机 147 双机）
- python312 运行时（fnOS 应用中心依赖自动安装）
- 桌面入口 / 统一网关 / 生命周期启停 / 卸载残留 / 端口冲突路径均已回归
- Playwright 真机 E2E：引擎就绪 / 右键直达 / 拾取器点击级打开 / 授权闭环（含独立浏览器路由授权）/ 启动页首帧 / NAS 状态探针
- 已知边界：独立浏览器场景宿主桥不可用（standalone web），pick/授权走 fnOS 路由授权页；fnOS `checkUserACL` 对授权空间外路径不可靠，服务端以 OS 探针裁决

## 上游与许可

- 上游：[storytold/photocraft](https://github.com/storytold/photocraft)（MIT / Apache-2.0 双许可），官方图标 `assets/app-icon` 同许可
- 本仓库的 fnOS 适配脚本与配置同样以 MIT 发布
- 面向用户的功能介绍与宣传文案：[docs/intro.md](docs/intro.md)
