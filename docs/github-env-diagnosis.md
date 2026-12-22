# GitHub 推送环境诊断（2026-12-22 16:43）

## 现象
git push/clone 到 github.com 报 gnutls_handshake failed: TLS connection was non-properly terminated

## 证据链
1. DNS: github.com → 198.18.0.70（lzc-opencode 隧道 fake-IP，DNS 被隧道接管）
2. 路由: 默认路由 100.64.0.1 dev lzc-opencode（所有流量走懒猫云隧道）
3. TCP 443 连接成功、TLS 握手完成（真证书 Verify return 0）——但一发应用数据即断
4. 境外全断: github/pypi/google/example.com/gh-proxy.com:443 全 000；ssh.github.com:443 kex 时被掐
5. 国内全通: baidu.com:443 → 200；阿里 DNS 223.5.5.5 ping 7ms；1400B 大包 0 丢包
6. 生产 NAS 同症状（境外 000 / baidu 200）；asus(192.168.11.180) No route to host，gitea 域名解析到 IPv6 ULA 不通
7. 本机 = 懒猫云 opencode 工作区（lcmd-webshell-agent … selector opencode@cloud.lazycat.lightos.entry）

## 结论
lzc-opencode 隧道的【境外代理出口】在懒猫云平台侧故障/被限。国内直连路径正常。
不归本机管，需懒猫云平台侧恢复（或用户换平台账号的网络出口设置）。

## 恢复后推送（一条命令）
cd ~/projects/photocraft-fnos
# 若远端仓库已建（web 建）:
git push https://github.com/pm-parker/photocraft-fnos.git --all --follow-tags
# 或直接从 bundle 恢复:
#   git clone /tmp/photocraft-fnos.bundle photocraft-fnos && cd photocraft-fnos
#   git remote set-url origin https://github.com/pm-parker/photocraft-fnos.git && git push --all --follow-tags

## 影响
- 推送 blocked，本地 git/bundle 完整（99K，3 commits + 2 tags）
- Gitea（asus 机器失联）同样 blocked，恢复后可推 gitea remote
- 不影响 fnOS 包构建/部署（上游 release 走 gh-proxy 镜像路径恢复前 build 需用 --skip-download（gh-proxy 镜像路径同样断））
