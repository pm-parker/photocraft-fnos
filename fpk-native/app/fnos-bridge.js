// PhotoCraft fnOS 深度集成桥（v0.26.0）
// 把 fnOS 的「用户文件授权 + 文件读取/写回」接到上游 PhotoCraft（不改上游 wasm/JS）：
//   打开：TrimApp.pickUserFile() → fnOS 原生文件选择器（系统自动完成授权）→ 返回 /vol1/... 内部路径
//         → /api/nas/file?path= 代理读取（服务端用 TRIM_API_TOKEN 按当前用户 uid 查 ACL）
//         → 构造 File → 合成 DragEvent 投递到 eframe 注册 drop 的目标（fnos-early.js 探针记录）→ 零侵入打开
//   保存：拦截 URL.createObjectURL 记住导出 Blob → 拦截 <a download> 点击 → /api/nas/save 原子写回原目录
//         → 失败自动回退浏览器下载（与上游行为一致）
//   右键关联：ui/config fileTypes 注册 → 文件管理器「打开方式」→ fnOS 追加 ?path=/vol1/... → 页面加载时自动打开
//   独立浏览器（isStandaloneWeb）：pickUserFile 走 openAppAuth 路由授权，结果由 auth-callback.html
//         同源 postMessage 回传（docs: api/calling「处理授权回调」）。

import { TrimApp } from "./fnos-sdk.js";

const API = "api/nas";
const IMAGE_ACCEPT = [
  ".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tif", ".tiff",
  ".heic", ".heif", ".avif", ".jxl", ".psd", ".xcf", ".tga", ".dds", ".exr", ".hdr", ".fits", ".ico",
];
const SIDEBAR = ["myFiles", "otherShare", "favorites", "external"];
const AUTH_TIMEOUT_MS = 10 * 60 * 1000;

const sdk = new TrimApp({ appName: "photocraft", debug: false });
const state = {
  ready: false,          // TrunkApplicationStarted 已触发（wasm 主程序就绪）
  current: null,         // 当前打开的 NAS 文件 {path, displayPath, writable, name, size}
  hostLang: "zh-CN",
  backend: { available: false },
  pendingOpen: null,     // 页面加载时从 ?path= 收到但引擎未就绪的文件
  pendingAuth: null,     // 独立浏览器路由授权的进行中请求 {state, resolve, timer}
  inflight: 0,
};

const $ = (sel) => document.querySelector(sel);
const I18N = {
  zh: {
    openBtn: "打开 NAS 文件", saveBtn: "另存到 NAS",
    pickTitle: "选择要打开的图片", pickOk: "打开",
    dirTitle: "选择保存目录", dirOk: "保存到这里",
    noHost: "当前不在飞牛桌面环境内，无法使用 NAS 文件功能。请从 fnOS 桌面打开 PhotoCraft。",
    canceled: "已取消",
    loading: (n) => `正在读取 ${n} …`,
    loaded: (n, s) => `已打开 ${n}（${s}）`,
    denied: "没有读取权限，请重新选择文件并允许授权。",
    saved: (p) => `已保存到 ${p}`,
    saveFailed: (m) => `保存失败：${m}（已回退为浏览器下载）`,
    noDirPerm: "目标目录没有写入权限，请重新选择目录并允许授权。",
    exists: (n) => `${n} 已存在，已自动改名为新文件保存。`,
    wsErr: "NAS 文件服务不可用，请确认应用已通过应用中心安装并启动。",
    saveHint: "在 PhotoCraft 内执行「导出 / 保存」即可自动写回 NAS。",
    notYet: "PhotoCraft 引擎尚未就绪，请稍候再试。",
    tooLarge: (mb, lim) => `文件过大（${mb} MB），超过上限 ${lim} MB`,
    authTimeout: "授权等待超时，请重试。",
  },
  en: {
    openBtn: "Open from NAS", saveBtn: "Save to NAS",
    pickTitle: "Choose an image to open", pickOk: "Open",
    dirTitle: "Choose save folder", dirOk: "Save here",
    noHost: "Not running inside the fnOS desktop. Open PhotoCraft from the fnOS launcher to use NAS files.",
    canceled: "Canceled",
    loading: (n) => `Loading ${n} …`,
    loaded: (n, s) => `Opened ${n} (${s})`,
    denied: "No read permission. Pick the file again and approve access.",
    saved: (p) => `Saved to ${p}`,
    saveFailed: (m) => `Save failed: ${m} (fell back to browser download)`,
    noDirPerm: "No write permission for the target folder. Pick it again and approve access.",
    exists: (n) => `${n} already exists; saved under a new name.`,
    wsErr: "NAS file service unavailable. Make sure the app was installed from App Center and is running.",
    saveHint: "Use Export / Save inside PhotoCraft; the file is written back to the NAS automatically.",
    notYet: "PhotoCraft engine is not ready yet, please retry shortly.",
    tooLarge: (mb, lim) => `File too large (${mb} MB), limit is ${lim} MB`,
    authTimeout: "Authorization timed out, please retry.",
  },
};
const t = () => I18N[state.hostLang.toLowerCase().startsWith("zh") ? "zh" : "en"];

