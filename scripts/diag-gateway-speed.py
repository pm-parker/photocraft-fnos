#!/usr/bin/env python3
"""浏览器视角计时（在 NAS 本机跑，经 fnOS 网关 :5666 回环）。"""
import time, urllib.request, urllib.parse

BASE = "http://127.0.0.1:5666"
HDRS = {"X-Trim-Userid": "1000", "X-Trim-Username": "admin"}

def timed(label, url, rng=None):
    h = dict(HDRS)
    if rng: h["Range"] = rng
    req = urllib.request.Request(url, headers=h)
    t0 = time.time()
    try:
        r = urllib.request.urlopen(req, timeout=180)
        data = r.read()
        dt = time.time() - t0
        kb = len(data) / 1024
        print(f"{label:26s} {dt:6.2f}s {kb:9.0f}KB {kb/max(dt,0.001):8.0f}KB/s  {r.status}")
    except Exception as e:
        print(f"{label:26s} FAIL {e}")

timed("page html", BASE + "/app/photocraft/")
timed("wasm part-aa (20M)", BASE + "/app/photocraft/app/photocraft-web-546203b0e836c332.part-aa")
timed("wasm part-ab (14M)", BASE + "/app/photocraft/app/photocraft-web-546203b0e836c332.part-ab")
timed("psd 8M range", BASE + "/app/photocraft/nas/read?path=" + urllib.parse.quote("/vol1/1000/Photos/45.psd"), rng="bytes=0-8388607")
timed("psd full 93M", BASE + "/app/photocraft/nas/read?path=" + urllib.parse.quote("/vol1/1000/Photos/45.psd"))
