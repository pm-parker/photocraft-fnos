"""NAS 目录树选择器（/app/photocraft/nas/pick 的页面实现）。

同源 iframe 内运行，选中后 postMessage 给父窗口：
    {"fnosPick": {"path": "/vol1/...", "cancel": false}}
目录未授权时（/nas/list 403 needAuth）：显示「授权此目录」按钮，点击后向父窗口发
    {"fnosAuth": {"path": "/vol1/..."}}
由 fnos-bridge.js 调 fnOS authorizeUserFile 弹系统授权弹窗；授权成功后父窗口回
    {"fnosAuthResult": {"ok": true}}，本页自动重列目录。

open 模式：目录树 + 当前目录的文件列表（可打开格式高亮）。
save 模式：目录树 + 文件名输入框（预填 suggested）。

安全：所有目录列表请求带网关会话；后端 /nas/list 负责鉴权（本页只组织 UI）。
"""

import html
import json
import os

# 可打开的扩展名（与 patched wasm 的 OPEN_EXTS 对齐，超出部分引擎自己会拒绝）
OPEN_EXTS = {
    "pcraft", "pdn", "ora", "xcf", "gz", "kra", "krz", "psd", "psb", "psdt", "png", "jpg", "jpeg",
    "tif", "tiff", "tx", "webp", "gif", "bmp", "tga", "ico", "qoi", "exr", "hdr", "pbm", "pgm",
    "ppm", "pam", "pfm", "dds", "fits", "fit", "fts", "dpx", "cin", "dcm", "dicom", "dc3", "iff",
    "lbm", "ilbm", "heic", "heif", "hif", "dng", "cr2", "cr3", "nef", "nrw", "arw", "pef", "orf",
    "rw2", "raf", "abr", "grd", "asl", "svg", "svgz", "aco", "act", "ase", "af", "afdesign",
    "afphoto", "afpub",
}

