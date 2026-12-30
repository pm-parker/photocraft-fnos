#!/usr/bin/env python3
"""PhotoCraft fnOS Native 版：统一网关静态服务器。

监听 gatewaySocket 声明的 Unix Socket，把网关前缀下的请求映射到上游
photocraft-web 静态站。响应头规则逐条对齐 nginx 版（fpk/app/nginx/nginx.conf），
那是针对分片 wasm 的核心资产：
  - *.part-*：原样字节流，绝不加 Content-Encoding（页面用 DecompressionStream 自解压），
    immutable 一年缓存（文件名带内容 hash）
  - index.html / app/photocraft-web.js / app/parts.txt：no-cache（跨版本同名，必须 revalidate）
  - *.wasm / *.js：application/wasm / text/javascript，immutable
  - 缺失资源一律 404，绝不 fallback 到 index.html（HOSTING.md 要求，SPA fallback 会掩盖上传残缺）
"""
import os
import sys
import time
import json
import stat
import gzip
import secrets
import threading
from http.server import SimpleHTTPRequestHandler
from socketserver import ThreadingMixIn, UnixStreamServer
from http.client import HTTPConnection
from urllib.parse import parse_qs, urlsplit, quote
import re
import socket

PREFIX = os.environ.get("GATEWAY_PREFIX", "/app/photocraft").rstrip("/")
WWW_DIR = os.environ["WWW_DIR"]
SOCKET_PATH = os.environ["SOCKET_PATH"]
APP_NAME = "photocraft"
# fnOS 开放 API 后端通道（docs: api/calling）：系统在调用 cmd/main 时注入 TRIM_API_TOKEN，
# 应用服务端通过此 Unix Socket 调 POST /api/v1/trimapp。token 可能随重装/重注册更新，
# 每次调用时从环境变量现读，绝不持久化或下发给前端。
TRIM_API_SOCKET = os.environ.get(
    "TRIM_API_SOCKET", "/var/run/trim_open_gateway_apiscope.socket"
)
def _parse_int_env(name, default):
    raw = os.environ.get(name, "")
    if not raw:
        return default
    try:
        val = int(raw)
        return val if val > 0 else default
    except ValueError:
        return default


# 单次 NAS 文件读取/保存上限：PhotoCraft 是交互式编辑器，正常照片/PSD 远小于此值；
# 防止误选超大文件把进程内存或磁盘打爆。
MAX_FILE_BYTES = _parse_int_env("PC_MAX_FILE_BYTES", 512 * 1024 * 1024)
# NAS 加速分片：默认 8 MiB/片，浏览器 6 路并发；单片上限 64 MiB（防滥用）
PART_SIZE = _parse_int_env("PC_PART_SIZE", 8 * 1024 * 1024)
# 分片 gzip 后体积不低于原 92% 就直接发原字节（PSD 内部已 ZIP/RLE 压缩时不白烧 NAS CPU）
GZIP_MIN_GAIN = 0.92

# 前端遥测落盘位置：默认写应用目录（应用用户可写），可用 PC_DEBUG_LOG 覆盖。
DEBUG_LOG = os.environ.get("PC_DEBUG_LOG") or os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "debug.log"
)
_DEBUG_LOG_MAX = 512 * 1024

# 动态授权边界：用户在 fnOS 系统授权页显式允许过的目录/文件（0.30.0）。
# 背景：fnOS 1.2.1202 的 trim.file.listVolumeRoots 不存在（200005），grant_roots()
# 永远回退到 /vol1/<uid> 兒底 —— 共享空间/其他卷上的目录无论用户怎么授权，
# path_in_grant_roots 一律 False，授权后重试仍 403（授权动作只改 fnOS 授权记录，
# 不会让 listVolumeRoots 起死回生）。修复：授权成功后前端 POST /api/nas/grant，
# 服务端验证（网关身份 + 路径合法 + 登录用户 OS 可读）后把路径持久化进本集合，
# 边界判定把它当作额外授权根。fail-closed 语义不变：只有显式授权过的路径才入集合。
GRANTS_PATH = os.environ.get("PC_GRANTS_PATH") or os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "authorized_paths.json"
)
_DYNAMIC_GRANTS: set = set()
_DYNAMIC_GRANTS_LOADED = False
# 数据卷前缀：生产固定 /vol1/（fnOS 存储池）；本地回归（PC_TEST_ACL_ROOTS 存在）允许用
# PC_TEST_VOLUME_PREFIX 换成 /tmp/ 等，让 grant 链路能在开发机上端到端测试。
if os.environ.get("PC_TEST_ACL_ROOTS"):
    _VOL_PREFIX = os.environ.get("PC_TEST_VOLUME_PREFIX", "/tmp/")
else:
    _VOL_PREFIX = "/vol1/"
_DYNAMIC_GRANTS_MAX = 512


