#!/usr/bin/env python3
"""（退役）网关浏览器计时需要有效 fnOS 会话 cookie；"invalid token" 时请重新
python3 scripts/e2e-fnos.py login 刷新 /tmp/pc-fnos-state.json。
服务端链路计时请用 scripts/diag-ws-open-time.py（app.sock，不需要会话）。"""
print(__doc__)
