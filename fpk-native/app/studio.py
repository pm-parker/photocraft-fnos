#!/usr/bin/env python3
"""Studio WebSocket 协议：浏览器壳 ⇄ NAS 引擎。

消息（客户端 → 服务端，JSON 文本帧）：
  {"t":"open","path":"/vol1/.../x.psd"}        打开 NAS 文件（ACL 校验 → 引擎 doc.open → 推 inspect + render）
  {"t":"exec","cmd":"edit.undo","params":{}}   引擎命令（engine.execute）
  {"t":"render","maxSide":1024}                请求视口渲染（服务端回二进制帧 PNG）
  {"t":"inspect"}                              请求文档状态（层树/undo 栈）
  {"t":"save","path":"/vol1/.../out.png"}      导出写回 NAS（ACL 校验 → doc.save）
  {"t":"close"}                                关闭文档
  "ping"                                       → "pong"

消息（服务端 → 客户端）：
  文本帧 {"t":"ready"}                         握手完成（含 uid/displayName）
  文本帧 {"t":"doc","inspect":{...}}           文档状态（open/exec 后自动推）
  文本帧 {"t":"frame","seq":N,"w":W,"h":H,"rev":R} + 紧随的**二进制帧**（PNG 原字节）
  文本帧 {"t":"ok","ref":id,"result":...}      调用成功
  文本帧 {"t":"err","ref":id,"code","message"} 调用失败
  文本帧 {"t":"saved","path","displayPath","size"}
"""
import base64
import json
import os
import threading
import time

import engine as eng

RENDER_MAX_SIDE = eng.RENDER_MAX_SIDE

# 延迟绑定：server.py 模块级会启动 HTTP 服务，不能在 import 期引用；由 server 在首次需要时注入
_pool = None


def bind_pool(pool):
    global _pool
    _pool = pool


def get_pool():
    if _pool is None:
        raise RuntimeError("engine pool not bound (server must call studio.bind_pool)")
    return _pool


def _srv():
    """延迟导入 server：server.py 模块级读环境变量，且它自己延迟 import studio（避免循环导入）。"""
    import server

    return server