def _debug_log(line):
    """追加一行遥测；失败静默（诊断通道绝不能影响主功能）。超过 512KB 轮转为 .1。"""
    try:
        if os.path.exists(DEBUG_LOG) and os.path.getsize(DEBUG_LOG) > _DEBUG_LOG_MAX:
            os.replace(DEBUG_LOG, DEBUG_LOG + ".1")
        with open(DEBUG_LOG, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass
import engine as eng

# NAS 引擎池（方案 B）：每 uid 一个 photocraft-cli serve 子进程，懒启动 + 空闲回收。
# 引擎二进制随 fpk 打包在 app/bin/；缺失时 studio 端点返回 503 而不是拖垮静态站。
engine_pool = eng.EnginePool(log=_debug_log)


def _engine_sweep_loop():
    while True:
        time.sleep(60)
        try:
            engine_pool.sweep()
        except Exception as exc:  # noqa: BLE001 — 维护线程永不退出
            _debug_log("engine_sweep_error %r" % (exc,))


threading.Thread(target=_engine_sweep_loop, daemon=True).start()

FORBIDDEN_PREFIXES = (
    "/proc",
    "/sys",
    "/dev",
    "/etc",
    "/boot",
    "/root",
    "/var/run",
    "/run",
    # macOS 开发机：/etc、/var 等是 /private/* 的符号链接，realpath 后落在 /private/ 下；
    # 不加这两条，本地门禁 test-server-local.sh 的「禁系统路径」用例会误判（fnOS 无 /private，线上无影响）。
    "/private/etc",
    "/private/var/run",
)

NO_CACHE = (
    "/index.html",
    "/auth-callback.html",
    "/app/photocraft-web.js",
    "/app/parts.txt",
    "/app/chunks.json",
)
IMMUTABLE = "public, max-age=31536000, immutable"
# 极速加载分片（app/chunks/pc-<sha>-NN.part）：独立 gzip 字节块，前端用 DecompressionStream("gzip")
# 自行解压。**绝不能**加 Content-Encoding：
#   - HTTP 局域网下 Chrome 不宣告 Accept-Encoding: br，强塞 br 会被网络栈直接抛 Failed to fetch（实测）；
#   - 加 gzip 则浏览器透明解码，前端拿到的就不是 gzip 字节，DecompressionStream 会报错；
#   - 原样 octet-stream 与上游 *.part-* 同一原理，彻底免疫网关/代理/协议差异。
# 文件名带 wasm 内容 hash，版本变更即换名，可 immutable 一年。
TURBO_PART_RE = re.compile(r"^/app/chunks/pc-[0-9a-f]{16}-\d{2}\.part$")


class Handler(SimpleHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def __init__(self, *a, **kw):
        super().__init__(*a, directory=WWW_DIR, **kw)

    # ---- 路径：必须带网关前缀，剥前缀后防穿越 ----
    def translate_path(self, path):
        path = path.split("?", 1)[0].split("#", 1)[0]
        if path.startswith(PREFIX):
            path = path[len(PREFIX):] or "/"
        else:
            # 网关只会把前缀下的请求转过来；万一漏网（如 /app/snippets/...），
            # 绝不能当作相对路径去 www/ 里找——那会把错误路径“救活”成 200
            return os.path.join(WWW_DIR, "__no_prefix__")
        if path.endswith("/"):
            path += "index.html"
        rel = os.path.normpath(path.lstrip("/"))
        # 穿越一律映射到不存在的路径 → 404（不能返回 index.html：既泄露存在性又会被缓存）
        if rel.startswith(".."):
            rel = "__blocked__"
        return os.path.join(WWW_DIR, rel)

    # ---- 入口规范化 + NAS 文件 API 路由 ----
    def do_GET(self):
        parsed = urlsplit(self.path)
        raw = parsed.path
        if raw == PREFIX:
            q = ("?" + parsed.query) if parsed.query else ""
            self.send_response(301)
            self.send_header("Location", PREFIX + "/" + q)
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if raw == PREFIX + "/ws":
            self._handle_ws(parse_qs(parsed.query))
            return
        if raw == PREFIX + "/studio/ws":
            self._handle_ws(parse_qs(parsed.query), studio=True)
            return
        if raw == PREFIX + "/studio":
            q = ("?" + parsed.query) if parsed.query else ""
            self.send_response(302)
            self.send_header("Location", PREFIX + "/studio/" + q)
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if raw in (PREFIX + "/studio/", PREFIX + "/studio/index.html"):
            self._serve_app_file("studio.html")
            return
        if raw == PREFIX + "/studio/engine-meta/commands.json":
            self._serve_app_file(os.path.join("engine-meta", "commands.json"))
            return
        if raw.startswith(PREFIX + "/api/nas/"):
            self._handle_nas_get(raw[len(PREFIX):], parse_qs(parsed.query))
            return
        # 原版 UI（patched wasm）的 fnOS 桥端点：读/stat/list/pick（写走 POST）。
        if raw == PREFIX + "/me":
            user = self._get_gateway_user()
            self._send_json(200, {"ok": True, **user})
            return
        if raw == PREFIX + "/nas/stat":
            self._nas_stat(parse_qs(parsed.query))
            return
        if raw == PREFIX + "/nas/read":
            self._nas_read(parse_qs(parsed.query))
            return
        if raw == PREFIX + "/nas/list":
            self._nas_list(parse_qs(parsed.query))
            return
        if raw == PREFIX + "/nas/pick":
            self._nas_pick(parse_qs(parsed.query))
            return
        super().do_GET()

    def do_POST(self):
        parsed = urlsplit(self.path)
        raw = parsed.path
        if raw.startswith(PREFIX + "/api/nas/"):
            self._handle_nas_post(raw[len(PREFIX):], parse_qs(parsed.query))
            return
        if raw == PREFIX + "/nas/write":
            self._nas_write(parse_qs(parsed.query))
            return
        self._send_json(404, {"error": "not_found"})

    def do_HEAD(self):
        raw = self.path.split("?", 1)[0].split("#", 1)[0]
        if raw == PREFIX:
            self.do_GET()
            return
        super().do_HEAD()

    def _serve_app_file(self, rel):
        """服务 app/ 目录下随 fpk 打包的文件（studio.html、engine-meta/commands.json），与 www/ 分离。
        rel 只能是代码内常量；仍做 realpath 包含性校验，防止将来改成从 URL 取参时穿越。"""
        base = os.path.dirname(os.path.abspath(__file__))
        full = os.path.realpath(os.path.join(base, rel))
        if not full.startswith(base + os.sep) or not os.path.isfile(full):
            self._send_json(404, {"error": "not_found"})
            return
        ctype = "application/json; charset=utf-8" if full.endswith(".json") else "text/html; charset=utf-8"
        try:
            with open(full, "rb") as f:
                body = f.read()
        except OSError as exc:
            self._send_json(500, {"error": "read_failed", "message": str(exc)})
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        # commands.json 随包版本变化，no-cache 走 revalidate（由网关/浏览器缓存 ETag 不适用：这里用 Last-Modified）
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    # ---- NAS 文件代理辅助方法 ----
    def _send_json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _get_gateway_user(self):
        """从统一网关注入的 Header 读取当前登录用户；绝不信任客户端传参。"""
        uid_raw = (self.headers.get("X-Trim-Userid") or "").strip()
        try:
            uid = int(uid_raw) if uid_raw else None
        except ValueError:
            uid = None
        return {
            "uid": uid,
            "username": (self.headers.get("X-Trim-Username") or "").strip(),
            "isAdmin": (self.headers.get("X-Trim-Isadmin") or "").strip().lower() == "true",
        }



    # ---------- 原版 UI 的 NAS 传输端点（fnos.rs 桥接） ----------
    # 与 /api/nas/* 的差别：这些给 patched wasm 直接用（相对路径 nas/...），
    # 语义是「以登录用户身份读写整个授权空间」，ACL 检查与 /api/nas/file 相同。

    def _acl_for(self, real_p, need_write, browse=False):
        """网关身份 + symlink 解析 + 禁区 + ACL 一步到位。
        通过返回绝对路径；失败抛 NasAclError（.status/.payload 给调用方直接回给客户端）。
        browse=True 用于目录浏览类端点（list/pick 树）：授权边界内即放行（/vol1 挂载点
        本身 checkUserACL 不可读，但其下用户空间可读——实测 fnOS 1.2.1202）。
        stat/read/write 永远走逐文件 ACL。"""
        user = self._get_gateway_user()
        if user["uid"] is None:
            raise NasAclError(401, {"error": "unauthenticated", "message": "缺少网关用户身份头"})
        norm_p = sanitize_nas_path(real_p)
        if not norm_p:
            raise NasAclError(400, {"error": "invalid_path", "message": "文件路径无效"})
        real = os.path.realpath(norm_p)
        if is_forbidden_path(real):
            raise NasAclError(403, {"error": "forbidden_path", "message": "禁止访问系统路径"})
        if browse:
            if not has_access(user["uid"], real, need_write):
                raise NasAclError(403, {"error": "acl_denied", "message": "无权访问该路径"})
            return real
        try:
            readable, writable = check_user_acl(user["uid"], real)
        except TrimApiError as exc:
            raise NasAclError(502, {"error": "trim_api_error", "code": exc.code, "message": exc.msg})
        ok = writable if need_write else readable
        if not ok:
            raise NasAclError(403, {"error": "acl_denied", "message": "无权访问该路径"})
        return real

    def _nas_grant(self, qs):
        """记录动态授权边界（0.30.0）：前端 authorizeUserFile 成功后上报授权过的路径。
        安全链：①必须真实网关身份（伪造不了 X-Trim-Userid）；②路径必须 /vol1/ 下非禁区；
        ③登录用户对目标必须有 OS 层可读权（checkUserACL 现场验证）——三道都在才入集合。
        语义：只是「记住用户已在 fnOS 系统页显式允许」这一事实，把边界从 fail-closed
        死锁中解放出来；不改变 checkUserACL 第二层的用户权限校验。"""
        user = self._get_gateway_user()
        if user["uid"] is None:
            self._send_json(401, {"error": "unauthenticated", "message": "缺少网关用户身份头"})
            return
        try:
            clen = int(self.headers.get("Content-Length", "-1"))
        except ValueError:
            clen = -1
        if clen < 0 or clen > 8192:
            self._send_json(400, {"error": "bad_body"})
            return
        try:
            obj = json.loads(self.rfile.read(clen).decode("utf-8", "replace"))
        except Exception:
            self._send_json(400, {"error": "bad_body"})
            return
        raw_p = obj.get("path") if isinstance(obj, dict) else None
        norm_p = sanitize_nas_path(str(raw_p or ""))
        if not norm_p or not norm_p.startswith(_VOL_PREFIX):
            self._send_json(400, {"error": "invalid_path", "message": "授权路径无效"})
            return
        real = os.path.realpath(norm_p)
        if is_forbidden_path(real):
            self._send_json(403, {"error": "forbidden_path", "message": "禁止访问系统路径"})
            return
        # 登录用户必须对目标确有可读权（fnOS 授权的前提是用户自己有权）。
        # 注意不能用 check_user_acl：它的第一层就是授权边界（path_in_grant_roots），
        # 而边界放宽正是本端点的目的——用它验证等于死锁（永远 403）。
        # 正确验证链：① trim.file.checkUserACL（fnOS 认为登录用户可读，
        # 未经系统授权的路径 fnOS 会拒绝）② OS 层 access（应用进程真能打开）。
        # 本地回归（无 trim socket）跳过 ①，仅靠 OS 层验证。
        if not os.environ.get("PC_TEST_ACL_ROOTS"):
            try:
                data = trim_api("trim.file.checkUserACL", {"uid": int(user["uid"]), "path": real})
            except (TrimApiError, OSError) as exc:
                self._send_json(502, {"error": "trim_api_error", "message": str(exc)})
                return
            items = data if isinstance(data, list) else data.get("result", []) if isinstance(data, dict) else []
            item = items[0] if items and isinstance(items[0], dict) else {}
            if not item.get("readable"):
                self._send_json(403, {
                    "error": "acl_denied",
                    "needAuth": True,
                    "path": norm_p,
                    "message": "授权尚未生效或当前用户无权访问该路径",
                })
                return
        # ② OS 层验证：目标必须真实存在且应用进程可读（fnOS 授权后 ACL 位已刷，这是最终事实）。
        # 不存在的路径拒绝（防止把不存在的边界提前记录；真实授权永远来自已存在的目录/文件）。
        try:
            if os.path.isdir(real):
                readable_os = os.access(real, os.R_OK)
            elif os.path.isfile(real):
                readable_os = os.access(real, os.R_OK)
            else:
                readable_os = False
        except OSError:
            readable_os = False
        if not readable_os:
            self._send_json(403, {
                "error": "acl_denied",
                "needAuth": True,
                "path": norm_p,
                "message": "目录不存在或应用无权读取",
            })
            return
        ok = add_dynamic_grant(real)
        _debug_log(json.dumps({"ts": round(time.time(), 3), "uid": user["uid"],
                               "stage": "grant_added", "path": real, "persisted": ok},
                              ensure_ascii=False))
        self._send_json(200, {"ok": True, "path": real, "persisted": ok})

    def _nas_stat(self, qs):
        try:
            real = self._acl_for((qs.get("path") or [""])[0], need_write=False)
        except NasAclError as exc:
            self._send_json(exc.status, exc.payload)
            return
        try:
            st = os.stat(real)
        except FileNotFoundError:
            self._send_json(404, {"error": "not_found"})
            return
        except OSError as exc:
            self._send_json(502, {"error": "io_error", "message": str(exc)})
            return
        self._send_json(200, {"ok": True, "len": st.st_size, "mtime": st.st_mtime})

    def _nas_read(self, qs):
        try:
            real = self._acl_for((qs.get("path") or [""])[0], need_write=False)
        except NasAclError as exc:
            self._send_json(exc.status, exc.payload)
            return
        rng = self.headers.get("Range")
        try:
            f = open(real, "rb")
        except FileNotFoundError:
            self._send_json(404, {"error": "not_found"})
            return
        except OSError as exc:
            self._send_json(502, {"error": "io_error", "message": str(exc)})
            return
        with f:
            size = os.fstat(f.fileno()).st_size
            if rng and rng.startswith("bytes="):
                try:
                    a_s, b_s = rng[6:].split("-", 1)
                    a = int(a_s)
                    b = int(b_s) if b_s else size - 1
                    b = min(b, size - 1)
                    if a >= size or a > b:
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{size}")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    f.seek(a)
                    data = f.read(b - a + 1)
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {a}-{b}/{size}")
                except ValueError:
                    self._send_json(400, {"error": "bad_range"})
                    return
            else:
                data = f.read()
                self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

    _NAS_WRITE_PENDING = {}

    def _nas_write(self, qs):
        try:
            real = self._acl_for((qs.get("path") or [""])[0], need_write=True)
        except NasAclError as exc:
            self._send_json(exc.status, exc.payload)
            return
        try:
            clen = int(self.headers.get("Content-Length", "-1"))
        except ValueError:
            clen = -1
        if clen < 0 or clen > 64 * 1024 * 1024:
            self._send_json(400, {"error": "bad_body", "message": "块大小越界"})
            return
        body = self.rfile.read(clen)
        chunk = (qs.get("chunk") or ["1/1"])[0]
        try:
            cur, total = (int(x) for x in chunk.split("/"))
        except ValueError:
            self._send_json(400, {"error": "bad_chunk"})
            return
        if total < 1 or cur < 1 or cur > total or total > 4096:
            self._send_json(400, {"error": "bad_chunk"})
            return
        data = self._nas_write_accumulate(real, cur, total, body)
        if data is None:
            self._send_json(200, {"ok": True, "pending": True, "got": cur})
            return
        self._nas_write_commit(real, data)

    def _nas_write_accumulate(self, real, cur, total, body):
        """多块写入时累积缓冲；未收齐返回 None（调用方回 pending），收齐返回完整字节并清缓冲。"""
        if total == 1:
            return body
        buf = Handler._NAS_WRITE_PENDING.setdefault(real, bytearray())
        buf.extend(body)
        if cur != total:
            return None
        data = bytes(buf)
        Handler._NAS_WRITE_PENDING.pop(real, None)
        return data

    def _nas_write_commit(self, real, data):
        """先写同目录临时文件再原子替换，避免写一半被读到；失败清临时文件并回 502。"""
        tmp = real + ".photocraft-tmp"
        try:
            with open(tmp, "wb") as f:
                f.write(data)
            os.replace(tmp, real)
        except OSError as exc:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            self._send_json(502, {"error": "io_error", "message": str(exc)})
            return
        self._send_json(200, {"ok": True, "len": len(data)})

    def _nas_list(self, qs):
        """目录列表（pick 页面用）：只列目录与可打开文件，不含敏感元数据。
        browse 模式：授权边界内即放行（/vol1 边界目录本身 checkUserACL false 但子路径可读，实测）。"""
        try:
            real = self._acl_for((qs.get("dir") or [""])[0], need_write=False, browse=True)
        except NasAclError as exc:
            self._send_json(exc.status, exc.payload)
            return
        try:
            names = sorted(os.scandir(real), key=lambda e: e.name)
        except FileNotFoundError:
            self._send_json(404, {"error": "not_found"})
            return
        except PermissionError:
            # fnOS 应用授权模型：授权边界内但 OS 层被拒（目录 ACL other::--x）＝用户尚未把
            # 该目录授权给应用。回 403 needAuth 让前端走 authorizeUserFile 授权后重试
            #（502 会误导成服务端故障）。授权由前端 SDK 完成，服务端无需额外动作。
            self._send_json(403, {
                "error": "acl_denied",
                "needAuth": True,
                "path": real,
                "message": "该目录尚未授权给 PhotoCraft，请在前端完成授权后重试",
            })
            return
        except OSError as exc:
            self._send_json(502, {"error": "io_error", "message": str(exc)})
            return
        entries = []
        for e in names:
            if e.name.startswith("."):
                continue
            try:
                if e.is_dir():
                    entries.append({"name": e.name, "dir": True, "size": 0})
                elif e.is_file():
                    # pick 页自己也按扩展名过滤；这里只挡掉明显的垃圾大文件不必要，全列
                    entries.append({"name": e.name, "dir": False, "size": e.stat().st_size})
            except OSError:
                continue
        self._send_json(200, {"ok": True, "entries": entries})

    def _nas_pick(self, qs):
        """NAS 目录树选择器（同源 iframe，postMessage 回传所选绝对路径）。"""
        mode = (qs.get("mode") or ["open"])[0]
        name = (qs.get("name") or [""])[0]
        user = self._get_gateway_user()
        if user["uid"] is None:
            self._send_json(401, {"error": "unauthenticated"})
            return
        import nas_pick
        html = nas_pick.page(user["uid"], mode, name)
        data = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)



    def _handle_nas_get(self, sub_path, qs):
        user = self._get_gateway_user()
        if sub_path == "/api/nas/status":
            has_token = bool(os.environ.get("TRIM_API_TOKEN", ""))
            has_socket = os.path.exists(TRIM_API_SOCKET)
            self._send_json(200, {
                "available": bool(user["uid"] is not None and has_token and has_socket),
                "uid": user["uid"],
                "username": user["username"],
                "isAdmin": user["isAdmin"],
                "hasToken": has_token,
                "hasSocket": has_socket,
            })
            return

        if user["uid"] is None:
            self._send_json(401, {"error": "unauthenticated", "message": "缺少网关用户身份头"})
            return

        if sub_path == "/api/nas/display-path":
            raw_p = (qs.get("path") or [""])[0]
            lang = (qs.get("lang") or ["zh-CN"])[0] or "zh-CN"
            norm_p = sanitize_nas_path(raw_p)
            if not norm_p:
                self._send_json(400, {"error": "invalid_path"})
                return
            disp = convert_display_path(norm_p, lang) or os.path.basename(norm_p)
            self._send_json(200, {"path": norm_p, "displayPath": disp})
            return

        if sub_path != "/api/nas/file":
            self._send_json(404, {"error": "not_found"})
            return

        raw_p = (qs.get("path") or [""])[0]
        lang = (qs.get("lang") or ["zh-CN"])[0] or "zh-CN"
        norm_p = sanitize_nas_path(raw_p)
        if not norm_p:
            self._send_json(400, {"error": "invalid_path", "message": "文件路径无效"})
            return

        # 先解析符号链接再查 ACL，杜绝 symlink 绕过目录授权
        real_p = os.path.realpath(norm_p)
        if is_forbidden_path(real_p):
            self._send_json(403, {"error": "forbidden_path", "message": "禁止访问系统路径"})
            return

        try:
            readable, writable = check_user_acl(user["uid"], real_p)
        except TrimApiError as exc:
            self._send_json(502, {"error": "trim_api_error", "code": exc.code, "message": exc.msg})
            return
        except OSError as exc:
            self._send_json(502, {"error": "trim_api_unreachable", "message": str(exc)})
            return

        if not readable:
            self._send_json(403, {
                "error": "permission_denied",
                "needAuth": True,
                "path": norm_p,
                "message": "应用尚未获得该文件的读取授权，或当前用户无权访问",
            })
            return

        try:
            st = os.stat(real_p)
        except FileNotFoundError:
            self._send_json(404, {"error": "file_not_found", "path": norm_p})
            return
        except PermissionError:
            self._send_json(403, {
                "error": "os_permission_denied",
                "needAuth": True,
                "path": norm_p,
                "message": "系统拒绝读取该文件，请重新授权",
            })
            return

        if not stat.S_ISREG(st.st_mode):
            self._send_json(400, {"error": "not_a_file", "message": "目标不是普通文件"})
            return
        if st.st_size > MAX_FILE_BYTES:
            self._send_json(413, {
                "error": "file_too_large",
                "size": st.st_size,
                "limit": MAX_FILE_BYTES,
                "message": f"文件过大（{st.st_size // 1048576} MB），超过上限 {MAX_FILE_BYTES // 1048576} MB",
            })
            return

        disp = convert_display_path(norm_p, lang) or ""
        ctype = self.guess_type(real_p) or "application/octet-stream"

        # ---- NAS 加速：元信息 / 分片（可选 gzip）传输 ----
        if (qs.get("meta") or ["0"])[0] == "1":
            self._send_json(200, {
                "path": norm_p,
                "size": st.st_size,
                "mtime": int(st.st_mtime),
                "name": os.path.basename(norm_p),
                "displayPath": disp,
                "writable": writable,
                "contentType": ctype,
            })
            return

        part_raw = (qs.get("part") or [""])[0]
        if part_raw != "":
            self._serve_part(real_p, norm_p, st.st_size, part_raw, qs, disp, ctype, writable)
            return

        try:
            f = open(real_p, "rb")
        except PermissionError:
            self._send_json(403, {"error": "os_permission_denied", "needAuth": True, "path": norm_p})
            return
        except OSError as exc:
            self._send_json(500, {"error": "open_failed", "message": str(exc)})
            return

        try:
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(st.st_size))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-PC-Writable", "1" if writable else "0")
            self.send_header("X-PC-Filename", quote(os.path.basename(norm_p), safe=""))
            if disp:
                self.send_header("X-PC-Display-Path", quote(disp, safe=""))
            self.end_headers()
            while True:
                buf = f.read(self.CHUNK)
                if not buf:
                    break
                try:
                    self.wfile.write(buf)
                except (BrokenPipeError, ConnectionResetError):
                    break
        finally:
            f.close()

    def _serve_part(self, real_p, norm_p, size, part_raw, qs, disp, ctype, writable):
        """按 part/psize 切分读取；NAS 用空闲 CPU 做 gzip-1 压缩，浏览器自解压。

        fnOS 网关对单个大响应吞吐极低（实测 20MB/38s），分片 + 多路并发可绕过该瓶颈；
        压缩在 NAS 侧完成（浏览器零成本），已压缩的 PSD 自动回退原字节。
        """
        try:
            idx = int(part_raw)
            psize = int((qs.get("psize") or [str(PART_SIZE)])[0])
        except ValueError:
            self._send_json(400, {"error": "bad_part"})
            return
        if idx < 0 or psize <= 0 or psize > 64 * 1024 * 1024:
            self._send_json(400, {"error": "bad_part"})
            return
        start = idx * psize
        if start >= size:
            self._send_json(416, {"error": "part_out_of_range"})
            return
        end = min(start + psize, size)
        try:
            with open(real_p, "rb") as fh:
                fh.seek(start)
                data = fh.read(end - start)
        except OSError as exc:
            self._send_json(500, {"error": "read_failed", "message": str(exc)})
            return
        gz = gzip.compress(data, compresslevel=1)
        use_gz = len(gz) < len(data) * GZIP_MIN_GAIN
        body = gz if use_gz else data
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream" if use_gz else ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-PC-Gzip", "1" if use_gz else "0")
        self.send_header("X-PC-Part-Index", str(idx))
        self.send_header("X-PC-Part-Start", str(start))
        self.send_header("X-PC-Part-Len", str(len(data)))
        self.send_header("X-PC-Writable", "1" if writable else "0")
        self.send_header("X-PC-Filename", quote(os.path.basename(norm_p), safe=""))
        if disp:
            self.send_header("X-PC-Display-Path", quote(disp, safe=""))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _handle_nas_post(self, sub_path, qs):
        # 前端遥测：无浏览器环境下定位「右键打开未加载」类问题的唯一手段。
        # 只记诊断信息（阶段/状态码/目标元素），不记文件内容；单行限长，文件限 512KB 轮转。
        if sub_path == "/api/nas/debug":
            try:
                clen = int(self.headers.get("Content-Length", "-1"))
            except ValueError:
                clen = -1
            if clen < 0 or clen > 8192:
                self._send_json(400, {"error": "bad_body"})
                return
            raw_body = self.rfile.read(clen)
            try:
                obj = json.loads(raw_body.decode("utf-8", "replace"))
                if not isinstance(obj, dict):
                    obj = {"value": str(obj)[:500]}
            except Exception:
                obj = {"raw": raw_body.decode("utf-8", "replace")[:500]}
            user = self._get_gateway_user()
            line = json.dumps({
                "ts": round(time.time(), 3),
                "uid": user["uid"],
                "ua": (self.headers.get("User-Agent") or "")[:120],
                **{k: (str(v)[:400]) for k, v in list(obj.items())[:24]},
            }, ensure_ascii=False)
            _debug_log(line)
            self.send_response(204)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if sub_path == "/api/nas/grant":
            self._nas_grant(qs)
            return

        if sub_path != "/api/nas/save":
            self._send_json(404, {"error": "not_found"})
            return

        user = self._get_gateway_user()
        if user["uid"] is None:
            self._send_json(401, {"error": "unauthenticated", "message": "缺少网关用户身份头"})
            return

        raw_p = (qs.get("path") or [""])[0]
        overwrite = (qs.get("overwrite") or ["0"])[0] == "1"
        lang = (qs.get("lang") or ["zh-CN"])[0] or "zh-CN"
        norm_p = sanitize_nas_path(raw_p)
        if not norm_p:
            self._send_json(400, {"error": "invalid_path", "message": "保存路径无效"})
            return

        base = os.path.basename(norm_p)
        parent = os.path.dirname(norm_p)
        if not base or base in (".", "..") or "/" in base or not parent:
            self._send_json(400, {"error": "invalid_filename", "message": "文件名无效"})
            return

        try:
            clen = int(self.headers.get("Content-Length", "-1"))
        except ValueError:
            clen = -1
        if clen < 0:
            self._send_json(411, {"error": "length_required", "message": "缺少 Content-Length"})
            return
        if clen > MAX_FILE_BYTES:
            self._send_json(413, {
                "error": "file_too_large",
                "size": clen,
                "limit": MAX_FILE_BYTES,
                "message": f"保存内容过大（{clen // 1048576} MB），超过上限 {MAX_FILE_BYTES // 1048576} MB",
            })
            return

        # 拒绝写入符号链接，避免被诱导覆盖非目标路径
        if os.path.islink(norm_p):
            self._send_json(403, {"error": "symlink_forbidden", "message": "不支持写入符号链接"})
            return

        exists = os.path.exists(norm_p)
        if exists and not overwrite:
            self._send_json(409, {"error": "file_exists", "path": norm_p, "message": "目标文件已存在"})
            return

        real_parent = os.path.realpath(parent)
        if is_forbidden_path(real_parent) or not os.path.isdir(real_parent):
            self._send_json(400, {"error": "invalid_parent", "message": "目标目录不存在或不可访问"})
            return

        real_target = os.path.join(real_parent, base)
        if is_forbidden_path(real_target):
            self._send_json(403, {"error": "forbidden_path", "message": "禁止写入系统路径"})
            return

        # 覆盖已有文件检查文件本身 writable；新建文件检查父目录 writable
        acl_target = real_target if exists else real_parent
        try:
            _, writable = check_user_acl(user["uid"], acl_target)
        except TrimApiError as exc:
            self._send_json(502, {"error": "trim_api_error", "code": exc.code, "message": exc.msg})
            return
        except OSError as exc:
            self._send_json(502, {"error": "trim_api_unreachable", "message": str(exc)})
            return

        if not writable:
            self._send_json(403, {
                "error": "permission_denied",
                "needAuth": True,
                "path": norm_p,
                "message": "当前用户或应用没有该路径的写入权限，请重新选择目录或授权",
            })
            return

        # 优先原子写（同目录临时文件 + os.replace）；若单文件授权无父目录建文件权限且为覆盖模式，
        # 回退为缓冲校验完整后直接覆盖目标文件（避免半截写入损坏原图）。
        tmp_path = os.path.join(real_parent, f".photocraft-tmp-{secrets.token_hex(6)}")
        written = 0
        try:
            try:
                with open(tmp_path, "wb") as out:
                    written = self._stream_request_body(out, clen)
                if written != clen:
                    os.unlink(tmp_path)
                    self._send_json(400, {"error": "incomplete_body", "message": "上传数据不完整"})
                    return
                os.replace(tmp_path, real_target)
            except PermissionError:
                try:
                    if os.path.exists(tmp_path):
                        os.unlink(tmp_path)
                except OSError:
                    pass
                if not exists:
                    self._send_json(403, {
                        "error": "os_permission_denied",
                        "needAuth": True,
                        "path": norm_p,
                        "message": "目标目录无写入权限，请授权目录后再保存",
                    })
                    return
                # 单文件授权覆盖路径：先读全请求体再覆写，避免传输中断毁原文件
                buf = self.rfile.read(clen)
                if len(buf) != clen:
                    self._send_json(400, {"error": "incomplete_body", "message": "上传数据不完整"})
                    return
                with open(real_target, "wb") as out:
                    out.write(buf)
                written = len(buf)
        except PermissionError:
            self._send_json(403, {
                "error": "os_permission_denied",
                "needAuth": True,
                "path": norm_p,
                "message": "系统拒绝写入目标文件",
            })
            return
        except OSError as exc:
            try:
                if os.path.exists(tmp_path):
                    os.unlink(tmp_path)
            except OSError:
                pass
            self._send_json(500, {"error": "write_failed", "message": str(exc)})
            return

        disp = convert_display_path(norm_p, lang) or ""
        self._send_json(200, {
            "ok": True,
            "path": norm_p,
            "size": written,
            "displayPath": disp or os.path.basename(norm_p),
        })

    def _stream_request_body(self, out_file, total_bytes):
        left = total_bytes
        written = 0
        while left > 0:
            chunk = self.rfile.read(min(self.CHUNK, left))
            if not chunk:
                break
            out_file.write(chunk)
            written += len(chunk)
            left -= len(chunk)
        return written

    # ---- Range：分片断点续传的基础 ----
    # 远程中继（yunjiemi.fnos.net）单连接 ≈0.5MB/s 且会中途断；没有 Range 就只能整块重拉。
    # 分片是完整字节块（gzip 流的切片由页面拼接），Range 在分片内安全。
    # 只支持单一 bytes=a-b / a- 形式；多范围回 200 全量（客户端不会用到）。
    RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")
    CHUNK = 1 << 20

    def send_head(self):
        rng = self.headers.get("Range")
        if not rng or self.command != "GET":
            return super().send_head()
        path = self.translate_path(self.path)
        if os.path.isdir(path):
            return super().send_head()
        try:
            f = open(path, "rb")
        except OSError:
            self.send_error(404, "File not found")
            return None
        try:
            size = os.fstat(f.fileno()).st_size
            m = self.RANGE_RE.match(rng.strip())
            start, end = (m.group(1), m.group(2)) if m else ("", "")
            if not m or (start == "" and end == ""):
                f.close()
                self.send_error(416, "Requested Range Not Satisfiable")
                return None
            if start == "":  # suffix: bytes=-N → 最后 N 字节
                length = int(end)
                start_n = max(0, size - length)
                end_n = size - 1
            else:
                start_n = int(start)
                end_n = int(end) if end else size - 1
            if start_n >= size or start_n > end_n:
                f.close()
                self.send_error(416, "Requested Range Not Satisfiable")
                return None
            end_n = min(end_n, size - 1)
            f.seek(start_n)
            self.send_response(206)
            self.send_header("Content-Type", self.guess_type(path))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Range", f"bytes {start_n}-{end_n}/{size}")
            self.send_header("Content-Length", str(end_n - start_n + 1))
            self.send_header("Last-Modified", self.date_time_string(int(os.fstat(f.fileno()).st_mtime)))
            self.end_headers()
            self._pc_range_left = end_n - start_n + 1
            return f
        except Exception:
            f.close()
            raise

    def copyfile(self, source, outputfile):
        left = getattr(self, "_pc_range_left", None)
        if left is None:
            return super().copyfile(source, outputfile)
        while left > 0:
            chunk = source.read(min(self.CHUNK, left))
            if not chunk:
                break
            try:
                outputfile.write(chunk)
            except (BrokenPipeError, ConnectionResetError):
                break  # 客户端/中继中途断开：不要让线程报栈溢出日志
            left -= len(chunk)

    # ---- MIME：wasm 必须是 application/wasm，否则浏览器拒绝流式编译 ----
    extensions_map = {
        **SimpleHTTPRequestHandler.extensions_map,
        ".wasm": "application/wasm",
        ".js": "text/javascript",
        ".mjs": "text/javascript",
        ".txt": "text/plain",
        ".html": "text/html",
        ".json": "application/json",
        ".br": "application/octet-stream",
    }

    # ---- 缓存/编码头：核心规则 ----
    def send_response(self, code, message=None):
        # 记录状态码供 end_headers 判断；404/错误绝不能被缓存一年（HOSTING.md 明确警告）
        self._pc_status = int(code)
        super().send_response(code, message)

    def end_headers(self):
        status = getattr(self, "_pc_status", 500)
        raw_path = getattr(self, "path", "") or ""  # parse_request 失败时 path 不存在
        p = raw_path.split("?", 1)[0].split("#", 1)[0]
        norm = p[len(PREFIX):] if p.startswith(PREFIX) else p
        if not norm.startswith("/api/") and 200 <= status < 400:
            if norm in NO_CACHE or norm in ("", "/"):
                self.send_header("Cache-Control", "no-cache")
            elif TURBO_PART_RE.match(norm):
                self.send_header("Cache-Control", IMMUTABLE)
                if status == 200:
                    self.send_header("Accept-Ranges", "bytes")
            elif ".part-" in norm:
                # 分片自身已是 gzip，页面自行解压；发 Content-Encoding 会让浏览器
                # 透明解码，页面拿到的字节就和预期不一致（上游 HOSTING.md 明确要求）
                self.send_header("Cache-Control", IMMUTABLE)
                if status == 200:
                    self.send_header("Accept-Ranges", "bytes")
            elif norm.endswith((".wasm", ".js")):
                self.send_header("Cache-Control", IMMUTABLE)
        self.send_header("X-Content-Type-Options", "nosniff")
        super().end_headers()

    def send_error(self, code, message=None, explain=None):
        # 404 一律回短文本，绝不 fallback 到 index.html
        self.error_message_format = "%(code)d %(message)s"
        super().send_error(code, message, explain)

    def log_message(self, format, *args):
        # UnixStreamServer 的 client_address 是空串，address_string() 会 IndexError；固定记 unix
        # 带耗时：区分“服务慢”与“根本没到服务”（网关日志没有 upstream 耗时）
        ms = (time.time() - getattr(self, "_pc_t0", time.time())) * 1000
        sys.stderr.write("unix %6.0fms - %s\n" % (ms, format % args))

    def handle_one_request(self):
        self._pc_t0 = time.time()
        try:
            super().handle_one_request()
        except (BrokenPipeError, ConnectionResetError):
            pass  # 客户端中途断开，正常
        except Exception as exc:
            # parse_request 对非 ASCII 请求行会失败，后续 send_error→end_headers 链路再抛异常；
            # 无论哪种情况都不能让线程带着半截响应退出（表现为客户端收到 0 字节）。
            sys.stderr.write("handle_one_request crashed: %r\n" % (exc,))
            try:
                self.wfile.write(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                self.wfile.flush()
            except Exception:
                pass

    # ---- WebSocket 端点：/ws ----
    def _handle_ws(self, qs, studio=False):
        """Upgrade 握手后，本线程专用于该连接直到关闭。

        网关是否透传 Upgrade 是本端点存在的意义（spike）：握手失败一律 4xx 并带原因头，
        便于 curl 一眼看出是网关拦截还是服务端拒绝。studio=True 走引擎协议，否则走探针。
        """
        import ws as wsmod  # 延迟导入：探针可独立于引擎运行

        got = self._ws_handshake(wsmod)
        if got is None:
            return
        uid, tx = got
        _debug_log("ws_open uid=%s %s %s" % (uid, self.path.split("?")[0], time.strftime("%H:%M:%S")))
        try:
            if studio:
                self._ws_studio(wsmod, uid, tx)
            else:
                self._ws_probe_loop(wsmod, uid, tx)
        finally:
            tx.close()
            _debug_log("ws_close uid=%s" % uid)
            self.close_connection = True

    def _ws_handshake(self, wsmod):
        """426/401/握手失败返回 None；成功返回 (uid, SendQueue)。"""
        headers = {k.lower(): v for k, v in self.headers.items()}
        if not wsmod.is_upgrade_request(headers):
            self.send_response(426)
            self.send_header("Upgrade: WebSocket", "")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return None
        user = self._get_gateway_user()
        uid = user.get("uid")
        if uid is None:
            # 握手阶段不能用 JSON 体，只能拒绝；浏览器端据此提示重新登录
            self.send_response(401)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return None
        try:
            resp = wsmod.handshake_response(headers["sec-websocket-key"], headers.get("sec-websocket-protocol") or None)
            self.wfile.write(resp)
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            return None
        return uid, wsmod.SendQueue(self.wfile)

    def _ws_studio(self, wsmod, uid, tx):
        """studio 协议端点（/ws）：浏览器壳 ⇄ NAS 引擎。"""
        import studio
        studio.bind_pool(engine_pool)  # 幂等：studio 不再 import server（循环导入）
        if not os.path.exists(eng.CLI_PATH):
            # 握手已发出，只能用 close 帧告知；前端据此提示“引擎未安装”
            tx.put(wsmod.encode_close(1013, b"engine binary missing"))
            tx.close(graceful=True)
            return
        studio.handle_ws_connection(self, uid, tx, _debug_log)

    def _ws_probe_loop(self, wsmod, uid, tx):
        """探针端点（/ws-test 等）：echo 文本/二进制；15s ping；收到 close 回 close。
        socket 不设超时：reader 线程阻塞读，由 tx.flush_once 的 Event.wait 控制主循环节奏。
        （曾试 settimeout(1.0) —— rfile.read 会抛 TimeoutError 把 reader 杀掉，连接 1s 后 EOF）"""
        import threading

        def reader():
            try:
                self.connection.settimeout(None)
                while True:
                    op, data = wsmod.read_message(self.rfile)
                    if op == wsmod.OP_CLOSE:
                        tx.put(wsmod.encode_close(1000))
                        tx.close(graceful=True)
                        break
                    if op == wsmod.OP_TEXT:
                        s = data.decode("utf-8", "replace")
                        if s == "ping":
                            tx.put_text("pong")
                        else:
                            tx.put_text("echo:" + s)
                    else:
                        tx.put_frame(wsmod.OP_BIN, data)
            except Exception as exc:  # noqa: BLE001 — 读失败只需关连接
                _debug_log("ws_reader_end %r" % (exc,))
            finally:
                tx.close()

        threading.Thread(target=reader, daemon=True).start()
        last_ping = time.time()
        while True:
            if not tx.flush_once(timeout=1.0):
                break
            if tx.closed:
                break
            if time.time() - last_ping > 15:
                tx.put_frame(wsmod.OP_PING, b"")
                last_ping = time.time()


class Server(ThreadingMixIn, UnixStreamServer):
    daemon_threads = True
    allow_reuse_address = True


# ---- fnOS 开放 API 后端调用（仅服务端，token 不出进程）----
class NasAclError(Exception):
    """NAS 桥端点的统一拒绝异常：.status 是 HTTP 状态码，.payload 是 JSON 响应体。"""

    def __init__(self, status, payload):
        super().__init__(str(payload))
        self.status = status
        self.payload = payload


class TrimApiError(Exception):
    def __init__(self, code, msg):
        super().__init__(f"{code}: {msg}")
        self.code = code
        self.msg = msg


def trim_api(req, data, timeout=5.0):
    """POST /api/v1/trimapp via /var/run/trim_open_gateway_apiscope.socket.
    返回响应 JSON 里 data 字段；非 0 业务码抛 TrimApiError。"""
    token = os.environ.get("TRIM_API_TOKEN", "")
    if not token:
        raise TrimApiError(-1, "TRIM_API_TOKEN 未注入（应用需通过应用中心启动）")
    body = json.dumps({"reqId": str(time.time_ns()), "req": req,
                       "appName": APP_NAME, "data": data}).encode()
    conn = HTTPConnection("localhost", timeout=timeout)
    conn.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    conn.sock.settimeout(timeout)
    conn.sock.connect(TRIM_API_SOCKET)
    try:
        conn.request("POST", "/api/v1/trimapp", body=body, headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
        })
        resp = conn.getresponse()
        raw = resp.read()
    finally:
        conn.close()
    try:
        payload = json.loads(raw)
    except ValueError:
        raise TrimApiError(-2, f"非 JSON 响应 HTTP {resp.status}")
    if payload.get("code") != 0:
        raise TrimApiError(payload.get("code"), payload.get("msg", ""))
    return payload.get("data")


