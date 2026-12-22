# fnOS 应用打包规范速查

提炼自飞牛官方文档（developer.fnnas.com），只保留本包用到的部分。完整规范以官方为准。

## 包结构（Docker 应用模式）

```text
<app>/
├── manifest            # 键值对元数据
├── ICON.PNG            # 64×64 应用中心图标
├── ICON_256.PNG        # 256×256
├── app/
│   ├── docker/
│   │   └── docker-compose.yaml
│   └── ui/
│       ├── config      # 桌面入口注册（JSON）
│       └── images/
├── cmd/                # 生命周期脚本（必须可执行）
│   ├── main            # start | stop | status
│   ├── install_init / install_callback
│   ├── upgrade_init / upgrade_callback
│   ├── uninstall_init / uninstall_callback
│   └── config_init / config_callback
├── config/
│   ├── resource        # 资源声明：docker-project
│   └── privilege       # 运行身份
└── wizard/
    ├── install         # 安装向导（JSON 文件，不是目录！）
    ├── upgrade
    ├── uninstall
    └── config
```

**fnpack 校验坑**：`wizard/install` 必须是文件。写成 `wizard/install/install` 会报 `File "install" is not valid due to JSON format or content validation failure`。

## manifest 关键字段

| 键 | 说明 |
| --- | --- |
| `appname` | 小写、数字、连字符 |
| `version` | 语义版本 |
| `service_port` | 宿主端口；可引用向导变量 `${wizard_http_port}`，多端口用逗号 |
| `checkport=true` | 启动前检测端口占用，占用则阻止启动 |
| `os_min_version` | 向导变量端口需 `1.2.1200`+ |
| `desktop_uidir` / `desktop_applaunchname` | 桌面入口目录 + 入口 key |
| `disable_authorization_path=true` | 不走 fnOS 网关鉴权（直接暴露端口时使用） |
| `ctl_stop=true` | 允许应用中心停止应用 |
| `source=thirdparty` | 第三方应用 |
| `platform=all` | 全架构 |

## docker-compose.yaml 约定

```yaml
services:
  <svc>:
    image: nginx:alpine
    container_name: <app>-web        # cmd/main 的 status 按此名 docker inspect
    restart: unless-stopped
    ports:
      - "${TRIM_SERVICE_PORT}:8080"  # 宿主端口来自 service_port
    volumes:
      - "${TRIM_APPDEST}/docker/html:/usr/share/nginx/html:ro"
```

- `${TRIM_SERVICE_PORT}`、`${TRIM_APPDEST}` 由 fnOS 注入
- 官方模板用 nginx 直接暴露端口；统一网关（Unix Socket）模式见文档 gateway 章节
- **`container_name` 必须与 `cmd/main` 中检查的名字一致**，否则状态永远显示未运行

## cmd/main 退出码

| 命令 | 退出码 |
| --- | --- |
| `status` | `0` 运行中 / `3` 未运行 |
| `start` / `stop` | Docker 模式下 compose 由应用中心托管，直接 `exit 0` |
| 未知 | `1`，错误写 `${TRIM_TEMP_LOGFILE}` |

**回调脚本铁律**：`install_callback` / `upgrade_callback` 非零退出 → fnOS 整体回滚安装。脚本内任何失败只记日志，永远 `exit 0`。

## 常用 TRIM_* 环境变量

`TRIM_APPNAME` `TRIM_APPVER` `TRIM_OLD_APPVER` `TRIM_APPDEST` `TRIM_PKGETC` `TRIM_PKGVAR` `TRIM_PKGTMP` `TRIM_PKGHOME` `TRIM_SERVICE_PORT` `TRIM_TEMP_LOGFILE` `TRIM_SYS_TIMEZONE` `TRIM_SYS_ARCH` `TRIM_UID` `TRIM_GID`

## 向导（wizard/install）

```json
[
  {
    "stepTitle": "访问端口",
    "items": [
      { "type": "text", "field": "wizard_http_port", "label": "监听端口", "initValue": "8096",
        "rules": [{ "required": true, "message": "请输入端口号" }, { "pattern": "^[0-9]{2,5}$", "message": "2–5 位数字" }] },
      { "type": "tips", "helpText": "提示文字" }
    ]
  }
]
```

- 字段名即环境变量名，自定义字段用 `wizard_` 前缀，**不要**用 `TRIM_` 前缀
- 类型：`text` `password` `radio` `checkbox` `select` `switch` `tips`

## 桌面入口（app/ui/config）

```json
{
  ".url": {
    "<desktop_applaunchname>": {
      "title": "PhotoCraft", "icon": "images/icon_{0}.png", "type": "iframe",
      "protocol": "http", "port": "${wizard_http_port}", "url": "/", "allUsers": true
    }
  }
}
```

