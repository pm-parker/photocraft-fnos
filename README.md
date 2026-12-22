# PhotoCraft for fnOS

[PhotoCraft](https://github.com/storytold/photocraft) 的飞牛 fnOS 专版打包——运行在你自己 NAS 上的专业级网页图像编辑器。基于 WebAssembly，**全部处理在浏览器本地完成，照片不出内网**。

- 上游：storytold/photocraft（MIT / Apache-2.0 双许可）
- 本仓库只做 fnOS 适配：nginx 静态托管 + 应用中心生命周期脚本 + 安装向导 + 图标
- 产物：`dist/photocraft-<version>-signed.fpk`，可导入 fnOS 应用中心，或提交飞牛应用市场审核

## 功能亮点

| 特性 | 说明 |
| --- | --- |
| 专业级图层编辑 | 图层、蒙版、调整层、混合模式、滤镜 |
| 非破坏式编辑 | 随时回退任意一步，原始文件永不覆盖 |
| 全本地运算 | WebAssembly + Web Worker，无云端上传 |
| 打开即用 | 手机 / 平板 / 电脑浏览器直接访问，无需客户端 |
| 格式支持 | JPG / PNG / WebP / TIFF，含 HEIF 解码 |

## 目录结构

```
photocraft-fnos/
├── fpk/                        # fnOS 应用包源码（fnpack 的输入）
│   ├── manifest                # appname/version/desc/service_port 等
│   ├── ICON.PNG / ICON_256.PNG # 应用中心图标（64 / 256，取自上游 assets/app-icon 官方品牌图）
│   ├── app/
│   │   ├── docker/
│   │   │   ├── docker-compose.yaml   # nginx:alpine，宿主端口 ← wizard_http_port
│   │   │   └── html/                 # 上游静态站（build.sh 下载，不入 Git）
│   │   ├── nginx/nginx.conf          # 针对分片 wasm 的缓存/编码规则
│   │   └── ui/
│   │       ├── config               # 桌面入口（iframe → http://NAS:port/）
│   │       └── images/              # 桌面图标
│   ├── cmd/                  # 生命周期脚本（main 的 status 以容器 running 为准）
│   ├── config/resource       # 声明 docker-project
│   ├── config/privilege      # run-as: package
│   └── wizard/install        # 安装向导：端口
├── scripts/build.sh          # 下载上游 → 装入 html → fnpack 签名打包
├── dist/                     # 构建产物（.fpk）
└── docs/
    ├── release.md            # 版本升级 + 发布流程
    └── fnos-app-spec.md      # fnOS 应用打包规范速查（提炼自官方文档）
```

## 快速开始

### 环境要求

- Linux / macOS / WSL，bash、curl、python3
- [fnpack](https://developer.fnnas.com/docs/cli/fnpack) ≥ 1.3（`fnpack build`、`fnpack cert`）
- 已导入开发者证书：`fnpack cert import`（存于 `~/.config/fnpack/certificates/`）

### 构建

```bash
scripts/build.sh                # 下载上游 v<upstream_version> 静态站 + 官方图标抽取 + 签名打包
scripts/build.sh --skip-download  # 复用已下载的 html/，仅重新打包
scripts/build.sh --nosign       # 本地调试包（应用中心安装时会提示缺少签名）
```

GitHub 直连失败时自动回退加速镜像（gh-proxy.com → ghfast.top）。

### 安装到 fnOS

1. fnOS 桌面 → **应用中心 → 手动安装** → 选择 `dist/photocraft-*-signed.fpk`
2. 向导页填端口（默认 8096），系统会检测占用
3. 桌面出现 PhotoCraft 图标，点击以 iframe 方式打开；也可直接访问 `http://NAS地址:端口`
4. 验证：浏览器开发者工具 Network 面板，`app/*.part-*` 请求应为 `200`、无 `Content-Encoding`、带 `Cache-Control: immutable`

### 发布到飞牛应用市场

详见 [docs/release.md](docs/release.md)。要点：

1. 本地构建签名包并真机验证
2. 登录 [飞牛开放平台](https://developer.fnnas.com/)，提交应用（上传 .fpk + 截图 + 描述）
3. 容量/端口/权限声明与实际一致；`os_min_version` 与所用特性匹配（向导端口需 ≥ 1.2.1200）
4. 审核通过后上架；后续版本走同一入口升级

## nginx 配置要点

上游静态站由 Trunk 构建，wasm 切成 `app/*.part-*`（gzip 原样分片，页面用 `DecompressionStream` 自解压）与带内容哈希的 boot 文件。服务端必须：

- `.part-*`：**原样发送**，不加 `Content-Encoding`，`immutable` 长缓存；缺失返回 404 而非 HTML
- `app/photocraft-web.js`、`app/parts.txt`：**no-cache**（跨版本同名，否则升级后浏览器拿旧分片列表 → 404）
- 带哈希的 `*.js/*.wasm`：`immutable` 长缓存
- `index.html`：no-cache；`/healthz`：健康检查

完整规则见 `fpk/app/nginx/nginx.conf`。

## 许可

上游 PhotoCraft © storytold，MIT / Apache-2.0 双许可，保留一切权利。本仓库的适配层代码同样采用 MIT 许可。本包为非官方打包，与飞牛官方或上游作者无隶属关系。
```