def grant_roots():
    """授权根目录列表（realpath 规范化）。优先级：
    1. PC_TEST_ACL_ROOTS（本地回归旁路，仅测试脚本设置）
    2. PC_GRANT_ROOTS（应用配置的授权空间，冒号分隔）
    3. trim.file.listVolumeRoots —— fnOS 用户可见存储根（个人空间/共享库）
    授权语义：fnOS 的 ACL 是「应用代表用户访问其可见空间」；应用自身的授权在安装时
    已由应用中心授予（/vol1 全盘），因此这里以“登录用户的可见根”为授权边界，
    任何不在根下的路径（含 /etc 等系统区）一律 403。结果缓存 TTL 300s。
    listVolumeRoots 不携带个人空间时（实测个别版本只回共享库），回退 /vol1/<uid>
    约定路径（fnOS 个人空间挂载点），保证家庭单人场景开箱即用。"""
    global _GRANT_ROOTS_CACHE, _GRANT_ROOTS_TS
    now = time.time()
    if _GRANT_ROOTS_CACHE is not None and now - _GRANT_ROOTS_TS < 300:
        return _GRANT_ROOTS_CACHE
    env = os.environ.get("PC_TEST_ACL_ROOTS") or os.environ.get("PC_GRANT_ROOTS")
    if env:
        roots = [os.path.realpath(p) for p in env.split(":") if p]
    else:
        roots = []
        try:
            data = trim_api("trim.file.listVolumeRoots", {}, timeout=3.0)
            items = data if isinstance(data, list) else data.get("result", []) if isinstance(data, dict) else []
            for it in items or []:
                p = it.get("path") if isinstance(it, dict) else it
                if p:
                    roots.append(os.path.realpath(p))
        except (TrimApiError, OSError) as exc:
            # listVolumeRoots 失败不致密：返回空授权集（全部 403，fail-closed）并记日志，
            # 300s TTL 后会重试。绝不能因拿不到根就放开边界。
            sys.stderr.write(f"photocraft: listVolumeRoots failed ({exc}); grant roots empty, all paths will be denied\n")
            roots = []
    _GRANT_ROOTS_CACHE = roots
    _GRANT_ROOTS_TS = now
    return roots


