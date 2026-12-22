# PhotoCraft for fnOS

[PhotoCraft](https://github.com/storytold/photocraft) 的飞牛 fnOS 专版——把这款专业级网页图像编辑器打包成 fnOS 应用，可安装到飞牛 NAS 并发布到飞牛应用市场。

PhotoCraft 本身是 Rust/WebAssembly 应用，全部编辑在浏览器本地完成，照片不上传、不出内网。本仓库只做 fnOS 适配，不改上游代码。

## 两种打包形态

| | Native（主线，v0.25+） | Docker（归档，v0.24.x） |
| --- | --- | --- |
| 服务进程 | python3 静态服务器（fnOS 托管） | nginx:alpine 容器 |
| 运行时依赖 | `python312`（fnOS 自动安装） | Docker 服务 |
| 访问入口 | 统一网关 `/app/photocraft`（同域名 https、NAS 登录态） | 独立端口 `http://NAS:端口` |
| 适用 | 所有 fnOS 1.1.3100+ | 需要 Docker 的环境 |

Native 版更贴近飞牛原生应用体验，推荐使用。Docker 版保留在 `docker` 分支与 `v0.24.*` 标签。

## 仓库结构

```
photocraft-fnos/
├── fpk/                        # fnOS 应用包源码（fnpack 的输入）
│   ├── manifest
│   ├── ICON.PNG / ICON_256.PNG # 官方品牌图标（scripts/sync-icons.sh 从上游抽取）
│   ├── app/
│   │   ├── www/                # 上游静态站（build.sh 下载，不入 Git）
│   │   ├── server.py           # 静态服务器：监听网关 Unix socket
│   │   └── ui/                 # 桌面入口（统一网关）
│   ├── cmd/                    # 生命周期脚本（main 以 PID 托管 server.py）
│   ├── config/
│   └── wizard/
├── scripts/
│   ├── build.sh                # 下载上游 → 装入 www → fnpack 签名打包
│   ├── sync-icons.sh           # 从上游源码仓库抽取官方图标
│   └── fnos-sudo.sh            # 测试机/生产机远程 root 执行（密码本地文件，不入库）
├── dist/                       # 构建产物（.fpk，不入 Git）
└── docs/
    ├── fnos-app-spec.md        # fnOS 应用打包规范速查 + 踩坑记录
    └── release.md              # 发布流程
```

## 构建

```bash
scripts/build.sh                # 下载上游 v<upstream_version> + 签名打包 → dist/photocraft-<version>-signed.fpk
scripts/build.sh --skip-download  # 复用已下载的 www
scripts/build.sh --nosign        # 本地调试包
scripts/sync-icons.sh           # 上游图标更新时重新抽取
```

前提：`fnpack` 在 PATH，并已 `fnpack cert import` 开发者证书。`manifest` 里 `version` 是包版本，`upstream_version` 是对应的上游版本，二者独立递增。

## 安装

应用中心 → 手动安装 → 选择 `.fpk`。详见 [docs/release.md](docs/release.md)。

## 上游与许可

- 上游：[storytold/photocraft](https://github.com/storytold/photocraft)（MIT / Apache-2.0 双许可）
- 本仓库的 fnOS 适配脚本与配置同样以 MIT 发布
