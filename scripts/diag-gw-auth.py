#!/usr/bin/env python3
"""网关回环需要登录态：先用 cookie jar 登录 fnOS，再测下载速度。"""
import http.cookiejar, json, time, urllib.parse, urllib.request

BASE = "http://127.0.0.1:5666"
cj = http.cookiejar.CookieJar()
op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
op.addheaders = [("User-Agent", "diag/0.1")]

# 登录（凭据由环境变量提供；服务端只认 web 会话 cookie）
import os
user = os.environ.get("E2E_USER", "h523034406")
pwd = os.environ["E2E_PASS"]
# fnOS 登录接口探测：常见为 /api/v1/login 或 /api/user/login（404 时打印出来逐个试）
for ep, payload in [
    ("/api/v1/login", {"username": user, "password": pwd}),
    ("/api/user/login", {"userName": user, "password": pwd}),
    ("/api/v1/user/login", {"username": user, "password": pwd}),
]:
    try:
        req = urllib.request.Request(BASE + ep, data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json"})
        r = op.open(req, timeout=15)
        print("login", ep, r.status, r.read()[:80])
        break
    except Exception as e:
        print("login", ep, "fail:", str(e)[:60])

def timed(label, url, rng=None):
    h = {"X-Trim-Userid": "1000", "X-Trim-Username": "admin"}
    if rng: h["Range"] = rng
    req = urllib.request.Request(url, headers=h)
    t0 = time.time()
    try:
        r = op.open(req, timeout=180)
        data = r.read()
        dt = time.time() - t0
        kb = len(data) / 1024
        print(f"{label:26s} {dt:6.2f}s {kb:9.0f}KB {kb/max(dt,0.001):8.0f}KB/s  {r.status}")
    except Exception as e:
        print(f"{label:26s} FAIL {str(e)[:80]}")

timed("page html", BASE + "/app/photocraft/")
timed("wasm part-aa (20M)", BASE + "/app/photocraft/app/photocraft-web-546203b0e836c332.part-aa")
timed("wasm part-ab (14M)", BASE + "/app/photocraft/app/photocraft-web-546203b0e836c332.part-ab")
timed("psd 8M range", BASE + "/app/photocraft/nas/read?path=" + urllib.parse.quote("/vol1/1000/Photos/45.psd"), rng="bytes=0-8388607")
timed("psd full 93M", BASE + "/app/photocraft/nas/read?path=" + urllib.parse.quote("/vol1/1000/Photos/45.psd"))