function fmtSize(bytes) {
  if (bytes >= 1048576) return `${(bytes / 1048576).toFixed(1)} MB`;
  if (bytes >= 1024) return `${(bytes / 1024).toFixed(0)} KB`;
  return `${bytes} B`;
}

// ---- 轻量 Toast（不占上游布局） ----
let toastEl = null;
let toastTimer = 0;
function toast(msg, kind = "info", ms = 4200) {
  if (!toastEl) {
    toastEl = document.createElement("div");
    toastEl.id = "pc_fnos_toast";
    toastEl.setAttribute("role", "status");
    document.body.append(toastEl);
  }
  toastEl.textContent = msg;
  toastEl.dataset.kind = kind;
  toastEl.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toastEl.classList.remove("show"), ms);
}

// ---- 服务端状态探测 ----
async function probeBackend() {
  try {
    const r = await fetch(`${API}/status`, { cache: "no-store", credentials: "same-origin" });
    if (!r.ok) return { available: false, reason: `http_${r.status}` };
    const j = await r.json();
    return {
      available: !!j.available, uid: j.uid, username: j.username,
      isAdmin: !!j.isAdmin, hasToken: !!j.hasToken, hasSocket: !!j.hasSocket,
    };
  } catch {
    return { available: false, reason: "network" };
  }
}

// ---- 读 NAS 文件为 Blob（经服务端 ACL 校验） ----
async function fetchNasFile(path, onProgress) {
  // 两步：先 meta（拿 size/writable/展示路径），再并发拉分片（NAS 侧 gzip-1，浏览器自解压）。
  // 单流经 fnOS 网关吞吐极低（实测 20MB/38s）；8MiB 分片 + 6 路并发实测把 38s 压到 ~3s。
  const base = `${API}/file?path=${encodeURIComponent(path)}&lang=${encodeURIComponent(state.hostLang)}`;
  const resp = await fetch(`${base}&meta=1`, { cache: "no-store", credentials: "same-origin" });
  if (!resp.ok) {
    let j = {};
    try { j = await resp.json(); } catch { /* 非 JSON 错误体 */ }
    const err = new Error(j.message || `HTTP ${resp.status}`);
    err.code = j.error || `http_${resp.status}`;
    err.needAuth = !!j.needAuth;
    err.status = resp.status;
    err.size = j.size;
    err.limit = j.limit;
    throw err;
  }
  const meta = await resp.json();
  const size = meta.size || 0;
  if (size === 0) {
    meta.size = 0;
    return { blob: new Blob([], { type: meta.contentType || "" }), meta };
  }
  const PSIZE = 8 * 1024 * 1024;
  const CONC = 6;
  const n = Math.ceil(size / PSIZE);
  const chunks = [];
  chunks.length = n;
  let done = 0;
  let next = 0;
  const t0 = performance.now();
  async function pull(i) {
    // 单片重试（网关偶发掐断）：指数退避，最多 3 次
    for (let attempt = 0; ; attempt++) {
      try {
        const r = await fetch(`${base}&part=${i}&psize=${PSIZE}`, { cache: "no-store", credentials: "same-origin" });
        if (!r.ok) throw Object.assign(new Error(`HTTP ${r.status}`), { status: r.status });
        const buf = await r.arrayBuffer();
        const gz = r.headers.get("X-PC-Gzip") === "1";
        chunks[i] = gz ? await gunzip(buf) : buf;
        break;
      } catch (e) {
        if (attempt >= 3) throw e;
        await sleep(300 * 2 ** attempt);
      }
    }
  }
  async function worker() {
    while (next < n) {
      const i = next++;
      await pull(i);
      done++;
      if (onProgress) onProgress(done * PSIZE, size);
    }
  }
  await Promise.all(Array.from({ length: Math.min(CONC, n) }, worker));
  meta.size = size;
  meta.transferMs = Math.round(performance.now() - t0);
  return { blob: new Blob(chunks, { type: meta.contentType || "" }), meta };
}

