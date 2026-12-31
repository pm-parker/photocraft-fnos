# photocraft-fnos 开发与发布流程

> 本文是唯一权威流程。沉淀自 0.24.6 → 0.27.0 的全部实战教训（2026-12-21 ~ 12-23）。
> 新会话从这里开始：读完本文即可安全操作，无需翻聊天记录。

## 环境一览

| 项 | 值 |
| --- | --- |
| 本地仓库 | `~/projects/photocraft-fnos`（main 分支，GitHub 同步） |
| GitHub | https://github.com/pm-parker/photocraft-fnos （pm-parker 账号） |
| Gitea 镜像 | gitea.pcfast.heiyu.space（asus 192.168.11.180 转发；该机常失联） |
| **测试机** | **192.168.11.127**（trim-91f5，fnOS 1.2.1202 x86_64），ssh 密钥免密，sudo 需密码 |
| 生产机 | 192.168.11.147（fnos）——**禁止在上面测试** |
| 远程 root | `scripts/fnos-sudo.sh <host> '<整条命令>'`（密码走 stdin；命令必须整体包进 `bash -c` 语义，见下） |
| 密码 | `scripts/.fnos-passwords.env`（已 gitignore，禁止提交） |
| 坑位表 | 本文“fnOS 平台坑位速查”；完整规范在 `docs/fnos-app-spec.md` |

## 日常循环（改代码 → 上测试机）

```bash
# 1. 改完代码，本地门禁（约 10s；大段编辑后必跑——两次把 studio.html 改出语法错误的教训）
scripts/check.sh            # 全套：py 语法 + 内嵌 JS + SDK 完整性 + server 回归 24/24
scripts/check.sh --fast     # 只做语法+SDK（编辑中途快速反馈）

# 2. 构建并部署到测试机（内部先跑 --fast 门禁）
scripts/deploy-test.sh          # 或 scripts/deploy-test.sh dbg1 临时加版本后缀便于识别

# 3. 真机验证（测试机上）
#    - 应用中心/桌面图标：http://192.168.11.127:5666/app/photocraft/
#    - 服务端日志：scripts/fnos-sudo.sh test 'tail -20 /vol1/@appcenter/photocraft/debug.log'

# 4. 通过后提交推送
git add -A && git commit -m "..." && git push origin main
```

## 本地回归怎么分工

| 测试 | 在哪跑 | 需要什么 |
| --- | --- | --- |
| `test-server-local.sh`（24 用例：301/缓存头/Range/404/穿越） | 本地 | 无（Unix socket 起真 server.py） |
| `test-studio-local.py`（WS 协议：open/exec/render/save） | **测试机** | 外置引擎（`PC_ENGINE_CLI` 指向测试机上的 photocraft-cli）+ 夹具 PSD（`/vol1/1000/Photos/45.psd`）；**引擎不随包**，见下 |
| 门禁 `check.sh` | 本地 | 外置引擎未就位时 Studio 项自动 SKIP（不是失败） |

Studio 协议回归在测试机跑（部署后抽查）：
```bash
scp scripts/pc-ws-probe.py test:/tmp/
ssh test 'PROBE_UID=1000 python3 /tmp/pc-ws-probe.py /vol1/@appcenter/photocraft/app.sock /vol1/1000/Photos/45.psd'
# 全绿标准：101 → ready → open ok（<1s）→ 首帧 push（<2s）→ exec/render/inspect ok
```

## 构建注意

- **`--skip-download`**：`.cache/upstream-site` 完整时必加（GitHub 通道不稳，避免无谓下载失败）
- **引擎二进制不随包（0.30.1 起）**：`photocraft-cli` 是 musl 静态 ELF，只能绑一种 CPU 架构；manifest 为 `platform=all`，带 x86-64 引擎提交会被应用市场拒审（ARM 设备 Exec format error，0.30.0 审核反馈）。Studio 入口 0.28.8 已下线，当前没有任何 UI 会启动引擎，所以 build.sh 会**主动删除** `fpk-native/app/bin/`。包内不含任何架构相关二进制，纯 Python + wasm 全架构可用。Studio 协议回归如需引擎，在测试机上另行放置并用 `PC_ENGINE_CLI` 指过去
- **fnos-sdk.js**：飞牛官方 JS SDK（developer.fnnas.com 下载，~52KB 单行压缩）。**`wc -l` = 0 是正常的**（单行文件）；
  校验用 `scripts/sync-fnos-sdk.sh --check`（查 TrimApp 导出），build.sh 已接入门禁。换 fnOS 大版本需重新下载
- **版本号**：`fpk-native/manifest` 的 `version=`；上游版本记录在 `upstream_version=`

## fnOS 平台坑位速查（踩过的，别再踩）

