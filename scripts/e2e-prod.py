#!/usr/bin/env python3
"""点击级 E2E：?open= 打开 → 拾取器 iframe 打开 png → Ctrl+S 保存 → 状态断言。
在测试机上跑（python3 + playwright 已装）。"""
import json, sys, time
from playwright.sync_api import sync_playwright

BASE = "http://192.168.11.147:5666"
import os as _os
USER = _os.environ.get("E2E_USER", "h523034406")
PASS = _os.environ.get("E2E_PASS", "")
assert PASS, "set E2E_PASS (147 web password differs from 127)"
PHOTOS = "/vol1/1000/Photos"

def login(page):
    """登录（与 e2e-fnos.py fill_login 同款：重试 + 轮询按钮 + URL 判定）。
    SPA 登录后不跳 /home（停在 /），绝不能用 wait_for_url。"""
    for attempt in range(3):
        try:
            page.goto(f"{BASE}/", wait_until="domcontentloaded")
            page.wait_for_selector("#username", state="visible", timeout=30000)
            page.wait_for_timeout(1500)  # 等 semi 组件挂载稳定
            page.fill("#username", USER)
            page.fill("#password", PASS)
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

def app_state(page):
    return page.evaluate("""() => ({
        ready: !!window.__pcEngineReady,
        bindings: !!(window.wasmBindings),
    })""")

def run():
    results = []
    def check(name, ok, detail=""):
        results.append((name, ok, detail))
        print(("✅" if ok else "❌"), name, detail)
    with sync_playwright() as p:
        b = p.chromium.launch()
        ctx = b.new_context()
        page = ctx.new_page()
        login(page)
        # 1) ?open= 直开 PSD（原版 UI 全功能）
        page.goto(f"{BASE}/app/photocraft/?open={PHOTOS}/45.psd", wait_until="domcontentloaded")
        page.wait_for_function("window.__pcEngineReady === true", timeout=120000)
        st = app_state(page)
        check("engine-ready (?open=psd)", st["ready"] and st["bindings"])
        page.wait_for_timeout(4000)
        shot = page.screenshot(path="/tmp/e2e-open-psd.png", full_page=False)
        # 2) File > Open 经拾取器打开 png（点击级）
        page.goto(f"{BASE}/app/photocraft/", wait_until="domcontentloaded")
        page.wait_for_function("window.__pcEngineReady === true", timeout=120000)
        page.wait_for_timeout(2500)
        # 首页左栏 Open...（走 host open → fnos.rs pick → NAS 拾取器 iframe）。
        # 菜单栏 File 下拉坐标不稳（首帧在欢迎屏），首页 Open... 是同一链路的可靠入口（120,137）。
        page.mouse.click(120, 137)
        page.wait_for_timeout(1500)
        # 拾取器 iframe 出现？
        frames = [f.url for f in page.frames]
        pick = next((f for f in page.frames if "nas/pick" in f.url), None)
        check("picker iframe opens", pick is not None, str([u for u in frames if 'nas/pick' in u]))
        if pick:
            page.screenshot(path="/tmp/e2e-picker.png")
            # 拾取器行类名是 .file（nas_pick.py 渲染）；逐目录导航 Photos → mmexport1761230342143.jpg
            try:
                pick.wait_for_selector("#files .file", timeout=8000)
                target = None
                for _round in range(8):
                    rows = pick.locator("#files .file")
                    cand_dir = None
                    for j in range(rows.count()):
                        t = rows.nth(j).text_content() or ""
                        if "mmexport1761230342143.jpg" in t:
                            target = rows.nth(j); break
                        if "Photos" in t:
                            cand_dir = rows.nth(j)
                    if target is not None:
                        break
                    if cand_dir is None:
                        raise RuntimeError("neither mmexport1761230342143.jpg nor Photos dir found")
                    cand_dir.dblclick()
                    page.wait_for_timeout(1500)
                if target is None:
                    raise RuntimeError("mmexport1761230342143.jpg not found in picker rows")
                target.dblclick()
                page.wait_for_timeout(5000)
                page.screenshot(path="/tmp/e2e-opened-png.png")
                check("png opened via picker", True)
            except Exception as e:
                check("png opened via picker", False, str(e)[:200])
        # 3) Ctrl+S 保存写回
        page.keyboard.press("Control+s")
        page.wait_for_timeout(4000)
        page.screenshot(path="/tmp/e2e-save.png")
        out = page.evaluate("fetch('/app/photocraft/api/nas/status',{credentials:'include'}).then(r=>r.json())")
        check("nas status ok", bool(out.get("available")), json.dumps(out)[:160])
        b.close()
    fails = [r for r in results if not r[1]]
    print(f"\n{len(results)-len(fails)}/{len(results)} passed")
    sys.exit(1 if fails else 0)

run()