class StudioSession:
    """一条 WS 连接对应一个用户的编辑会话。引擎调用在**工作线程**执行（可能数秒），
    结果经 tx 队列回传；工作线程串行（一条连接同时只跑一个引擎调用）。"""

    def __init__(self, uid, tx, log):
        self.uid = uid
        self.tx = tx
        self._log = log
        self.pool = get_pool()
        self.session = self.pool.get(uid)
        self.seq = 0
        self.pending = threading.Lock()  # 串行化引擎调用
        self.closed = False
        self.doc_open = False

    def send_json(self, obj):
        if self.closed:
            return
        self.tx.put_text(json.dumps(obj, ensure_ascii=False))

    def send_frame(self, png, rev):
        if self.closed:
            return
        self.seq += 1
        # 宽高从 PNG IHDR 读（字节 16..24），避免再解码一次
        w = h = 0
        if len(png) > 24 and png[:8] == b"\x89PNG\r\n\x1a\n":
            w = int.from_bytes(png[16:20], "big")
            h = int.from_bytes(png[20:24], "big")
        self.send_json({"t": "frame", "seq": self.seq, "w": w, "h": h, "rev": rev, "bytes": len(png)})
        self.tx.put_frame(0x2, png)

    def fail(self, ref, exc):
        code = getattr(exc, "code", "error")
        msg = getattr(exc, "message", str(exc))
        self.send_json({"t": "err", "ref": ref, "code": code, "message": msg})

    # ---- 工作线程入口 ----
    def handle(self, msg):
        """在调用方线程执行（reader 线程）；阻塞引擎调用放到工作线程。"""
        t = msg.get("t")
        ref = msg.get("ref")
        if t == "ping":
            self.tx.put_text("pong")
            return
        if t in ("open", "exec", "render", "inspect", "save", "close"):
            self._log("studio_trace handle t=%s ref=%r pending_locked=%s" % (t, ref, self.pending.locked()))
            threading.Thread(target=self._work, args=(t, ref, msg), daemon=True).start()
            return
        self.send_json({"t": "err", "ref": ref, "code": "bad_type", "message": "unknown message type %r" % t})

    def _work(self, t, ref, msg):
        if not self.pending.acquire(blocking=False):
            self.send_json({"t": "err", "ref": ref, "code": "busy", "message": "previous operation still running"})
            return
        try:
            if self.closed:
                return
            getattr(self, "_" + t)(ref, msg)
        except eng.EngineError as exc:
            self.fail(ref, exc)
        except _srv().TrimApiError as exc:
            self.send_json({"t": "err", "ref": ref, "code": "fnos_api", "message": str(exc)})
        except Exception as exc:  # noqa: BLE001 — 单条消息失败不能杀会话
            self._log("studio_error uid=%s t=%s %r" % (self.uid, t, exc))
            self.send_json({"t": "err", "ref": ref, "code": "internal", "message": "%s: %s" % (type(exc).__name__, exc)})
        finally:
            self.pending.release()

    # ---- 各消息类型 ----
    def _open(self, ref, msg):
        path = _srv().sanitize_nas_path(msg.get("path"))
        if not path:
            raise eng.EngineError("bad_path", "path must be an absolute NAS path")
        real = os.path.realpath(path)
        if _srv().is_forbidden_path(real) or not os.path.isfile(real):
            raise eng.EngineError("not_found", "file not found")
        readable, _w = _srv().check_user_acl(self.uid, real)
        if not readable:
            raise eng.EngineError("forbidden", "no permission to read this file")
        t0 = time.time()
        self.session.grant_root(real)
        res = self.session.call("doc.open", {"path": real, "approveHighMemory": True})
        self.doc_open = True
        open_ms = int((time.time() - t0) * 1000)
        self._log("studio_open uid=%s path=%s %dms" % (self.uid, real, open_ms))
        self.send_json({"t": "ok", "ref": ref, "result": res, "openMs": open_ms, "path": real,
                        "displayPath": _srv().convert_display_path(real) or real})
        self._push_doc()
        self._render_now()

    def _exec(self, ref, msg):
        if not self.doc_open:
            raise eng.EngineError("no_document", "open a document first")
        cmd = msg.get("cmd")
        if not isinstance(cmd, str) or not cmd:
            raise eng.EngineError("bad_cmd", "cmd required")
        params = msg.get("params") or {}
        res = self.session.call("engine.execute", {"command": cmd, "params": params})
        self.send_json({"t": "ok", "ref": ref, "result": res})
        # 有文档变化的命令：推状态 + 重渲染。undo/redo/选层这类也需要；无变化时前端收到相同 rev 可忽略
        self._push_doc()
        if msg.get("render", True):
            self._render_now()

    def _render(self, ref, msg):
        if not self.doc_open:
            raise eng.EngineError("no_document", "open a document first")
        self._render_now(ref=ref)

    def _render_now(self, ref=None):
        res = self.session.call("doc.render", {"maxSide": RENDER_MAX_SIDE})
        png = base64.b64decode(res["base64"]) if res.get("base64") else b""
        rev = self._last_rev
        self.send_frame(png, rev)
        if ref is not None:
            self.send_json({"t": "ok", "ref": ref, "result": {"seq": self.seq, "rev": rev}})

    _last_rev = -1

    def _push_doc(self):
        self._log("studio_trace _push_doc enter")
        ins = self.session.call("doc.inspect")
        self._log("studio_trace _push_doc inspect_ok rev=%s" % ins.get("revision"))
        self._last_rev = ins.get("revision", -1)
        self.send_json({"t": "doc", "inspect": ins})
        self._log("studio_trace _push_doc sent")

    def _inspect(self, ref, msg):
        if not self.doc_open:
            raise eng.EngineError("no_document", "open a document first")
        ins = self.session.call("doc.inspect")
        self._last_rev = ins.get("revision", -1)
        self.send_json({"t": "ok", "ref": ref, "result": ins})

    def _save(self, ref, msg):
        if not self.doc_open:
            raise eng.EngineError("no_document", "open a document first")
        path = _srv().sanitize_nas_path(msg.get("path"))
        if not path:
            raise eng.EngineError("bad_path", "path must be an absolute NAS path")
        real = os.path.realpath(path)
        if _srv().is_forbidden_path(real):
            raise eng.EngineError("forbidden", "forbidden location")
        parent = os.path.dirname(real)
        if not os.path.isdir(parent):
            raise eng.EngineError("not_found", "destination directory not found")
        # 写权限裁决 = OS 真实写探针（引擎以 photocraft 用户跑，OS 能力即真权限）。
        # 不再用 trim ACL 否决写：实测 fnOS checkUserACL 对 /vol1 授权空间外的路径不可靠
        # （/tmp 返回 writable:true 但 /tmp 下 photocraft 自有目录返回 false，与 OS 矛盾）。
        # 授权边界已由 sanitize + is_forbidden_path + 引擎 roots 沙箱保证。
        probe = os.path.join(parent, ".pc-wprobe-%d" % time.time_ns())
        try:
            with open(probe, "w") as fh:
                fh.write("")
            os.unlink(probe)
        except OSError:
            raise eng.EngineError("forbidden", "no permission to write here")
        if os.path.exists(real):
            raise eng.EngineError("exists", "file already exists", {"path": real})
        # 引擎 root 必须覆盖目标目录；若与当前文档目录不同则切换 root（会重开引擎 → 文档丢失）
        # 所以先导出到当前 root 内的临时文件，再移动到目标（跨目录保存不丢编辑状态）
        cur_root = next(iter(self.session.roots), None)
        tmp_name = ".pc-studio-%d%s" % (int(time.time() * 1000), os.path.splitext(real)[1] or ".png")
        tmp_path = os.path.join(cur_root or "/tmp", tmp_name) if cur_root else os.path.join("/tmp", tmp_name)
        res = self.session.call("doc.save", {"path": tmp_path})
        if not os.path.exists(tmp_path):
            raise eng.EngineError("save_failed", "engine reported success but file missing")
        try:
            os.replace(tmp_path, real)
        except OSError as exc:
            # 跨存储空间移动会 EXDEV：退化成复制+删除
            import shutil
            try:
                shutil.copyfile(tmp_path, real)
                os.unlink(tmp_path)
            except OSError as exc2:
                raise eng.EngineError("save_failed", str(exc2)) from exc2
            _ = exc
        size = os.path.getsize(real)
        self.send_json({"t": "saved", "ref": ref, "path": real, "size": size,
                        "displayPath": _srv().convert_display_path(real) or real, "result": res})
        self._push_doc()

    def _close(self, ref, msg):
        if self.doc_open:
            self.session.call("doc.close")
            self.doc_open = False
        self.send_json({"t": "ok", "ref": ref, "result": None})
        self.send_json({"t": "doc", "inspect": None})

    def shutdown(self):
        self.closed = True


