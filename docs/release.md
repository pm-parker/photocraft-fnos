# 发布流程

## 1. 版本升级

1. 获取上游最新 release tag（如 `v0.24.7`），确认资产含 `photocraft-web-<version>.zip`
2. 更新 `fpk/manifest`：
   - `version=0.24.7`
   - `changelog=` 写本次变更（中文，用户可见）
   - 若上游改了图标，同步替换 `fpk/ICON.PNG`（64×64）、`fpk/ICON_256.PNG`（256×256）、`fpk/app/ui/images/icon_*.png`
3. `scripts/build.sh` 构建并产出 `dist/photocraft-0.24.7-signed.fpk`
4. 真机验证（见 §3），通过后打 tag `v0.24.7` 并推 Gitea
5. 在飞牛开放平台提交新版本

## 2. 下架与用户数据

- 应用市场下架：开放平台应用页 → 设置 → 下架；已安装用户不受影响
- 用户的 PhotoCraft 画布数据全在浏览器本地（IndexedDB），卸载应用不丢失，重装后仍在
- 用户如需清除画布数据，在浏览器中删除 `http://NAS:port` 的站点数据

## 3. 真机验证清单

在 fnOS 真机安装 `.fpk` 后逐项确认：

| # | 检查项 | 预期 |
| --- | --- | --- |
| 1 | 应用中心显示 | 名称 PhotoCraft、图标正常、版本正确 |
| 2 | 安装向导 | 出现端口输入，默认 8096；填已占用端口应被阻止 |
| 3 | 安装完成 | `curl http://NAS:port/healthz` 返回 200 |
| 4 | 桌面图标 | 点击打开编辑器，地址栏为 `http://NAS:port/` |
| 5 | 首次加载 | Network 面板：`app/*.part-*` 为 200、无 `Content-Encoding`、`Cache-Control` 含 `immutable` |
| 6 | 二次加载 | 关掉再开，速度明显快（分片缓存命中，不重新下载） |
| 7 | 编辑功能 | 打开一张照片，调整、保存/导出可用，导出文件与预览一致 |
| 8 | 升级 | 旧版上直接安装新版 .fpk，打开后无 404、无白屏（`photocraft-web.js` / `parts.txt` 走 no-cache） |

## 4. 发布记录

| 版本 | 日期 | 上游 tag | 包大小 | 备注 |
| --- | --- | --- | --- | --- |
| 0.24.6 | 2026-12-21 | v0.24.6 | 34 MB | 首次打包，待真机验证后提交审核 |