## 打包与签名

```bash
fnpack cert import <cert.zip>          # 开发者证书 → ~/.config/fnpack/certificates/
fnpack build --key developer.key --cert developer.crt -d ./fpk
fnpack build --nosign                  # 仅本地调试
```

**文件 uid 坑**：fnOS 解包后以 root 执行 `cmd/*`，tar 内 uid 非 0 的文件会被剥掉执行位。构建时用 `unshare -r --map-root-user fnpack build …` 让归档内 uid 为 0。

## 踩坑记录

| 现象 | 原因 | 处置 |
| --- | --- | --- |
| `File "install" is not valid` | `wizard/install` 是目录 | 改为文件 |
| 状态永远"未运行" | `cmd/main` 容器名与 compose 不一致 | 对齐 `container_name` |
| 安装后 cmd 脚本无执行权限 | 归档内 uid 非 0 | `unshare -r` 构建 |
| 安装成功但立刻回滚 | 回调脚本非零退出 | 回调脚本永远 `exit 0` |
| 本机 `docker`/`nginx` 都没有 | 开发机不是 fnOS | HTTP 层验证移到真机 |
| `install-fpk` 对已装应用报 `is installed.` 且不升级 | CLI 无 `upgrade-fpk`，升级走应用中心 UI | 升级验证用「卸载→重装」或 UI |
| 安装后立即 `start` 报 `code 10500` | 安装完成已自动启动，再 start 撞上时序 | 不要紧跟 install 调 start，先 `status` |
| 端口被占时 `start` 报 `code 11000` | `checkport=true` 生效 | 正确行为，释放端口后可恢复 |
| `grep ^version= /var/apps/<app>/manifest` 查不到 | fnOS 落盘时键值用空格填充 | 用 `grep -E "^version" \| tr -s " "` |
| `sudo -S appcenter-cli install-fpk …` 报 `command not found` | `sudo` 只把首参当命令 | `sudo -S bash -c '<整条命令>'` |
| **桌面/应用中心显示 fnOS 默认图标** | 桌面通过 `/app-center-static/icon/<appname>/icon.png` 读 **`/var/apps/<appname>/ICON.PNG`**（应用中心列表用 `ICON_256.PNG`），不是 `ui/images/`；若 ICON.PNG 几乎全透明（本例：生成的图标主体落在图外，整图透明），前端 fallback 到默认图 | 用 `scripts/sync-icons.sh` 从上游源码仓库 `assets/app-icon/photocraft.ico` 抽取官方品牌图（web release zip 里没有图标）；build.sh 校验 alpha 覆盖整幅且不透明比 ≥ 0.85（圆角方块设计四角透明，正常约 0.9+，门槛只防全透明废图） |

## 命令行测试（appcenter-cli）

```bash
printf 'wizard_http_port=8096\n' > /tmp/app.env          # 向导值，ini 格式
appcenter-cli check photocraft                             # Not Installed
appcenter-cli install-fpk /tmp/photocraft.fpk --env /tmp/app.env   # 安装（~30s）
appcenter-cli status photocraft                            # running / stopped / noinstall
/var/apps/photocraft/cmd/main status; echo $?              # 0 运行 / 3 未运行
appcenter-cli stop photocraft && appcenter-cli start photocraft
appcenter-cli uninstall photocraft                          # 保留 @appconf/@apphome/@appdata/@appmeta
```

`--env` 文件对应 UI 安装向导的输入项，字段名 = 向导 `field`。

## 真机验证清单（2026-12-21 在 fnOS 1.2.1202 x86_64 通过）

- [x] `install-fpk` 32 s 完成，无回滚；cmd 脚本执行位保留
- [x] 容器 `healthy`，端口映射 `0.0.0.0:8096->8080`，compose 由 fnOS 托管（`restart=unless-stopped`）
- [x] `index.html` / `parts.txt` / `photocraft-web.js` → `Cache-Control: no-cache`
- [x] `*.part-*` → `application/octet-stream`，无 `Content-Encoding`，`immutable` 长缓存；拼接后 gzip 魔数 `1f8b` → 解压 86 MB → `\0asm`
- [x] `*_bg.wasm` → `application/wasm`；boot js / snippet → `text/javascript` + `immutable`
- [x] 不存在资源 → 404（非 SPA 回退）
- [x] 桌面入口注册：`open_type=iframe`，`url={protocol:http, port:8096, path:/}`
- [x] stop → `main status` exit 3 / 容器 Exited / 端口释放；start → exit 0 / HTTP 200；连续 3 轮循环稳定
- [x] 端口被占 → `start` 拒绝（code 11000），释放后恢复
- [x] uninstall 清除容器 / 网络 / `@appcenter` / `@apptemp`，端口释放；重装正常
