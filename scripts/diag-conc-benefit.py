#!/usr/bin/env python3
"""验证 patched wasm 的并发读取：在真实浏览器里加载 turbo-boot 链路后直接计时。
不依赖 UI 完全启动——只要 wasm 起来，通过 manual fetch 模拟 nas_read_async 的分片模式，
对比串行 vs 并发的墙钟时间，验证网关并发收益仍然成立（服务端不变）。"""
import importlib.util, json, os, sys, time
from playwright.sync_api import sync_playwright

_spec = importlib.util.spec_from_file_location(
    "e2e_fnos", "/home/h523034406/projects/photocraft-fnos/scripts/e2e-fnos.py")
assert _spec is not None and _spec.loader is not None, "spec load failed"
E = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(E)

PSD = E.BASE + "/app/photocraft/nas/read?path=%2Fvol1%2F1000%2FPhotos%2F45.psd"
CH = 8 * 1024 * 1024

with sync_playwright() as pw:
    b = pw.chromium.launch(headless=True)
    ctx = b.new_context(storage_state=E.STATE if os.path.exists(E.STATE) else None)
    page = ctx.new_page()
    page.goto(E.BASE + "/app/photocraft/", wait_until="domcontentloaded", timeout=30000)
    E.ensure_session({}, page)
    page.wait_for_timeout(1500)  # 登录跳转后等上下文稳定，避免 evaluate 撞导航

    # 拿 total
    total = page.evaluate(
        """async (url) => {
            const r = await fetch(url, {headers: {Range: 'bytes=0-0'}});
            const cr = r.headers.get('Content-Range') || '';
            return parseInt(cr.split('/').pop(), 10) || 0;
        }""",
        PSD,
    )
    n = (total + CH - 1) // CH
    print(f"total {total/1048576:.1f}MB, {n} slices")

    t0 = time.time()
    serial_len = page.evaluate(
        """async ([url, ch, n]) => {
            let bytes = 0;
            for (let i = 0; i < n; i++) {
                const r = await fetch(url, {headers: {Range: `bytes=${i*ch}-${Math.min((i+1)*ch, TOTAL)-1}`}});
                const b = await r.arrayBuffer();
                bytes += b.byteLength;
            }
            return bytes;
        }""".replace("TOTAL", str(total)),
        [PSD, CH, n],
    )
    t_ser = time.time() - t0

    t0 = time.time()
    conc_len = page.evaluate(
        """async ([url, ch, n, conc]) => {
            const slices = new Array(n).fill(null);
            let next = 1;  // slice 0 via probe below
            async function pull(i) {
                for (let a = 0; a < 4; a++) {
                    try {
                        const r = await fetch(url, {headers: {Range: `bytes=${i*ch}-${Math.min((i+1)*ch, TOTAL)-1}`}});
                        if (!r.ok) throw new Error('http ' + r.status);
                        const b = await r.arrayBuffer();
                        if (b.byteLength !== Math.min((i+1)*ch, TOTAL) - i*ch) throw new Error('short');
                        slices[i] = b.byteLength;
                        return;
                    } catch (e) { await new Promise(r => setTimeout(r, 300 * 2**a)); }
                }
                throw new Error('slice ' + i + ' failed');
            }
            const probe = await fetch(url, {headers: {Range: 'bytes=0-0'}});
            slices[0] = (await probe.arrayBuffer()).byteLength;
            const workers = Array.from({length: Math.min(conc, n-1)}, async () => {
                while (next < n) { const i = next++; await pull(i); }
            });
            await Promise.all(workers);
            return slices.reduce((a, b) => a + (b || 0), 0);
        }""".replace("TOTAL", str(total)),
        [PSD, CH, n, 6],
    )
    t_conc = time.time() - t0
    print(f"serial 6x8MiB: {serial_len/1048576:.1f}MB in {t_ser:.1f}s = {serial_len/1048576/t_ser:.1f}MB/s")
    print(f"conc6  6x8MiB: {conc_len/1048576:.1f}MB in {t_conc:.1f}s = {conc_len/1048576/t_conc:.1f}MB/s  (x{t_ser/max(t_conc,0.01):.1f})")
    b.close()