_GRANT_ROOTS_CACHE = None
_GRANT_ROOTS_TS = 0.0


def load_dynamic_grants():
    """载入持久化的动态授权路径（0.30.0）。文件损坏/不存在都当作空集（fail-closed）。"""
    global _DYNAMIC_GRANTS, _DYNAMIC_GRANTS_LOADED
    if _DYNAMIC_GRANTS_LOADED:
        return _DYNAMIC_GRANTS
    _DYNAMIC_GRANTS_LOADED = True
    try:
        with open(GRANTS_PATH, "r", encoding="utf-8") as fh:
            obj = json.load(fh)
        if isinstance(obj, dict):
            paths = obj.get("paths", [])
        elif isinstance(obj, list):
            paths = obj
        else:
            paths = []
        _DYNAMIC_GRANTS = {
            os.path.realpath(str(p)) for p in paths
            if isinstance(p, str) and p.startswith(_VOL_PREFIX)
        }
    except (OSError, ValueError, EOFError) as exc:
        if os.path.exists(GRANTS_PATH):
            sys.stderr.write(f"photocraft: grants file unreadable ({exc}); starting empty\n")
        _DYNAMIC_GRANTS = set()
    return _DYNAMIC_GRANTS


def add_dynamic_grant(real_path):
    """记录一条动态授权根并持久化；返回是否成功。上限保护防止无限膨胀。"""
    grants = load_dynamic_grants()
    grants.add(os.path.realpath(real_path))
    if len(grants) > _DYNAMIC_GRANTS_MAX:
        return False
    try:
        tmp = GRANTS_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"paths": sorted(grants)}, fh, ensure_ascii=False)
        os.replace(tmp, GRANTS_PATH)
        return True
    except OSError as exc:
        sys.stderr.write(f"photocraft: grants persist failed ({exc}); in-memory only\n")
        return True  # 内存里已生效，持久化失败不影响本次会话


