#!/usr/bin/env python3
"""NAS 引擎会话管理：每个登录用户一个 `photocraft-cli serve` 子进程（stdio JSON-lines）。

方案 B 的核心。上游 `photocraft-cli serve` 内置完整 headless 引擎（1040 条命令、
文档级方法 doc.open/render/inspect/save），这里只做进程生命周期 + 路径沙箱 + 串行化。

设计约束（实测 fnOS 1.2.1202 / photocraft-cli 0.24.6）：
  - serve 读 stdin 一行一个 JSON 请求，写 stdout 一行一个 JSON 回复；stderr 为诊断
  - `--automation-read-root/--automation-write-root` 是引擎自身的路径沙箱：
    每次打开/保存把**该文件所在目录**授权给引擎（最小权限），并在我们这层先做 fnOS ACL
  - `doc.render` 的 PNG 上限 5 MiB / 最长边 2048；视口用 1024~1536 预览
  - 编辑类命令（edit.undo / filter.* / layer.*）走 engine.execute，文档级走 doc.*
  - 一个 session 的命令必须串行（单管道）；不同用户各自独立进程，天然隔离
"""
import json
import os
import subprocess
import threading
import time

CLI_PATH = os.environ.get("PC_ENGINE_CLI") or os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "bin", "photocraft-cli"
)
IDLE_SECONDS = int(os.environ.get("PC_ENGINE_IDLE_SECONDS", "900"))
MAX_SESSIONS = int(os.environ.get("PC_ENGINE_MAX_SESSIONS", "8"))
RENDER_MAX_SIDE = 1536  # 上限 2048；1536 的 PNG 约 1.3MB，LAN 往返 < 100ms
REQUEST_TIMEOUT = 60.0  # 大 PSD 打开/导出可能数秒；超时视为引擎卡死