async function gunzip(bytes) {
  if (!globalThis.DecompressionStream) {
    throw new Error("browser_no_decompression_stream");
  }
  const ds = new DecompressionStream("gzip");
  const out = await new Response(
    new Blob([bytes]).stream().pipeThrough(ds),
  ).arrayBuffer();
  return out;
}

// ---- 把 File 投递给上游 eframe：合成拖放事件走原生打开链路 ----
// eframe 在启动时用 addEventListener 注册 dragover/drop；fnos-early.js 已记录注册目标。
// DataTransfer 构造后 items.add(file) 是 Chrome/Firefox/Safari 都支持的标准行为。
function injectFileIntoEngine(file) {
  const probe = window.__pcFnos;
  const canvas = $("#photocraft_canvas");
  // 投递目标选择：eframe 可能把 drop 监听注册在 canvas / document / window 任一处。
  // 事件冒泡只能向上，所以：若探针记录的目标是 canvas 的后代就投它（否则 canvas 收不到），
  // 其余情况一律投 canvas —— canvas 上的事件会冒泡到 document/window，一次覆盖全部注册位置。
  let target = canvas || document;
  const pt = probe && probe.dropTarget;
  if (pt && pt !== canvas && pt !== document && pt !== window && canvas && canvas.contains(pt)) target = pt;
  const dt = new DataTransfer();
  dt.items.add(file);
  const cx = canvas ? canvas.clientWidth / 2 : 0;
  const cy = canvas ? canvas.clientHeight / 2 : 0;
  const common = { bubbles: true, cancelable: true, composed: true, dataTransfer: dt, clientX: cx, clientY: cy };
  target.dispatchEvent(new DragEvent("dragenter", common));
  target.dispatchEvent(new DragEvent("dragover", common));
  target.dispatchEvent(new DragEvent("drop", common));
  beacon("drop_dispatched", {
    target: describeTarget(target),
    probe: probeSummary(),
    name: file.name,
    size: file.size,
    types: Array.from(dt.types || []),
  });
}

// ---- 文件选择：宿主内直接 pick；独立浏览器走路由授权 ----
function randomState() {
  const buf = new Uint8Array(16);
  crypto.getRandomValues(buf);
  return Array.from(buf, (b) => b.toString(16).padStart(2, "0")).join("");
}

function pickViaAuth(params) {
  // openAppAuth 打开系统授权页；结果经 /app/photocraft/auth-callback.html 同源 postMessage 回传
  return new Promise((resolve) => {
    const authState = randomState();
    const timer = setTimeout(() => {
      if (state.pendingAuth && state.pendingAuth.state === authState) {
        state.pendingAuth = null;
        toast(t().authTimeout, "warn");
        resolve([]);
      }
    }, AUTH_TIMEOUT_MS);
    state.pendingAuth = { state: authState, resolve, timer };
    sdk.openAppAuth("pickUserFile", {
      appName: "photocraft",
      redirectUri: "/app/photocraft/auth-callback.html",
      state: authState,
      ...params,
    }, { target: "_blank", features: "width=750,height=630" }).catch(() => {
      clearTimeout(timer);
      state.pendingAuth = null;
      resolve([]);
    });
  });
}

async function pickPaths({ directory, accept, title, okText }) {
  const params = { directory, title, okText, sidebarGroup: SIDEBAR, creatable: directory };
  if (accept) params.accept = accept;
  if (sdk.isStandaloneWeb) return pickViaAuth(params);
  try {
    await sdk.ready();
    const res = await sdk.pickUserFile(params);
    if (!res || res.code !== 0) return [];
    return res.data || [];
  } catch (e) {
    console.error("photocraft-fnos: pickUserFile failed", e);
    toast(`${t().noHost} (${e?.message || e})`, "error", 7000);
    return [];
  }
}