def path_in_grant_roots(real_path, uid=1000):
    """realpath 后的路径是否落在任一授权边界内（根本身也算）。
    边界 = 共享卷根（grant_roots()）+ 当前用户个人空间 /vol1/<uid>
    + 动态授权集合（用户在 fnOS 授权页显式允许过的路径，0.30.0）。"""
    rp = os.path.realpath(real_path)
    candidates = list(grant_roots())
    try:
        uid_int = int(uid)
    except (TypeError, ValueError):
        uid_int = 1000
    home = f"/vol1/{uid_int}"
    if os.path.isdir(home):
        candidates.append(os.path.realpath(home))
    # 动态授权集合：授权记录的是「目录根」，但授权对象可能是文件 —— 文件命中的判定：
    # 路径本身在集合内，或其任一祖先目录在集合内（授权目录后其下新文件自动可用）。
    grants = load_dynamic_grants()
    if grants:
        probe = rp
        while probe.startswith(_VOL_PREFIX):
            if probe in grants:
                return True
            parent = probe.rsplit("/", 1)[0]
            if parent == probe:
                break
            probe = parent
    for root in candidates:
        if rp == root or rp.startswith(root + os.sep):
            return True
    return False


def check_user_acl(uid, path):
    """返回 (readable, writable)。"应用拿到授权后仍需按当前用户 uid 检查"是 fnOS 文档的硬要求：
    授权给的是应用运行用户（photocraft）的 ACL，不等于当前登录用户有权读这个文件。
    0.28.1 起双层：先授权目录边界（path_in_grant_roots），再 trim.file.checkUserACL。"""
    # 本地回归用旁路（仅测试脚本设置；生产环境不设此变量，永远走 trim API）
    test_roots = os.environ.get("PC_TEST_ACL_ROOTS")
    if test_roots:
        rp = os.path.realpath(path)
        for root in test_roots.split(":"):
            root = os.path.realpath(root)
            if rp == root or rp.startswith(root + os.sep):
                return True, True
        return False, False
    if not path_in_grant_roots(path, uid):
        return False, False
    data = trim_api("trim.file.checkUserACL", {"uid": uid, "path": path})
    # data: [{path, readable, writable, deletable}]
    if isinstance(data, list) and data:
        item = data[0] if isinstance(data[0], dict) else {}
        return bool(item.get("readable")), bool(item.get("writable"))
    if isinstance(data, dict):
        return bool(data.get("readable")), bool(data.get("writable"))
    return False, False