def handle_ws_connection(handler, uid, tx, log):
    """由 server.Handler._handle_ws 在握手后调用；阻塞直到连接关闭。"""
    import ws as wsmod

    sess = StudioSession(uid, tx, log)
    user = handler._get_gateway_user()
    tx.put_text(json.dumps({"t": "ready", "uid": uid,
                            "displayName": user.get("username") or user.get("name") or str(uid)}))
    reader_exc = []

    def reader():
        try:
            handler.connection.settimeout(None)
            while True:
                op, data = wsmod.read_message(handler.rfile)
                if op == wsmod.OP_CLOSE:
                    tx.put(wsmod.encode_close(1000))
                    tx.close(graceful=True)
                    break
                if op == wsmod.OP_TEXT:
                    raw = data.decode("utf-8", "replace")
                    if raw.strip() == "ping":
                        tx.put_text("pong")
                        continue
                    try:
                        msg = json.loads(raw)
                    except ValueError:
                        tx.put_text(json.dumps({"t": "err", "ref": None, "code": "bad_json", "message": "invalid JSON"}))
                        continue
                    if not isinstance(msg, dict):
                        if isinstance(msg, str) and msg.strip() == "ping":
                            tx.put_text("pong")  # 兼容客户端 json.dumps("ping") 的写法
                        else:
                            tx.put_text(json.dumps({"t": "err", "ref": None, "code": "bad_msg", "message": "expected JSON object"}))
                        continue
                    sess.handle(msg)
                elif op == wsmod.OP_PING:
                    tx.put_frame(wsmod.OP_PONG, data)
                # 客户端二进制帧忽略（壳不上传像素；文件直接从 NAS 读）
        except Exception as exc:  # noqa: BLE001
            reader_exc.append(exc)
        finally:
            tx.close()

    threading.Thread(target=reader, daemon=True).start()
    last_ping = time.time()
    try:
        while True:
            if not tx.flush_once(timeout=1.0):
                break
            if tx.closed:
                break
            if time.time() - last_ping > 15:
                tx.put_frame(wsmod.OP_PING, b"")
                last_ping = time.time()
    finally:
        sess.shutdown()
        tx.close()
        if reader_exc:
            log("studio_ws_reader_end uid=%s %r" % (uid, reader_exc[0]))