window.addEventListener("message", (event) => {
  if (event.origin !== window.location.origin) return;
  const data = event.data;
  if (!data || data.type !== "photocraft:auth-result") return;
  const pending = state.pendingAuth;
  if (!pending) return;
  const result = data.result || {};
  if (result.state && result.state !== pending.state) return;  // 非本次请求，忽略
  clearTimeout(pending.timer);
  state.pendingAuth = null;
  if (result.status === "success") pending.resolve(result.path || []);
  else pending.resolve([]);
});

// ---- 打开流程 ----
async function openFromNas() {
  const L = t();
  if (!state.ready) { toast(L.notYet, "warn"); return; }
  const paths = await pickPaths({ directory: false, accept: IMAGE_ACCEPT, title: L.pickTitle, okText: L.pickOk });
  if (!paths.length) { toast(L.canceled, "warn"); return; }
  await openNasPath(paths[0]);
}

async function openNasPath(path) {
  const L = t();
  const name = path.split("/").pop();
  state.inflight++;
  toast(L.loading(name), "info", 60000);
  try {
    const { blob, meta } = await fetchNasFile(path, (got, total) => {
      toast(`${L.loading(name)} ${((got / total) * 100).toFixed(0)}%`, "info", 60000);
    });
    const file = new File([blob], meta.name, { type: blob.type || "application/octet-stream" });
    beacon("file_fetched", { name: meta.name, size: meta.size, writable: meta.writable });
    injectFileIntoEngine(file);
    state.current = meta;
    toast(L.loaded(meta.displayPath || meta.name, fmtSize(meta.size)), "ok", 6000);
  } catch (e) {
    console.error("photocraft-fnos: open failed", e);
    beacon("open_failed", { code: e.code || null, status: e.status || null, needAuth: !!e.needAuth, msg: e.message || String(e) });
    if (e.code === "file_too_large") toast(L.tooLarge(Math.round((e.size || 0) / 1048576), Math.round((e.limit || 0) / 1048576)), "error", 8000);
    else toast(e.needAuth ? L.denied : (e.message || String(e)), "error", 8000);
  } finally {
    state.inflight--;
  }
}

// ---- 保存流程：拦截 <a download> → 原子写回 NAS；失败回退浏览器下载 ----
async function saveBlobToNas(blob, suggestedName) {
  const L = t();
  const cur = state.current;
  const dir = cur?.path && cur.writable ? cur.path.slice(0, cur.path.lastIndexOf("/")) : null;
  let targetDir = dir;
  if (!targetDir) {
    const picked = await pickPaths({ directory: true, title: L.dirTitle, okText: L.dirOk });
    if (!picked.length) return { ok: false, fallback: true, reason: "canceled" };
    targetDir = picked[0];
  }

  const post = (target) => fetch(
    `${API}/save?path=${encodeURIComponent(target)}&overwrite=0&lang=${encodeURIComponent(state.hostLang)}`,
    { method: "POST", body: blob, credentials: "same-origin" },
  );

  let target = `${targetDir}/${suggestedName}`;
  let resp = await post(target);
  let j = await resp.json().catch(() => ({}));
  if (resp.status === 409) {
    // 同名冲突：自动改名 name-1.ext, name-2.ext …（绝不覆盖用户已有文件）
    const dot = suggestedName.lastIndexOf(".");
    const ext = dot > 0 ? suggestedName.slice(dot) : "";
    const stem = ext ? suggestedName.slice(0, -ext.length) : suggestedName;
    let saved = null;
    for (let i = 1; i < 200 && !saved; i++) {
      target = `${targetDir}/${stem}-${i}${ext}`;
      resp = await post(target);
      j = await resp.json().catch(() => ({}));
      if (resp.ok) saved = j;
      else if (resp.status !== 409) break;
    }
    if (saved) { toast(L.exists(suggestedName), "info"); j = saved; }
  }
  if (!resp.ok) {
    const msg = j.message || j.error || `HTTP ${resp.status}`;
    return { ok: false, fallback: true, reason: msg, needAuth: !!j.needAuth };
  }
  toast(L.saved(j.displayPath || j.path), "ok", 6000);
  if (!state.current) {
    state.current = { path: j.path, displayPath: j.displayPath, writable: true, name: suggestedName, size: blob.size };
  }
  return { ok: true, path: j.path };
}