def has_access(uid, path, need_write=False):
    """授权边界内即放行（fnOS 语义：边界目录本身可能不可读，但其下用户文件可读）。
    实测：checkUserACL(/vol1) → readable:false，但 /vol1/1000、/vol1/1000/Photos 全绿 ——
    /vol1 只是挂载点/边界，不能用它自身的 ACL 否决子路径。授权边界判定（双层第一层）
    已在 check_user_acl 内完成（path_in_grant_roots + 禁区），这里只负责第二层：
    「边界内 = 用户可见空间 = 可访问」。browse 类端点（list/pick 树）用本函数，
    stat/read/write 仍走 check_user_acl 逐文件校验。"""
    rp = os.path.realpath(path)
    return path_in_grant_roots(rp, uid)


def convert_display_path(path, language="zh-CN"):
    """调用 trim.file.convertPath 将 /vol1/... 转为友好展示路径；非关键能力，失败静默返回 None。
    实测（fnOS 1.2.1202）data 直接是 [{path, semanticPath}] 列表；文档写的 {status, result: [...]} 也兼容。"""
    try:
        data = trim_api("trim.file.convertPath", {"path": [path], "language": language}, timeout=2.0)
    except (TrimApiError, OSError):
        return None
    items = data.get("result") if isinstance(data, dict) else data
    if isinstance(items, list) and items and isinstance(items[0], dict):
        return items[0].get("semanticPath") or None
    return None