class EngineError(Exception):
    def __init__(self, code, message, data=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


class Session:
    """一个用户的引擎子进程。所有 call() 串行（锁），stdout 只由持锁方读取。"""

    def __init__(self, uid, log):
        self.uid = uid
        self._log = log
        self.lock = threading.Lock()
        self.last_used = time.time()
        self.proc = None
        self.stdin = None
        self.stdout = None
        self.stderr_tail = []
        self.roots = set()  # 已授权给引擎的目录（read+write 同集）

    # ---- 生命周期 ----
    def _spawn(self, root=None):
        """启动 serve 子进程。root=None 时不授权任何目录（仅用于探测/命令列表）。"""
        args = [CLI_PATH, "serve", "--no-gpu"]
        if root:
            args += ["--automation-read-root", root, "--automation-write-root", root]
        proc = subprocess.Popen(
            args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, bufsize=1,
        )
        self.proc = proc
        self.stdin = proc.stdin
        self.stdout = proc.stdout
        threading.Thread(target=self._drain_stderr, args=(proc,), daemon=True).start()
        self._log("engine_start uid=%s pid=%s root=%s" % (self.uid, proc.pid, root))

    def _ensure(self):
        if self.proc is not None and self.proc.poll() is None:
            return
        if self.proc is not None:
            self._reap_locked()
        self._spawn(root=next(iter(self.roots), None))

    def _drain_stderr(self, proc):
        if proc.stderr is None:
            return
        for line in proc.stderr:
            line = line.rstrip()
            self.stderr_tail.append(line)
            if len(self.stderr_tail) > 40:
                del self.stderr_tail[0]
            self._log("engine_stderr uid=%s %s" % (self.uid, line[:200]))

    def _reap_locked(self):
        proc = self.proc
        self.proc = None
        self.stdin = None
        self.stdout = None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
            proc.wait(timeout=3)
        except Exception:  # noqa: BLE001 — 超时强杀，诊断通道不能抛
            proc.kill()
        self._log("engine_stop uid=%s pid=%s rc=%s" % (self.uid, proc.pid, proc.returncode))

    def alive(self):
        return self.proc is not None and self.proc.poll() is None

    def idle(self):
        return not self.alive() or (time.time() - self.last_used) > IDLE_SECONDS

    def shutdown(self):
        with self.lock:
            self._reap_locked()

    # ---- 路径授权 ----
    def grant_root(self, path):
        """把文件所在目录授权给引擎（最小权限）。

        serve 的 root 不能运行时追加，所以目录变化时重启子进程；已打开的文档随之丢失——
        这与交互式编辑器“一次编辑一个文档”一致，前端切换文件时本就会重开。
        """
        root = os.path.dirname(path)
        if not root or root == "/":
            raise EngineError("forbidden", "refusing to grant filesystem root")
        if root == next(iter(self.roots), None) and self.alive():
            return
        self._reap_locked()
        self.roots = {root}
        self._spawn(root=root)

    # ---- 调用 ----
    def call(self, method, params=None, timeout=REQUEST_TIMEOUT):
        """串行调用；返回 result；引擎错误抛 EngineError。"""
        import queue

        with self.lock:
            self.last_used = time.time()
            self._ensure()
            stdin, stdout = self.stdin, self.stdout
            if stdin is None or stdout is None:
                raise EngineError("engine_gone", "engine not running")
            req = {"id": int(time.time() * 1000) % 1000000, "method": method}
            if params is not None:
                req["params"] = params
            try:
                stdin.write(json.dumps(req) + "\n")
                stdin.flush()
                self._log("engine_trace call %s sent id=%s" % (method, req["id"]))
            except (BrokenPipeError, OSError) as exc:
                self._reap_locked()
                raise EngineError("engine_gone", "engine pipe closed: %s" % exc) from exc
            # 读一行回复：阻塞读无法超时，所以用后台线程 + Queue 实现超时
            q = queue.Queue(maxsize=1)

            def _read():
                try:
                    q.put(stdout.readline())
                except Exception as exc:  # noqa: BLE001 — 交由调用方判定
                    q.put(exc)

            threading.Thread(target=_read, daemon=True).start()
            try:
                line = q.get(timeout=timeout)
            except queue.Empty:
                self._reap_locked()
                raise EngineError("engine_timeout", "%s timed out after %.0fs" % (method, timeout)) from None
            if isinstance(line, Exception):
                self._reap_locked()
                raise EngineError("engine_gone", "engine stdout closed: %s" % line) from line
            if not line:
                tail = " | ".join(self.stderr_tail[-3:])
                self._reap_locked()
                raise EngineError("engine_gone", "engine exited: %s" % tail)
            try:
                reply = json.loads(line)
                self._log("engine_trace call %s ok id=%s" % (method, req["id"]))
            except ValueError as exc:
                raise EngineError("bad_reply", "non-JSON engine reply: %r" % line[:120]) from exc
            if "error" in reply:
                err = reply["error"]
                if isinstance(err, dict):
                    raise EngineError(str(err.get("code") or "engine"), str(err.get("message") or err), err)
                raise EngineError("engine", str(err))
            return reply.get("result")


class EnginePool:
    """uid -> Session。超过 MAX_SESSIONS 时回收最空闲的（LRU）。"""

    def __init__(self, log=None):
        self.sessions = {}
        self.lock = threading.Lock()
        self._log = log or (lambda _msg: None)

    def get(self, uid):
        with self.lock:
            s = self.sessions.get(uid)
            if s is None:
                if len(self.sessions) >= MAX_SESSIONS:
                    self._evict_locked()
                s = Session(uid, self._log)
                self.sessions[uid] = s
            return s

    def _evict_locked(self):
        victim = None
        for s in self.sessions.values():
            if not s.alive():
                victim = s
                break
            if victim is None or s.last_used < victim.last_used:
                victim = s
        if victim is None:
            return
        self.sessions.pop(victim.uid, None)
        threading.Thread(target=victim.shutdown, daemon=True).start()

    def sweep(self):
        """定时调用：回收空闲超时的 session（关进程在锁外做，避免阻塞其他用户）。"""
        with self.lock:
            stale = [s for s in self.sessions.values() if s.idle()]
            for s in stale:
                self.sessions.pop(s.uid, None)
        for s in stale:
            self._log("engine_idle_reap uid=%s" % s.uid)
            s.shutdown()

    def shutdown_all(self):
        with self.lock:
            items = list(self.sessions.values())
            self.sessions.clear()
        for s in items:
            s.shutdown()