// 上游导出 = createObjectURL(blob) → <a download=name>.click()（wasm 内 appendChild 后 click 再 removeChild）。
// 两层拦截：记录 blob ↔ url；捕获阶段拦 click + 覆写 HTMLAnchorElement.prototype.click（程序化点击不冒泡也走这里）。
const urlBlobMap = new Map();
const _createObjectURL = URL.createObjectURL.bind(URL);
URL.createObjectURL = function (obj) {
  const url = _createObjectURL(obj);
  if (obj instanceof Blob) urlBlobMap.set(url, obj);
  return url;
};
const _revokeObjectURL = URL.revokeObjectURL.bind(URL);
URL.revokeObjectURL = function (url) {
  // 上游 click 后立即 revoke；延迟清理，保证异步保存仍能取到 blob
  setTimeout(() => urlBlobMap.delete(url), 60000);
  return _revokeObjectURL(url);
};

function handleDownloadAnchor(a) {
  const blob = urlBlobMap.get(a.href);
  if (!blob) return false;  // 不是我们跟踪到的 blob（例如上游其他链接），放行
  const name = a.getAttribute("download") || "export.bin";
  saveBlobToNas(blob, name).then((r) => {
    if (r.ok) return;
    if (r.needAuth) toast(t().noDirPerm, "error", 7000);
    else if (r.reason && r.reason !== "canceled") toast(t().saveFailed(r.reason), "error", 7000);
    // 回退浏览器下载（行为与上游一致）
    const fb = document.createElement("a");
    fb.href = a.href;
    fb.download = name;
    document.body.append(fb);
    fb.click();
    fb.remove();
  });
  return true;
}

document.addEventListener("click", (ev) => {
  const a = ev.target?.closest?.("a[download]");
  if (!a) return;
  if (handleDownloadAnchor(a)) { ev.preventDefault(); ev.stopPropagation(); }
}, true);

const _anchorClick = HTMLAnchorElement.prototype.click;
HTMLAnchorElement.prototype.click = function () {
  if (this.hasAttribute("download") && handleDownloadAnchor(this)) return;
  return _anchorClick.call(this);
};

// ---- 工具栏按钮（右上角悬浮，不遮上游 UI） ----
function mountToolbar(backend) {
  const existing = $("#pc_fnos_bar");
  if (existing) {  // 第二次调用：仅刷新可用态（先挂载、后探测，避免 await 阻塞）
    existing.classList.toggle("disabled", !backend.available);
    existing.title = backend.available ? "" : t().wsErr;
    return;
  }
  const L = t();
  const bar = document.createElement("div");
  bar.id = "pc_fnos_bar";
  for (const [act, icon, label] of [["open", "📂", L.openBtn], ["save", "💾", L.saveBtn]]) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.dataset.act = act;
    btn.title = label;
    const ic = document.createElement("span");
    ic.className = "ic";
    ic.textContent = icon;
    const lb = document.createElement("span");
    lb.className = "lb";
    lb.textContent = label;
    btn.append(ic, lb);
    bar.append(btn);
  }
  if (!backend.available) {
    bar.classList.add("disabled");
    bar.title = L.wsErr;
  }
  bar.addEventListener("click", (ev) => {
    const btn = ev.target.closest("button[data-act]");
    if (!btn) return;
    if (bar.classList.contains("disabled")) { toast(L.wsErr, "error", 7000); return; }
    if (btn.dataset.act === "open") openFromNas();
    if (btn.dataset.act === "save") toast(L.saveHint, "info", 6000);
  });
  document.body.append(bar);
}

// ---- 右键关联入口：?path=/vol1/...（fnOS 文件管理器「打开方式」追加） ----
function consumePathParam() {
  const u = new URL(location.href);
  const p = u.searchParams.get("path");
  if (!p) return null;
  try {
    u.searchParams.delete("path");  // 用完即清，避免刷新反复打开
    history.replaceState(null, "", `${u.pathname}${u.search ? `?${u.search}` : ""}${u.hash}`);
  } catch {
    /* 某些宿主 iframe 禁止改写历史：忽略 */
  }
  return p;
}

// ---- 启动 ----
function describeTarget(el) {
  if (!el) return "null";
  if (el === window) return "window";
  if (el === document) return "document";
  if (el.nodeType === 1) return el.tagName.toLowerCase() + (el.id ? `#${el.id}` : "");
  return String(el);
}

function probeSummary() {
  const p = window.__pcFnos;
  if (!p) return null;
  return {
    dropTarget: describeTarget(p.dropTarget),
    types: (p.types || []).slice(0, 12).map((x) => `${x.type}@${x.target}`),
  };
}