def sanitize_nas_path(raw_path):
    """校验并规范化 NAS 绝对路径；非法返回 None。"""
    if not raw_path or "\x00" in raw_path or not raw_path.startswith("/"):
        return None
    norm = os.path.normpath(raw_path)
    if not norm.startswith("/") or norm == "/":
        return None
    return norm


def is_forbidden_path(real_path):
    """兜底拦截系统敏感目录（即使权限配置异常也不暴露）。"""
    for pref in FORBIDDEN_PREFIXES:
        if real_path == pref or real_path.startswith(pref + "/"):
            return True
    return False


def main():
    """只在作为脚本运行时启动；被 studio.py import 时不会副作用（曾因模块级 serve_forever 导致 import 即阻塞）。"""
    try:
        os.unlink(SOCKET_PATH)
    except FileNotFoundError:
        pass
    except OSError as exc:  # 残留 socket 删不掉：报告后退出，让 cmd/main 给出明确失败原因
        sys.stderr.write(f"photocraft native server: cannot remove stale socket {SOCKET_PATH}: {exc}\n")
        sys.exit(1)

    with Server(SOCKET_PATH, Handler) as httpd:
        os.chmod(SOCKET_PATH, 0o666)
        has_tok = "yes" if os.environ.get("TRIM_API_TOKEN") else "no"
        has_sock = "yes" if os.path.exists(TRIM_API_SOCKET) else "no"
        sys.stderr.write(
            f"photocraft native server: {SOCKET_PATH} -> {WWW_DIR} (prefix {PREFIX}, "
            f"trim_token={has_tok}, api_sock={has_sock})\n"
        )
        httpd.serve_forever()


if __name__ == "__main__":
    main()
