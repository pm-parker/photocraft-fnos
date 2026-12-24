#!/usr/bin/env python3
"""真机端到端自检：Playwright 登录 fnOS 桌面 → 打开 PhotoCraft（原版 UI）→ 验证 NAS 读写。

用法：
  python3 scripts/e2e-fnos.py login          # 只登录，截图 + dump cookie
  python3 scripts/e2e-fnos.py open <path>    # 登录后打开 ?open=<path>，截图 + console 收集
  python3 scripts/e2e-fnos.py session        # 复用已保存 storage_state，只跑页面探针

环境变量：
  PC_NAS_HOST   默认 192.168.11.127
  PC_NAS_USER   默认 h523034406
  PC_NAS_PASS   必填（登录密码）
  PC_STATE      storage_state 路径，默认 /tmp/pc-fnos-state.json
  PC_SHOTS      截图目录，默认 /tmp/pc-shots
"""
import json
import os
import sys
import time

from playwright.sync_api import sync_playwright

HOST = os.environ.get("PC_NAS_HOST", "192.168.11.127")
USER = os.environ.get("PC_NAS_USER", "h523034406")
PASS = os.environ.get("PC_NAS_PASS", "")
STATE = os.environ.get("PC_STATE", "/tmp/pc-fnos-state.json")
SHOTS = os.environ.get("PC_SHOTS", "/tmp/pc-shots")
BASE = f"http://{HOST}:5666"
APP = f"{BASE}/app/photocraft/"

ARGS = [
    "--no-sandbox",
    "--use-angle=swiftshader",
    "--enable-unsafe-swiftshader",
    "--ignore-gpu-blocklist",
    "--enable-webgl",
    "--disable-gpu-vsync",
]


def launch(p):
    import os
    # 可用 PC_CHROME 覆盖；默认用 playwright 自带 chromium-1228（依赖齐全）
    exe = os.environ.get("PC_CHROME", os.path.expanduser("~/.cache/ms-playwright/chromium-1228/chrome-linux64/chrome"))
    return p.chromium.launch(headless=True, executable_path=exe, args=ARGS)


def ctx_new(browser, reuse=True):
    kw: dict = {"viewport": {"width": 1600, "height": 1000}}
    if reuse and os.path.exists(STATE):
        kw["storage_state"] = STATE
    return browser.new_context(**kw)


def shot(page, name):
    try:
        os.makedirs(SHOTS, exist_ok=True)
    except OSError:
        pass
    p = os.path.join(SHOTS, name + ".png")
    page.screenshot(path=p)
    return p