// 遥测：无浏览器环境下定位问题的唯一手段（服务端写 debug.log）；失败静默，绝不影响主流程。
function beacon(stage, data) {
  try {
    fetch(`${API}/debug`, {
      method: "POST",
      body: JSON.stringify({ stage, ...(data || {}) }),
      keepalive: true,
      headers: { "Content-Type": "application/json" },
    }).catch(() => {});
  } catch {
    /* 忽略 */
  }
}

function flushPending() {
  if (!state.ready || !state.pendingOpen) return;
  const p = state.pendingOpen;
  state.pendingOpen = null;
  openNasPath(p);
}

function onEngineReady() {
  if (state.ready) return;
  state.ready = true;
  beacon("engine_ready", { probe: probeSummary() });
  flushPending();
}

// 关键：以下注册必须在模块顶层同步完成，绝不能放在任何 await 之后——
// 引擎在 IndexedDB 命中时几乎瞬间派发 TrunkApplicationStarted，
// 放到 await 之后才注册监听会永久错过事件（这就是「右键打开后图片不加载」的根因）。
state.pendingOpen = consumePathParam();
beacon("bridge_loaded", { hasPath: !!state.pendingOpen, engineAlreadyUp: !!window.wasmBindings, probe: probeSummary() });
addEventListener("TrunkApplicationStarted", onEngineReady, { once: true });
if (window.wasmBindings) {
  onEngineReady();  // 引擎先于本模块启动的兜底
} else {
  // 双重兜底：wasmBindings 出现即视为就绪（上游若改事件名也不至于卡死）
  const iv = setInterval(() => {
    if (window.wasmBindings) {
      clearInterval(iv);
      onEngineReady();
    }
  }, 250);
  setTimeout(() => clearInterval(iv), 60000);
}

async function boot() {
  mountToolbar({ available: true });  // 先挂载，探测回来再刷新可用态
  try {
    const cfg = await sdk.getPlatformConfig();
    if (cfg?.language) state.hostLang = cfg.language;
  } catch {
    state.hostLang = navigator.language || "zh-CN";  // 独立浏览器无宿主
  }
  if (!state.hostLang) state.hostLang = "zh-CN";

  state.backend = await probeBackend();
  beacon("backend_probe", state.backend);
  mountToolbar(state.backend);
}

const css = document.createElement("style");
css.textContent = `
  #pc_fnos_bar { position: absolute; top: 10px; right: 12px; z-index: 2147483000; display: flex; gap: 6px;
    font: 12px system-ui, -apple-system, "Segoe UI", sans-serif; user-select: none; }
  #pc_fnos_bar button { display: flex; align-items: center; gap: 6px; padding: 6px 10px; border-radius: 8px;
    border: 1px solid rgba(255,255,255,.14); background: rgba(38,38,38,.82); color: #e6e6e6; cursor: pointer;
    backdrop-filter: blur(6px); transition: background .15s, border-color .15s; }
  #pc_fnos_bar button:hover { background: rgba(64,64,64,.95); border-color: rgba(255,255,255,.3); }
  #pc_fnos_bar.disabled button { opacity: .5; cursor: not-allowed; }
  #pc_fnos_bar .lb { white-space: nowrap; }
  @media (max-width: 640px) { #pc_fnos_bar .lb { display: none; } #pc_fnos_bar button { padding: 6px 8px; } }
  #pc_fnos_toast { position: absolute; left: 50%; bottom: 28px; transform: translateX(-50%) translateY(12px); z-index: 2147483001;
    max-width: min(560px, 86vw); padding: 10px 14px; border-radius: 10px; font: 13px system-ui, -apple-system, "Segoe UI", sans-serif;
    color: #f0f0f0; background: rgba(30,30,30,.94); border: 1px solid rgba(255,255,255,.14); box-shadow: 0 6px 24px rgba(0,0,0,.4);
    opacity: 0; pointer-events: none; transition: opacity .18s, transform .18s; white-space: pre-line; text-align: center; }
  #pc_fnos_toast.show { opacity: 1; transform: translateX(-50%) translateY(0); }
  #pc_fnos_toast[data-kind="ok"] { border-color: rgba(80,200,120,.55); }
  #pc_fnos_toast[data-kind="warn"] { border-color: rgba(230,180,60,.55); }
  #pc_fnos_toast[data-kind="error"] { border-color: rgba(230,80,80,.6); }
`;
document.head.append(css);

boot();