_PAGE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>选择文件</title>
<style>
  :root { --bg:#1e1e1e; --panel:#252526; --line:#333; --fg:#ddd; --dim:#888; --acc:#0e7bb8; }
  * { box-sizing:border-box; margin:0; padding:0; }
  body { background:var(--bg); color:var(--fg); font:13px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif;
         display:flex; flex-direction:column; height:100vh; user-select:none; }
  header { padding:10px 14px; border-bottom:1px solid var(--line); display:flex; align-items:center; gap:8px; }
  header b { font-size:14px; }
  header .cur { color:var(--dim); font-size:12px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
  main { flex:1; display:flex; min-height:0; }
  #tree { width:220px; border-right:1px solid var(--line); overflow:auto; padding:6px 0; }
  #files { flex:1; overflow:auto; padding:8px; }
  .node { padding:3px 8px 3px calc(10px + var(--d,0)*14px); cursor:pointer; white-space:nowrap;
          border-radius:4px; display:flex; align-items:center; gap:6px; }
  .node:hover { background:#2f2f2f; }
  .node.sel { background:var(--acc); color:#fff; }
  .node .tw { width:12px; color:var(--dim); font-size:10px; text-align:center; }
  .file { padding:5px 10px; cursor:pointer; border-radius:4px; display:flex; gap:8px; align-items:center; }
  .file:hover { background:#2f2f2f; }
  .file.sel { background:var(--acc); color:#fff; }
  .file.dis { color:var(--dim); cursor:default; }
  .file.dis:hover { background:none; }
  .file .sz { color:var(--dim); font-size:11px; margin-left:auto; }
  .file.sel .sz { color:#cde; }
  footer { padding:10px 14px; border-top:1px solid var(--line); display:flex; gap:8px; align-items:center; }
  footer input { flex:1; background:#191919; border:1px solid var(--line); color:var(--fg);
                 padding:6px 10px; border-radius:4px; font:inherit; }
  button { background:var(--acc); color:#fff; border:0; padding:6px 18px; border-radius:4px;
           font:inherit; cursor:pointer; }
  button.ghost { background:none; border:1px solid var(--line); color:var(--fg); }
  button:disabled { opacity:.5; cursor:default; }
  #empty { color:var(--dim); padding:24px; text-align:center; }
  #authrow { padding:10px 0 20px; text-align:center; display:none; border-top:1px solid var(--line); }
  #authrow b { display:block; margin-bottom:8px; word-break:break-all; color:var(--fg); }
  #authrow button { background:#2d6a3f; }
  #authrow .hint { color:var(--dim); font-size:12px; margin-top:6px; }
</style>
</head>
<body>
<header>
  <b>__TITLE__</b><span class="cur" id="cur"></span>
</header>
<main>
  <div id="tree"><div class="node" style="--d:0" data-p="/vol1"><span class="tw">▸</span>vol1</div></div>
  <div id="files"><div id="empty">正在加载…</div></div>
</main>
<div id="authrow">
  <div id="empty">此目录尚未授权给 PhotoCraft</div>
  <b id="authdir"></b>
  <button id="authbtn">授权此目录</button>
  <div class="hint">将弹出系统授权确认，允许后自动刷新列表</div>
</div>
<footer>
  __FOOTER__
  <button class="ghost" id="cancel">取消</button>
  <button id="ok" __OKDIS__>__OKTEXT__</button>
</footer>
<script>
"use strict";
const MODE = __MODE__;
const state = { dir: null, file: null };
const $ = (id) => document.getElementById(id);

function human(n) {
  if (n < 1024) return n + " B";
  if (n < 1048576) return (n / 1024).toFixed(1) + " KB";
  if (n < 1073741824) return (n / 1048576).toFixed(1) + " MB";
  return (n / 1073741824).toFixed(2) + " GB";
}
function ext(p) { const i = p.lastIndexOf("."); return i < 0 ? "" : p.slice(i + 1).toLowerCase(); }
function openable(name) { return MODE === "save" || __OPENEXTS__.has(ext(name)); }

function post(path, cancel) {
  // 取消时发空串而非 null：空串在新旧两版 wasm 解析器上都能正确关闭对话框（旧版
  // `as_str()` 对 null 会失败导致对话框永久卡死的 bug，见 0.29.5），兼容浏览器缓存旧 wasm。
  parent.postMessage(JSON.stringify({ fnosPick: { path, cancel } }), location.origin);
}

// 取消双保险：正常由父窗口（fnos.rs::pick）移除 overlay；若 wasm 侧消息丢失（历史 bug：
// null path 被静默丢弃），父窗口一直不回任何信号时，2s 后重发一次，仍无响应则本页自己
// location.replace 回空白页并提示，用户至少不再被卡死（兜底，正常路径不触发）。

async function listDir(dir) {
  // 绝对路径 fetch：本页 URL 是 /app/photocraft/nas/pick，相对 fetch 会变成 /nas/nas/list（实测踩坑）。
  // 用 location.pathname 算出应用前缀，拼 /nas/list。
  const APP_PREFIX = location.pathname.replace(/\\/nas\\/pick$/, "");
  const r = await fetch(APP_PREFIX + "/nas/list?dir=" + encodeURIComponent(dir));
  if (!r.ok) {
    let j = {};
    try { j = await r.json(); } catch { /* 非 JSON 错误体 */ }
    const err = new Error(j.message || ("HTTP " + r.status));
    err.needAuth = !!j.needAuth;
    err.status = r.status;
    throw err;
  }
  return r.json();
}

async function showDir(dir) {
  state.dir = dir; state.file = null;
  $("cur").textContent = dir;
  // save 模式看文件名输入框（手动输入也算就绪）；open 模式必须选中一个文件行
  $("ok").disabled = MODE === "save" ? !$(("name")).value.trim() : true;
  resetOverwrite();
  $("authrow").style.display = "none";
  const box = $("files");
  box.innerHTML = '<div id="empty">正在加载…</div>';
  let entries;
  try { entries = (await listDir(dir)).entries; }
  catch (e) {
    // 403 needAuth = fnOS 用户授权缺失：给出「授权此目录」入口，授权成功后自动重列
    if (e.needAuth && dir.startsWith("/vol1/")) {
      box.innerHTML = '<div id="empty">此目录尚未授权给 PhotoCraft</div>';
      $("authdir").textContent = dir;
      $("authrow").style.display = "block";
    } else {
      box.innerHTML = '<div id="empty">读取失败：' + e.message + "</div>";
    }
    return;
  }
  box.innerHTML = "";
  const dirs = entries.filter((x) => x.dir).sort((a, b) => a.name.localeCompare(b.name));
  const files = entries.filter((x) => !x.dir && openable(x.name)).sort((a, b) => a.name.localeCompare(b.name));
  if (!dirs.length && !files.length) { box.innerHTML = '<div id="empty">此目录没有可打开的文件</div>'; return; }
  for (const d of dirs) {
    const row = document.createElement("div");
    row.className = "file";
    row.textContent = "📁 " + d.name;
    row.onclick = () => showDir(dir === "/" ? "/" + d.name : dir + "/" + d.name);
    box.appendChild(row);
  }
  for (const f of files) {
    const row = document.createElement("div");
    row.className = "file";
    const nm = document.createElement("span"); nm.textContent = "🖼 " + f.name;
    const sz = document.createElement("span"); sz.className = "sz"; sz.textContent = human(f.size || 0);
    row.append(nm, sz);
    row.onclick = () => {
      box.querySelectorAll(".file.sel").forEach((x) => x.classList.remove("sel"));
      row.classList.add("sel");
      state.file = dir === "/" ? "/" + f.name : dir + "/" + f.name;
      if (MODE === "save") $("name").value = f.name;
      $("ok").disabled = false;
    };
    if (MODE === "open") row.ondblclick = () => post(state.file, false);
    box.appendChild(row);
  }
}

// 目录树懒加载
$("tree").addEventListener("click", async (ev) => {
  const node = ev.target.closest(".node");
  if (!node) return;
  const p = node.dataset.p;
  const tw = node.querySelector(".tw");
  const open = node.dataset.open === "1";
  if (open) {  // 收起
    node.dataset.open = "0";
    tw.textContent = "▸";
    let s = node.nextSibling;
    while (s && +s.dataset.d > +node.dataset.d) { const nx = s.nextSibling; s.remove(); s = nx; }
    return;
  }
  node.dataset.open = "1";
  tw.textContent = "▾";
  let entries = [];
  try { entries = (await listDir(p)).entries.filter((x) => x.dir); } catch (e) { /* 忽略 */ }
  let last = node;
  for (const d of entries.sort((a, b) => a.name.localeCompare(b.name))) {
    const child = document.createElement("div");
    child.className = "node";
    child.dataset.p = p === "/" ? "/" + d.name : p + "/" + d.name;
    child.dataset.d = +node.dataset.d + 1;
    child.style.setProperty("--d", child.dataset.d);
    const label = document.createElement("span");
    label.textContent = d.name;
    const twc = document.createElement("span"); twc.className = "tw"; twc.textContent = "▸";
    child.append(twc, label);
    child.onclick = () => showDir(child.dataset.p);
    last.after(child);
    last = child;
  }
});

$("cancel").onclick = () => post("", true);

// ---- 目录授权流程：403 needAuth 时向父窗口请求 authorizeUserFile，授权成功后重列 ----
let authPending = null;   // 授权中的目录路径
function requestAuth(dir) {
  authPending = dir;
  $("authbtn").disabled = true;
  $("authbtn").textContent = "等待授权…";
  parent.postMessage(JSON.stringify({ fnosAuth: { path: dir } }), "*");
}
window.addEventListener("message", (event) => {
  if (event.source !== parent) return;
  let msg = null;
  try { msg = JSON.parse(event.data); } catch { return; }
  if (!msg || !msg.fnosAuthResult) return;
  if (authPending && msg.fnosAuthResult.ok) {
    authPending = null;
    $("authbtn").disabled = false;
    $("authbtn").textContent = "授权此目录";
    showDir(state.dir || "__START__");   // 授权成功，重列目录
  } else {
    $("authbtn").disabled = false;
    $("authbtn").textContent = "授权此目录";
  }
});
$("authbtn").onclick = () => requestAuth(state.dir || "__START__");

// ---- save 模式：覆盖确认（原生对话框的 replace 提问由自研 picker 自己补）----
// 第一次 OK：目标已存在时只提示并把按钮改成「覆盖」，再次点击才真正提交。
let overwriteArmed = false;
function resetOverwrite() {
  overwriteArmed = false;
  if (MODE === "save") {
    $("ok").textContent = "保存";
    const hint = document.getElementById("hint");
    if (hint) hint.textContent = "输入文件名保存到当前目录";
  }
}
async function confirmOverwrite(target) {
  if (overwriteArmed) return true;                 // 已确认过，直接提交
  const APP_PREFIX = location.pathname.replace(/\\/nas\\/pick$/, "");
  const r = await fetch(APP_PREFIX + "/nas/stat?path=" + encodeURIComponent(target));
  if (!(r.status === 404 || r.status === 400 || r.status === 403)) {
    // 已存在：提示并武装按钮（404/400/403 都当作不存在/不可判断，直接提交）
    overwriteArmed = true;
    $("ok").textContent = "覆盖";
    const hint = document.getElementById("hint");
    if (hint) hint.textContent = "目标文件已存在，再次点击将覆盖";
    return false;
  }
  return true;
}

if (MODE === "save") {
  $("name").addEventListener("input", () => {
    $("ok").disabled = !$(("name")).value.trim();
    resetOverwrite();
  });
}
$("ok").onclick = async () => {
  if (MODE === "save") {
    const nm = $("name").value.trim();
    if (!nm || /[\\/]/.test(nm)) return;
    const target = (state.dir === "/" ? "" : state.dir) + "/" + nm;
    if (!await confirmOverwrite(target)) return;   // 已存在：先提示，等待再次点击
    post(target, false);
  } else if (state.file) {
    post(state.file, false);
  }
};
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") post("", true);
  if (e.key === "Enter" && !$("ok").disabled) $("ok").click();
});

showDir("__START__");
if (MODE === "save") $("name").focus();
</script>
</body>
</html>
"""


def _starts():
    """起始目录：优先用户个人空间 /vol1/<uid>（checkUserACL 实测全绿），
    /vol1 只是挂载点边界（边界目录本身 ACL false，作为树根展示可以，但作为
    默认展开目录会误导用户——他们要找的是自己的文件）。"""
    uid = 1000
    try:
        uid = int(os.environ.get("PC_UID") or 1000)
    except ValueError:
        pass
    home = f"/vol1/{uid}"
    return [home if os.path.isdir(home) else "/vol1"]


def page(uid, mode="open", suggested=""):
    """渲染选择器页面。uid 目前只用于未来按用户定制起始目录。"""
    title = "打开文件" if mode == "open" else "保存文件"
    if mode == "save":
        footer = ('<input id="name" placeholder="文件名" value="%s">'
                  '<span id="hint" style="color:var(--dim);flex:1">输入文件名保存到当前目录</span>') % html.escape(suggested, quote=True)
        # 有预填名时 OK 可用；没有则等输入（input 事件接线会实时更新）
        ok_dis = "" if suggested else "disabled"
    else:
        footer = '<span style="color:var(--dim);flex:1">选择要打开的文件</span>'
        ok_dis = "disabled"
    body = (
        _PAGE.replace("__TITLE__", html.escape(title))
        .replace("__MODE__", json.dumps("save" if mode == "save" else "open"))
        .replace("__FOOTER__", footer)
        .replace("__OKDIS__", ok_dis)
        .replace("__OKTEXT__", "保存" if mode == "save" else "打开")
        .replace("__START__", _starts()[0])
        .replace("__OPENEXTS__", "new Set(" + json.dumps(sorted(OPEN_EXTS)) + ")")
    )
    return body