def cmd_login(p):
    b = launch(p)
    c = ctx_new(b, reuse=False)
    page = c.new_page()
    page.goto(BASE + "/", wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(3000)
    print("url:", page.url)
    print("title:", page.title())
    ins = page.eval_on_selector_all(
        "input",
        "els => els.map(e => ({type: e.type, name: e.name, id: e.id, ph: e.placeholder, cls: e.className}))",
    )
    print("inputs:", json.dumps(ins, ensure_ascii=False))
    btns = page.eval_on_selector_all(
        "button, [role=button], input[type=submit]",
        "els => els.map(e => ({t: (e.innerText||e.value||'').trim().slice(0,20), cls: e.className}))",
    )
    print("buttons:", json.dumps(btns[:15], ensure_ascii=False))
    print("shot:", shot(page, "login-page"))
    c.storage_state(path=STATE)
    b.close()


def fill_login(page):
    """登录：fill 剶 body 级等待（semi 组件挂载后 fill 可能打在过渡态 DOM 上），用轮询兜底。"""
    for attempt in range(3):
        try:
            page.wait_for_selector("#username", state="visible", timeout=30000)
            page.wait_for_timeout(1500)  # 等 semi 组件挂载稳定
            page.fill("#username", USER)
            page.fill("#password", PASS)
            print(f"filled attempt {attempt+1}:", USER[:3] + "***", "pw len", len(PASS))
            page.wait_for_timeout(800)
            btn = page.locator("button:has-text('登录')").first
            for _ in range(20):
                if btn.is_enabled():
                    break
                page.wait_for_timeout(500)
            btn.click(timeout=15000)
            page.wait_for_timeout(6000)
            if "login" not in page.url.lower():
                return  # 登录成功
            print("still on login, retry...")
        except Exception as e:
            print("login attempt err:", str(e)[:120])
    raise RuntimeError("login failed after 3 attempts")


def ensure_session(p, page):
    """确认已登录；未登录则现场登录并保存 state。"""
    if page.locator("#password").count():
        print("-> 需要登录")
        fill_login(page)
        page.context.storage_state(path=STATE)
        print("state saved:", STATE)
        return True
    return False


def probe_app(page, path=None):
    logs, reqs = [], []
    page.on("console", lambda m: logs.append(f"[{m.type}] {m.text[:300]}"))
    page.on("pageerror", lambda e: logs.append(f"[pageerror] {str(e)[:300]}"))
    page.on("response", lambda r: reqs.append((r.status, r.url[:120])))
    url = APP + (f"?open={path}" if path else "")
    t0 = time.time()
    page.goto(url, wait_until="domcontentloaded", timeout=120000)
    print("goto:", page.url, f"{time.time()-t0:.1f}s")
    page.wait_for_timeout(12000)
    canvas = page.locator("canvas").count()
    print("canvas:", canvas)
    me = None
    try:
        me = page.evaluate("fetch('/app/photocraft/api/nas/status', { credentials: 'include' }).then(r => r.text())")
    except Exception as e:
        me = "ERR " + str(e)[:120]
    print("me:", str(me)[:200])
    bad = [r for r in reqs if r[0] >= 400]
    print("http>=400:", json.dumps(bad[:10], ensure_ascii=False))
    print("console:", json.dumps(logs[-15:], ensure_ascii=False))
    return page


def cmd_open(p, path):
    b = launch(p)
    c = ctx_new(b, reuse=True)
    page = c.new_page()
    page.goto(BASE + "/", wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(2500)
    if ensure_session(p, page):
        print("logged in, url:", page.url)
        print("shot:", shot(page, "desktop"))
    probe_app(page, path)
    print("shot:", shot(page, "app-open"))
    if path:
        # 打开后验收：等引擎就绪（turbo-boot 注入 window.__pcEngineReady），
        # 然后读 doc 信息 + 存档 shot + 验证 fnos bridge 状态
        t_open = time.time()
        ready = False
        try:
            page.wait_for_function("window.__pcEngineReady === true", timeout=120000)
            ready = True
        except Exception:
            pass
        print("engine-ready:", ready, f"{time.time()-t_open:.1f}s")
        if ready:
            page.wait_for_timeout(8000)  # 等 doc.open + 首帧
            info = None
            try:
                info = page.evaluate(
                    "fetch('/app/photocraft/api/nas/status',{ credentials:'include'}).then(r=>r.json())"
                )
            except Exception as e:
                info = {"err": str(e)[:120]}
            print("nas-status:", json.dumps(info, ensure_ascii=False)[:300])
        print("shot:", shot(page, "app-doc"))
    b.close()


def cmd_session(p):
    b = launch(p)
    c = ctx_new(b, reuse=True)
    page = c.new_page()
    probe_app(page, os.environ.get("PC_OPEN", "/vol1/1000/Photos/45.psd"))
    print("shot:", shot(page, "app-session"))
    b.close()


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "login"
    if not PASS and mode in ("login", "open"):
        print("需要 PC_NAS_PASS"); sys.exit(2)
    with sync_playwright() as p:
        if mode == "login":
            cmd_login(p)
        elif mode == "open":
            cmd_open(p, sys.argv[2] if len(sys.argv) > 2 else None)
        elif mode == "session":
            cmd_session(p)
        else:
            print("unknown mode", mode); sys.exit(2)
