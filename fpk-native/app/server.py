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
from http.server import SimpleHTTPRequestHandler
from socketserver import ThreadingMixIn, UnixStreamServer

PREFIX = os.environ.get("GATEWAY_PREFIX", "/app/photocraft").rstrip("/")
WWW_DIR = os.environ["WWW_DIR"]
SOCKET_PATH = os.environ["SOCKET_PATH"]

NO_CACHE = (
    "/index.html",
    "/app/photocraft-web.js",
    "/app/parts.txt",
)
IMMUTABLE = "public, max-age=31536000, immutable"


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

    # ---- 入口规范化：/app/photocraft → 301 /app/photocraft/ ----
    # fnOS 桌面打开应用用的是无尾斜杠路径，而 index.html 里的资源是相对引用（./x.js）。
    # 直接返回页面，浏览器会把 ./ 解析到 /app/ 下 → 全部 404 → 卡在加载页（表现为“很慢”）。
    def do_GET(self):
        raw = self.path.split("?", 1)[0].split("#", 1)[0]
        if raw == PREFIX:
            q = self.path[len(raw):]
            self.send_response(301)
            self.send_header("Location", PREFIX + "/" + q)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        super().do_GET()

    def do_HEAD(self):
        raw = self.path.split("?", 1)[0].split("#", 1)[0]
        if raw == PREFIX:
            self.do_GET()
            return
        super().do_HEAD()

    # ---- MIME：wasm 必须是 application/wasm，否则浏览器拒绝流式编译 ----
    extensions_map = {
        **SimpleHTTPRequestHandler.extensions_map,
        ".wasm": "application/wasm",
        ".js": "text/javascript",
        ".mjs": "text/javascript",
        ".txt": "text/plain",
        ".html": "text/html",
    }

    # ---- 缓存/编码头：核心规则 ----
    def send_response(self, code, message=None):
        # 记录状态码供 end_headers 判断；404/错误绝不能被缓存一年（HOSTING.md 明确警告）
        self._pc_status = int(code)
        super().send_response(code, message)

    def end_headers(self):
        status = getattr(self, "_pc_status", 500)
        if 200 <= status < 400:
            p = self.path.split("?", 1)[0].split("#", 1)[0]
            norm = p[len(PREFIX):] if p.startswith(PREFIX) else p
            if norm in NO_CACHE or norm in ("", "/"):
                self.send_header("Cache-Control", "no-cache")
            elif ".part-" in norm:
                # 分片自身已是 gzip，页面自行解压；发 Content-Encoding 会让浏览器
                # 透明解码，页面拿到的字节就和预期不一致（上游 HOSTING.md 明确要求）
                self.send_header("Cache-Control", IMMUTABLE)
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
        super().handle_one_request()


class Server(ThreadingMixIn, UnixStreamServer):
    daemon_threads = True
    allow_reuse_address = True


try:
    os.unlink(SOCKET_PATH)
except FileNotFoundError:
    pass
except OSError as exc:  # 残留 socket 删不掉：报告后退出，让 cmd/main 给出明确失败原因
    sys.stderr.write(f"photocraft native server: cannot remove stale socket {SOCKET_PATH}: {exc}\n")
    sys.exit(1)

with Server(SOCKET_PATH, Handler) as httpd:
    os.chmod(SOCKET_PATH, 0o666)
    sys.stderr.write(f"photocraft native server: {SOCKET_PATH} -> {WWW_DIR} (prefix {PREFIX})\n")
    httpd.serve_forever()
