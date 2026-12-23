#!/usr/bin/env python3
"""端到端 spike：stdio serve 打开 PSD，测量 open / inspect / render / edit 耗时。
用法：pc-spike-serve.py <psd-path> [cli-binary]
"""
import json
import subprocess
import sys
import threading
import time

psd = sys.argv[1]
cli = sys.argv[2] if len(sys.argv) > 2 else "/tmp/photocraft-cli"
read_root = psd.rsplit("/", 1)[0]
out_root = "/tmp/pc-spike-out"

p = subprocess.Popen(
    [cli, "serve", "--no-gpu", "--automation-read-root", read_root, "--automation-write-root", out_root],
    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1,
)
assert p.stdin is not None and p.stdout is not None and p.stderr is not None
stdin, stdout = p.stdin, p.stdout
stderr_lines = []


def _drain_stderr():
    assert p.stderr is not None
    for line in p.stderr:
        stderr_lines.append(line)


threading.Thread(target=_drain_stderr, daemon=True).start()


def call(i, method, params=None):
    req = {"id": i, "method": method}
    if params is not None:
        req["params"] = params
    t0 = time.time()
    stdin.write(json.dumps(req) + "\n")
    stdin.flush()
    line = stdout.readline()
    dt = time.time() - t0
    if not line:
        raise SystemExit("engine died: " + " | ".join(stderr_lines[-5:]))
    try:
        r = json.loads(line)
    except ValueError as exc:
        raise SystemExit("bad engine reply %r: %s" % (line[:200], exc)) from exc
    return r, dt


t_start = time.time()
r, dt = call(1, "engine.commands")
print("engine.commands: %d commands, %.0fms" % (len(r.get("result", [])), dt * 1000))
r, dt = call(2, "doc.open", {"path": psd, "approveHighMemory": True})
print("doc.open: %.0fms -> %s" % (dt * 1000, json.dumps(r)[:300]))
r, dt = call(3, "doc.inspect")
print("doc.inspect: %.0fms -> %s" % (dt * 1000, json.dumps(r)[:500]))
for ms in (512, 1024, 2048):
    r, dt = call(10 + ms, "doc.render", {"maxSide": ms})
    res = r.get("result", {})
    png = res.get("base64", "")
    err = (" ERR " + json.dumps(r.get("error"))[:200]) if "error" in r else ""
    print("doc.render maxSide=%d: %.0fms, png b64 %dKB, mime=%s%s" % (ms, dt * 1000, len(png) // 1024, res.get("mime"), err))
r, dt = call(30, "engine.execute", {"command": "image.adjustments.invert"})
print("execute invert: %.0fms -> %s" % (dt * 1000, json.dumps(r)[:200]))
r, dt = call(31, "doc.render", {"maxSide": 1024})
print("doc.render after edit: %.0fms, png b64 %dKB" % (dt * 1000, len(r.get("result", {}).get("base64", "")) // 1024))
# 笔触类命令延迟
for cmd, params in (("edit.undo", None), ("edit.redo", None)):
    try:
        r, dt = call(41, cmd, params)
        print("%s: %.0fms -> %s" % (cmd, dt * 1000, json.dumps(r)[:120]))
    except Exception as e:
        print(cmd, "failed", e)
r, dt = call(40, "session.list")
print("session.list: %.0fms -> %s" % (dt * 1000, json.dumps(r)[:300]))
print("total: %.1fs" % (time.time() - t_start))
stdin.close()
try:
    p.wait(timeout=10)
except Exception:
    p.kill()
print("engine exit", p.returncode, "| stderr tail:", " | ".join(stderr_lines[-3:]))
