#!/usr/bin/env python3
"""0.29.0 启动页验收：无头 Chrome 打开应用（带 ?open= 走完整加载链），抓启动页中段帧 + 最终帧 + 网络耗时。
复用 e2e-fnos.py 的登录会话（网关要求登录态，否则 invalid token）。"""
import asyncio, os, sys
from playwright.async_api import async_playwright

HOST = os.environ.get("PC_NAS_HOST", "192.168.11.127")
STATE = os.environ.get("PC_STATE", "/tmp/pc-fnos-state.json")
BASE = f"http://{HOST}:5666"
PSD = "/vol1/1000/Photos/45.psd"
SHOT1 = "/tmp/splash-mid.png"    # 加载中段（进度条 + 背景）
SHOT2 = "/tmp/app-final.png"     # 应用就绪（启动页应已淡出）
ARGS = ["--no-sandbox", "--use-angle=swiftshader", "--enable-unsafe-swiftshader",
        "--ignore-gpu-blocklist", "--enable-webgl", "--disable-gpu-vsync"]

async def main():
    if not os.path.exists(STATE):
        print(f"缺少登录态 {STATE}：先跑 python3 scripts/e2e-fnos.py login", file=sys.stderr)
        sys.exit(2)
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True,
            executable_path=os.environ.get("PC_CHROME",
                os.path.expanduser("~/.cache/ms-playwright/chromium-1228/chrome-linux64/chrome")),
            args=ARGS)
        ctx = await browser.new_context(viewport={"width": 1600, "height": 900}, storage_state=STATE)
        page = await ctx.new_page()
        errors = []
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: errors.append(str(e)))

        await page.goto(f"{BASE}/app/photocraft/?open={PSD}", wait_until="commit")
        await page.wait_for_timeout(250)          # 加载极早期：分片传输中，进度条应已可见
        await page.screenshot(path=SHOT1)
        mid = await page.evaluate("""() => {
            const s = document.querySelector('#photocraft_loading');
            if (!s) return {gone: true};
            const bg = getComputedStyle(s).backgroundImage;
            return {op: getComputedStyle(s).opacity,
                    bgLoaded: bg.includes('splash.jpg'),
                    brand: document.querySelector('#pc_brand')?.textContent,
                    bar: document.querySelector('#pc_bar')?.style.width,
                    detail: document.querySelector('#pc_detail')?.textContent};
        }""")
        # 等引擎就绪标志（turbo-boot 置位），最多 180s（远程中继可能慢）
        try:
            await page.wait_for_function("window.__pcEngineReady === true", timeout=180000)
        except Exception as e:
            print(f"engine-ready timeout: {e}")
        await page.wait_for_timeout(1200)          # 淡出 520ms + 余量
        await page.screenshot(path=SHOT2)
        gone = await page.evaluate("!!document.querySelector('#photocraft_loading')")
        perf = await page.evaluate("""() => performance.getEntriesByType('resource')
            .filter(r => r.name.includes('/chunks/'))
            .reduce((a, r) => ({n: a.n + 1, bytes: a.bytes + (r.transferSize || 0), ms: a.ms + r.duration}), {n: 0, bytes: 0, ms: 0})""")
        print("mid-splash:", mid)
        print("splash removed after ready:", gone)
        print("chunk fetches:", perf)
        print("console errors:", errors[:5] if errors else "none")
        await browser.close()

asyncio.run(main())
