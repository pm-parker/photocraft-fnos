# PhotoCraft for fnOS

[PhotoCraft](https://github.com/storytold/photocraft) 的飞牛 fnOS 专版——把这款专业级网页图像编辑器打包成 fnOS 原生应用，可安装到飞牛 NAS 并发布到飞牛应用市场。

PhotoCraft 本身是 Rust/WebAssembly 应用，全部编辑在浏览器本地完成，照片不上传、不出内网。本仓库只做 fnOS 适配，不改上游代码。

## 两种打包形态

| | Native（主线，v0.25+） | Docker（归档，v0.24.x） |
| --- | --- | --- |
| 服务进程 | python3 静态服务器（fnOS 托管 PID） | nginx:alpine 容器 |
| 运行时依赖 | `python312`（fnOS 应用中心自动安装） | Docker 服务 |
| 访问入口 | 统一网关 `/app/photocraft`（同域名 https、NAS 登录态保护） | 独立端口 `http://NAS:端口` |
| 安装向导 | 无需选端口 | 自定义端口 |
| 适用 | fnOS 1.1.3100+ | 需要 Docker 的环境 |

Native 版更贴近飞牛原生应用体验（桌面图标经 fnOS 桌面打开、网关同域名、未登录 NAS 的请求到不了应用），推荐使用。

## 仓库结构

```text
photocraft-fnos/
├── fpk-native/                 # Native 版包源码（主线）
│   ├── manifest                # install_dep_apps=python312, os_min_version=1.1.3100
│   ├── ICON.PNG / ICON_256.PNG # 官方品牌图标（scripts/sync-icons.sh 从上游抽取）
│   ├── app/
│   │   ├── server.py           # 静态服务器 + NAS 文件代理 + Studio/WS 路由（监听网关 Unix socket，纯 stdlib）
│   │   ├── engine.py / ws.py / studio.py  # 0.27.0 Studio 模式：NAS 引擎进程池 + WS 桥 + 会话路由
│   │   ├── studio.html         # Studio 浏览器壳（canvas + 工具栏 + 命令面板）
│   │   ├── fnos-sdk.js         # 飞牛官方 JS SDK（developer.fnnas.com 下载，单行压缩文件 wc -l=0 属正常）
│   │   ├── fnos-early.js / fnos-bridge.js  # 0.26.0 NAS 桥：pickUserFile 选文件 + 打开/保存接原生壳
│   │   ├── auth-callback.html  # SDK 授权回调页
│   │   ├── engine-meta/commands.json  # 引擎全量命令 schema（1040 条，Studio 面板工厂的数据源）
│   │   ├── bin/photocraft-cli  # NAS 引擎二进制（77MB musl 静态，build.sh 装入，不入 Git）
│   │   ├── www/                # 上游静态站（build.sh 装入，不入 Git）
│   │   └── ui/                 # 桌面入口 + fileTypes 右键关联（.psd/.xcf/.ora/.webp/.tiff）
│   ├── cmd/                    # 生命周期脚本（main 以 PID 托管 server.py）
│   └── config/
├── fpk/                        # Docker 版包源码（归档，--variant docker 可复打）
│   ├── app/docker/             # docker-compose.yaml + html/
│   ├── app/nginx/nginx.conf    # 分片 wasm 缓存规则（Native 版 server.py 与之对齐）
│   └── wizard/install          # 端口向导
├── scripts/
│   ├── check.sh                # 本地门禁：语法+SDK+服务端回归（部署前必绿）
│   ├── deploy-test.sh          # 一条命令：门禁→构建→传输→装到测试机
│   ├── build.sh                # --variant native|docker，下载上游 → fnpack 签名打包
│   ├── sync-fnos-sdk.sh        # fnos-sdk.js 完整性校验（防 0 字节/截断，build.sh 已接入）
│   ├── sync-icons.sh           # 从上游源码仓库抽取官方图标（web release 里没有）
│   ├── fnos-sudo.sh            # 测试机/生产机远程 root 执行（密码在本地 gitignore 文件）
│   ├── test-server-local.sh    # server.py Unix socket 回归（301/缓存头/Range/404/穿越）
│   └── test-studio-local.py    # Studio WS 协议回归（需真引擎，在测试机跑）
├── dist/                       # 构建产物（.fpk，不入 Git）
└── docs/
    ├── workflow.md             # ★ 开发与发布流程（新会话从这开始）
    ├── fnos-app-spec.md        # fnOS 应用打包规范速查 + 踩坑记录
    ├── github-env-diagnosis.md # GitHub 通道环境诊断（代理/隧道受限时的排查路径）
    └── release.md              # 发布流程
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
```

前提：`fnpack` 在 PATH，并已 `fnpack cert import` 开发者证书。`manifest` 里 `version` 是包版本，`upstream_version` 是对应的上游版本，二者独立递增。

## 安装

应用中心 → 手动安装 → 选择 `.fpk`。Native 版装完即出现在桌面（`/app/photocraft`），无端口配置。详见 [docs/release.md](docs/release.md)。

## 测试过的环境

- fnOS 1.2.1202 x86_64（测试机 + 生产机）
- python312 运行时（fnOS 应用中心依赖自动安装）
- 桌面入口 / 统一网关 / 生命周期启停 / 卸载残留 / 端口冲突路径均已回归

## 上游与许可

- 上游：[storytold/photocraft](https://github.com/storytold/photocraft)（MIT / Apache-2.0 双许可），官方图标 `assets/app-icon` 同许可
- 本仓库的 fnOS 适配脚本与配置同样以 MIT 发布