| 坑 | 处理 |
| --- | --- |
| `appcenter-cli install-fpk` **不升级**已装应用（只报 `is installed.`） | 先 `uninstall` 再 `install-fpk`；真正 UI 升级路径只能在应用中心验证 |
| 安装完成自动启动，紧跟 `start` 报 code 10500 | 先 `status` 再决定是否 start |
| fnOS 落盘 manifest 键值带空格填充 | `grep` 判 version 会失手，读文件看原文 |
| `sudo -S` 只把首参当命令 | 整条命令包进 `bash -c "..."`；密码经 stdin 传，不落盘 |
| 网关单流限速严重 | 大文件必须分片并发（turbo-boot 24 片 gzip + 6 并发） |
| **HTTP 下 Chrome 不接受 `Content-Encoding: br/gzip`** | 分片绝不发编码头；解压由前端 `DecompressionStream` 做（0.25.2 翻车教训） |
| `*.part-*` 必须无 Content-Encoding + immutable；`parts.txt`/loader 必须 no-cache | 上游 HOSTING.md 约束，server 回归覆盖 |
| WebSocket 经反代 + fnOS 网关 + trim_http_cgi 三跳 | 已验证全通（Upgrade 透传 + X-Trim-Userid 注入）；ws-test.html 可随时复验 |
| heredoc 喂 `bash -s` 时 `sudo -S` 会吃掉 stdin | 远程脚本一律走 `fnos-sudo.sh` 单命令形态 |
| `pkill -f` 模式含自己命令行时会自杀 | 先 `pgrep -f` 取 pid 再 kill（ PID 列表排除 $$） |
| 直连 app.sock 探 WS 必须：完整握手 + 网关前缀 + `X-Trim-Userid` + 按 ref 等应答 | 用 `scripts/pc-ws-probe.py`（现成探针），别手搓 |
| 大段编辑 JS/HTML 后 | **必须 `check.sh` 再部署**（studio.html 两次语法翻车的根因） |
| `listVolumeRoots` 实测不存在（200005 Not Found） | 授权边界回退：`/vol1/<uid>` 约定挂载点（server.py `path_in_grant_roots`） |
| fnOS `checkUserACL` 对 `/vol1` 授权空间外不可靠 | `/tmp` 返回 writable:true 但其下应用自有目录 false（与 OS 矛盾）；**写权限一律 OS 探针裁决**（studio.py `_save`） |
| TrimACL 是 fnOS 私有层，两台同版本机器配置可不同 | 147 `/vol1/1000` 无 uid:910 ACE → 403；`trimacl -m a:u:910:rwxpDaAeEc:dfd <dir>` 补授权；看真实权限用 `trimacl <path>`（`getfacl` 看不到） |
| nas_pick 页 fetch 相对路径会双前缀（`/nas/nas/list`） | 用 `location.pathname.replace(/\/nas\/pick$/,"")` 算绝对前缀 |
| 页面注入 Array 给 `.has()` 调用会 TypeError 且渲染静默中止 | `json.dumps` 后包 `new Set(...)`；E2E 断言用真实类名（`#files .file`，不是臆造的 `.pc-row`） |
| 上游 `image.adjustments.invert` 对多层 PSD 合成无效 | 引擎行为：对激活合成不生效、flatten 后生效；编辑生效性断言用单层 PNG 夹具，别用 PSD |
| saved 应答后 `_push_doc` 仍在后台 | 紧接的下一条命令可能撞瞬态 `busy`；测试脚本 sleep 1s 重发 |

## 发布清单（发版时）

1. `fpk-native/manifest`：`version=` 升位，`changelog` 补一行
2. `scripts/check.sh` 全绿
3. `scripts/build.sh --variant native --skip-download`，产物 `dist/photocraft-<v>-signed.fpk`
4. 测试机装包验证：安装无回滚、桌面图标非默认、原版模式打开/编辑/保存、生命周期（停止/启动/卸载）；**确认包内无 `app/bin/`**（有则必被拒审）
5. 生产机（147）同样装包（生产机是用户自己的机器，装前确认用户知情）
6. git tag `v<版本>` 并推送；GitHub Release 附 fpk
7. 提交飞牛应用市场（manifest 的 distributor/distributor_url 已定：pm-parker）

## 已知未完成（接手从这里开始）

- Studio 模式（已废弃自研壳，0.28 起走 patched 原版 wasm；`fnos.rs` 桥 + `nas_read/nas_write/nas_stat/pick` 已入库）
- 生产机 147 浏览器级 E2E：`scripts/e2e-prod.py` 已就绪，**147 web 登录密码与 127 不同**，需用户 `E2E_PASS=... python3 scripts/e2e-prod.py`
- 生产机 147 照片库权限已用 `chmod -R o+rX` 临时放开（其他用户目录仍默认）；更优解是 fnOS 相册设置里把 AppUsers 加进共享，待用户决策
- Gitea 镜像推送（等 asus 180 恢复）→ todo #43
- 应用中心 UI 升级路径验证（CLI 无法覆盖，需人工点一次）→ todo #44
- Nowledge 503 未恢复，canonical 记忆待补写
