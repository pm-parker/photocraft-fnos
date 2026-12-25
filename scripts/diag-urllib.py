#!/usr/bin/env python3
"""urllib 0KB 排查：打 bytes 数与 content-length。"""
import urllib.request
r = urllib.request.urlopen("http://127.0.0.1:5666/app/photocraft/", timeout=30)
body = r.read()
print("status", r.status, "len", len(body), "head", body[:60])
r2 = urllib.request.urlopen("http://127.0.0.1:5666/app/photocraft/app/parts.txt", timeout=30)
b2 = r2.read()
print("parts.txt len", len(b2), "head", b2[:80])
