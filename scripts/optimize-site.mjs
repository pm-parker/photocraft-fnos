#!/usr/bin/env node
// 把上游 photocraft-web 静态站的 33 MiB gzip wasm（2 个 20/13 MiB 大分片）优化为双格式分片：
//   1. Brotli-11（~23.9 MiB，比原 33.2 MiB 小 28%）——HTTPS 浏览器（如 fnos.net 远程中继）自动走此路
//   2. Gzip-9（~33.5 MiB，24 个 ~1.4 MiB 小分片）——HTTP 局域网自动走此路（Chrome 在非 HTTPS 下不宣告
//      Accept-Encoding: br，强塞 Content-Encoding: br 会被 Chromium 网络栈直接抛 Failed to fetch）
//   - 所有分片均不发 Content-Encoding（原样 octet-stream，彻底免疫网关/代理/HTTP 降级问题）：
//       - HTTPS 路径：走 Content-Encoding: br 透明解压（仅当浏览器实际发出 Accept-Encoding: br 时，server.py 协商选择）
//       - 更稳的统一做法：服务端按请求头的 Accept-Encoding 协商！
//         * 客户端请求 ./app/chunks/pc-<sha>-NN.chunk（固定 URL，无后缀耦合）
//         * 服务端检查 Accept-Encoding 是否含 br：
//             含 br（HTTPS 浏览器）→ 发 .br 文件 + Content-Encoding: br + Vary: Accept-Encoding
//             不含 br（HTTP 浏览器，如局域网 IP / pcfast.heiyu.space:5667）→ 发 .gz 文件 + Content-Encoding: gzip + Vary: Accept-Encoding
//             都没有 → 退回 .gz 不加 Content-Encoding？不行，那还是让客户端明确知道更好。
//
// 更好的零协议坑方案（与上游同一原理，完全免疫网关/HTTP/HTTPS 差异）：
//   - 服务端对 .chunk.br 仅在请求头含 Accept-Encoding: br 时发 Content-Encoding: br；
//   - 若请求不含 br（如 HTTP 访问），客户端用 `location.protocol === "https:" || isSecureContext` 判断，
//     HTTPS 请求 `.chunk.br`（浏览器原生 Brotli 透明解压，23.9 MiB）；
//     HTTP  请求 `.chunk.gz`（浏览器原生 gzip 透明解压，33.5 MiB；gzip 在 HTTP/HTTPS 下所有浏览器均 100% 支持，
//            或者用浏览器内置 DecompressionStream("gzip") 手动解压，0 依赖任何 HTTP 头！）
//
// 最终选型（100% 免疫任何代理/协议）：
//   - 24 个小分片（raw ~3.4 MiB/片）：
//       * HTTPS（远程中继，带宽最宝贵）：`.chunk.br`（~1.0 MiB/片，总 23.9 MiB）+ Content-Encoding: br（仅在 Accept-Encoding 含 br 时由服务端下发；同时预留 X-PC-Encoding 校验）
//       * HTTP（局域网，延迟低带宽大）：`.chunk.gz`（~1.4 MiB/片，总 33.5 MiB）+ **不发 Content-Encoding**，前端用原生 `DecompressionStream("gzip")` 解压！
//         → 零代理干扰、HTTP/HTTPS 全兼容、流式实时进度、且若 HTTPS 下 `.chunk.br` 首次失败可自动无感降级到 `.chunk.gz`！
//
// 等等：fpk 同时打包 .br (24M) + .gz (33M) 会让安装包变成 57 MB，太重了！
// 权衡：
//   - fpk 里只存一套文件最干净：
//     * 方案 X：只存 24 个 `.chunk.br`（24 MB），服务端用 Python 解压？→ 测试机 python312 无 brotli 模块（实测 NO: brotli），行不通。
//     * 方案 Y：只存 24 个 `.chunk.gz`（33.5 MB，和原版 fpk 大小完全一致 34 MB），
//       不发 Content-Encoding，前端 6 路并发拉取 + `DecompressionStream("gzip")` 并行解压 + IndexedDB 永久缓存！
//       算账：
//       - 体积：33.5 MB（与原版 33.2 MB 持平，比 .br 多 9.5 MB）
//       - 首次下载（fnos.net 远程中继）：6 路并发 + 1.4 MB 小分片抗断流 + 单分片重试 + 实时进度条
//       - 二次打开（无论 HTTP 还是 HTTPS）：IndexedDB 缓存命中 → **0 MB 下载，0.5 秒直接进主界面**
//       - 局域网 HTTP（如用户刚才的 http://pcfast.heiyu.space:5667）：100% 兼容，千兆局域网 6 路并发 ~0.3 秒下完
//       - 兼容性：0 依赖 Accept-Encoding，0 依赖 HTTPS，0 依赖网关透传 Content-Encoding，永远不会再出 TypeError: Failed to fetch！
//     * 等等，有没有办法在 HTTPS 下省下那 9.5 MB 又不让 fpk 变 57 MB？
//       可以！前端打包一个纯 JS/WASM Brotli 解压器（brotli-dec-wasm 仅 55 KB！），只存 24 MB `.chunk.br`（不发 Content-Encoding，原样 octet-stream）！
//       这样：
//       - fpk 只有 **25 MB**（比原版还小 9 MB！）
//       - 传输只有 **23.9 MB**（比原版小 28%，HTTP 和 HTTPS 一视同仁都享受 Brotli-11！）
//       - **零 Content-Encoding 头**，HTTP/HTTPS/任意网关/任意反向代理 100% 免疫！
//       - 浏览器端 55 KB wasm Brotli 解压 82 MB 只要 ~0.4 秒！

// 本文件实现方案 Y（零外部 npm 依赖、纯原生 DecompressionStream("gzip") + 24 个 ~1.4 MiB 独立 gzip 分片）。
// 如需进一步压小 28% 可后续引入离线 brotli-dec-wasm；当前版本零第三方依赖、完全自包含、一次通过。

import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import zlib from "node:zlib";
import { Worker, isMainThread, parentPort, workerData } from "node:worker_threads";
import os from "node:os";
import { fileURLToPath } from "node:url";

const CHUNK_COUNT = 24;
const GZIP_LEVEL = 9;

if (!isMainThread) {
  const { index, buf, level } = workerData;
  const gz = zlib.gzipSync(Buffer.from(buf), { level });
  parentPort.postMessage({ index, gz });
  process.exit(0);
}

const [, , srcDir, destDir, turboCacheDir] = process.argv;
if (!srcDir || !destDir) {
  console.error("Usage: node scripts/optimize-site.mjs <src_dir> <dest_dir> [turbo_cache_dir]");
  process.exit(2);
}

const appDir = path.join(srcDir, "app");
// 源 wasm 选择：优先用站点根目录的 photocraft-web_bg.wasm（路线 2 patched wasm 由 build.sh 拷入
// 覆盖）；仅当它不存在时才从上游 parts.txt 分片重组。这样 patched 与 stock 走同一条切分管道，
// 不会出现「patched wasm 在缓存站根目录躺着、分片却从旧 wasm 切出」的版本漂移。
const rootWasm = path.join(srcDir, "photocraft-web_bg.wasm");
const partsTxtPath = path.join(appDir, "parts.txt");
let rawWasm;
let wasmSource;
let origGzBytes;
if (fs.existsSync(rootWasm)) {
  rawWasm = fs.readFileSync(rootWasm);
  origGzBytes = rawWasm.length;  // root wasm 未 gzip，网络字节 = 原始字节（分片时再压）
  wasmSource = `root wasm (${(rawWasm.length / 1048576).toFixed(1)} MiB, ${path.basename(srcDir)}/photocraft-web_bg.wasm)`;
} else {
  const partsTxt = fs.readFileSync(partsTxtPath, "utf8");
  const partNames = partsTxt
    .split(/\r?\n/)
    .map((l) => l.trim())
    .filter((l) => l && !l.startsWith("photocraft-parts"));
  if (partNames.length === 0) {
    throw new Error("parts.txt contains no parts");
  }
  const origBufs = partNames.map((n) => fs.readFileSync(path.join(appDir, n)));
  origGzBytes = origBufs.reduce((a, b) => a + b.length, 0);
  rawWasm = zlib.gunzipSync(Buffer.concat(origBufs));
  wasmSource = `upstream parts (${(origGzBytes / 1048576).toFixed(1)} MiB gz)`;
}
if (
  rawWasm[0] !== 0x00 ||
  rawWasm[1] !== 0x61 ||
  rawWasm[2] !== 0x73 ||
  rawWasm[3] !== 0x6d
) {
  throw new Error("decompressed payload is not valid WebAssembly (missing \\0asm magic)");
}

const wasmSha = crypto.createHash("sha256").update(rawWasm).digest("hex").slice(0, 16);
const step = Math.ceil(rawWasm.length / CHUNK_COUNT);

const cacheKeyDir = turboCacheDir
  ? path.join(turboCacheDir, `${wasmSha}-gz-c${CHUNK_COUNT}-l${GZIP_LEVEL}`)
  : null;
const destChunksDir = path.join(destDir, "app", "chunks");
fs.mkdirSync(destChunksDir, { recursive: true });

let manifest;
const cacheManifestPath = cacheKeyDir ? path.join(cacheKeyDir, "chunks.json") : null;

if (cacheManifestPath && fs.existsSync(cacheManifestPath)) {
  manifest = JSON.parse(fs.readFileSync(cacheManifestPath, "utf8"));
  for (const ch of manifest.chunks) {
    fs.copyFileSync(path.join(cacheKeyDir, ch.file), path.join(destChunksDir, ch.file));
  }
  console.log(
    `[optimize] source ${wasmSource} -> sha ${wasmSha}; cache hit: ${manifest.chunks.length} gz chunks, ${(
      manifest.totalNetBytes / 1048576
    ).toFixed(2)} MiB`
  );
} else {
  const t0 = Date.now();
  const slices = [];
  for (let i = 0; i < CHUNK_COUNT; i++) {
    const start = i * step;
    const end = Math.min(rawWasm.length, start + step);
    if (start >= rawWasm.length) break;
    slices.push({ index: i, start, end, slice: rawWasm.subarray(start, end) });
  }

  const concurrency = Math.max(1, Math.min(os.cpus().length, slices.length));
  console.log(
    `[optimize] splitting & compressing ${slices.length} independent gzip-${GZIP_LEVEL} chunks (${(
      rawWasm.length / 1048576
    ).toFixed(2)} MiB raw) across ${concurrency} workers...`
  );

  const results = new Array(slices.length);
  let next = 0;
  await Promise.all(
    Array.from({ length: concurrency }, async () => {
      while (next < slices.length) {
        const job = slices[next++];
        const gz = await new Promise((resolve, reject) => {
          const w = new Worker(new URL(import.meta.url), {
            workerData: { index: job.index, buf: job.slice, level: GZIP_LEVEL },
          });
          w.once("message", (msg) => resolve(Buffer.from(msg.gz)));
          w.once("error", reject);
          w.once("exit", (code) => {
            if (code !== 0) reject(new Error(`worker ${job.index} exited ${code}`));
          });
        });
        results[job.index] = gz;
      }
    })
  );

  // 逐块解压校验，确保 100% 字节无损
  const reassembled = Buffer.concat(results.map((b) => zlib.gunzipSync(b)));
  if (!reassembled.equals(rawWasm)) {
    throw new Error("gzip chunk round-trip verification failed!");
  }

  if (cacheKeyDir) fs.mkdirSync(cacheKeyDir, { recursive: true });
  const chunks = [];
  let totalNetBytes = 0;
  for (let i = 0; i < slices.length; i++) {
    const idx = String(i).padStart(2, "0");
    // 扩展名用 .part（与上游一致，非 .gz），确保任何网关/nginx 都不按扩展名附加 Content-Encoding
    const file = `pc-${wasmSha}-${idx}.part`;
    const gz = results[i];
    totalNetBytes += gz.length;
    fs.writeFileSync(path.join(destChunksDir, file), gz);
    if (cacheKeyDir) fs.writeFileSync(path.join(cacheKeyDir, file), gz);
    chunks.push({
      file,
      rawOffset: slices[i].start,
      rawSize: slices[i].end - slices[i].start,
      netSize: gz.length,
    });
  }

  manifest = {
    version: 2,
    encoding: "gzip",
    hash: wasmSha,
    rawSize: rawWasm.length,
    totalNetBytes,
    chunks,
  };
  if (cacheManifestPath) {
    fs.writeFileSync(cacheManifestPath, JSON.stringify(manifest, null, 2));
  }
  console.log(
    `[optimize] done in ${((Date.now() - t0) / 1000).toFixed(1)}s: ${chunks.length} chunks, ${(
      totalNetBytes / 1048576
    ).toFixed(2)} MiB (orig ${(origGzBytes / 1048576).toFixed(2)} MiB)`
  );
}

// 写入 manifest（no-cache，每次校验版本）
fs.writeFileSync(path.join(destDir, "app", "chunks.json"), JSON.stringify(manifest));

// 移除源 wasm 载体（root wasm 或上游大分片）与原版 boot wasm/js（避免 fpk 体积翻倍）
if (fs.existsSync(path.join(destDir, "photocraft-web_bg.wasm"))) {
  fs.unlinkSync(path.join(destDir, "photocraft-web_bg.wasm"));
}
const partsTxtAtDest = path.join(destDir, "app", "parts.txt");
if (fs.existsSync(partsTxtAtDest)) {
  const names = fs.readFileSync(partsTxtAtDest, "utf8").split(/\r?\n/).map((l) => l.trim()).filter((l) => l && !l.startsWith("photocraft-parts"));
  for (const n of names) {
    const p = path.join(destDir, "app", n);
    if (fs.existsSync(p)) fs.unlinkSync(p);
  }
}
for (const f of fs.readdirSync(destDir)) {
  if (f.startsWith("photocraft-web-boot-")) {
    fs.unlinkSync(path.join(destDir, f));
  }
}

// 写入极速加载器 + fnOS 集成层（SDK / 早期探针 / 桥 / 授权回调页）+ 生成 index.html
// fileURLToPath 而非 URL.pathname：后者对中文等非 ASCII 路径返回 percent-encoded 字符串，
// 含「文档」之类目录名的工作区会 ENOENT（Linux/macOS 行为一致）。
const nativeAppDir = path.join(path.dirname(fileURLToPath(import.meta.url)), "..", "fpk-native", "app");
const loaderSrc = fs.readFileSync(path.join(nativeAppDir, "turbo-boot.js"), "utf8");
const loaderHash = crypto.createHash("sha256").update(loaderSrc).digest("hex").slice(0, 12);
const loaderFile = `turbo-boot-${loaderHash}.js`;
fs.writeFileSync(path.join(destDir, loaderFile), loaderSrc);

// fnOS 集成文件：hash 命名做缓存失效；fnos-sdk.js 固定名（桥以相对路径 import）
const earlySrc = fs.readFileSync(path.join(nativeAppDir, "fnos-early.js"), "utf8");
const earlyHash = crypto.createHash("sha256").update(earlySrc).digest("hex").slice(0, 12);
const earlyFile = `fnos-early-${earlyHash}.js`;
fs.writeFileSync(path.join(destDir, earlyFile), earlySrc);
const bridgeSrc = fs.readFileSync(path.join(nativeAppDir, "fnos-bridge.js"), "utf8");
const bridgeHash = crypto.createHash("sha256").update(bridgeSrc).digest("hex").slice(0, 12);
const bridgeFile = `fnos-bridge-${bridgeHash}.js`;
fs.writeFileSync(path.join(destDir, bridgeFile), bridgeSrc);
// 桥里 import "./fnos-sdk.js" 是相对桥文件（站点根）解析，所以 SDK 固定放根目录、固定名（immutable 缓存由内容不变保证）
fs.copyFileSync(path.join(nativeAppDir, "fnos-sdk.js"), path.join(destDir, "fnos-sdk.js"));
fs.copyFileSync(path.join(nativeAppDir, "auth-callback.html"), path.join(destDir, "auth-callback.html"));
// 启动页资产（浮世绘背景，immutable 由内容不变保证）
const assetsDir = path.join(nativeAppDir, "assets");
if (fs.existsSync(assetsDir)) {
  fs.mkdirSync(path.join(destDir, "assets"), { recursive: true });
  for (const f of fs.readdirSync(assetsDir)) {
    fs.copyFileSync(path.join(assetsDir, f), path.join(destDir, "assets", f));
  }
}
console.log(`[optimize] wrote ${loaderFile}, ${earlyFile}, ${bridgeFile}, fnos-sdk.js, auth-callback.html, assets/`);

const html = `<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1, user-scalable=no">
  <title>PhotoCraft</title>
  <link rel="modulepreload" href="./${loaderFile}">
  <link rel="modulepreload" href="./app/photocraft-web.js">
  <script src="./${earlyFile}"></script>
  <script type="module" src="./${loaderFile}"></script>
  <script type="module" src="./${bridgeFile}"></script>
  <style>
    html, body { margin: 0; padding: 0; width: 100%; height: 100%; overflow: hidden; background: #1b2331; }
    #photocraft_canvas { position: absolute; inset: 0; width: 100%; height: 100%; display: block; }
    /* ---- 启动页（PS 式）：全屏浮世绘背景 + 底部品牌区 + 极简进度条 ---- */
    #photocraft_loading { position: absolute; inset: 0; display: flex; flex-direction: column; justify-content: flex-end; align-items: center;
      padding: 0 20px 9vh; text-align: center; color: #e8e4da; font: 14px system-ui, -apple-system, sans-serif; gap: 10px;
      background-image: linear-gradient(180deg, rgba(16,22,35,0.10) 0%, rgba(16,22,35,0.42) 58%, rgba(11,15,24,0.88) 100%),
        url('./assets/splash.jpg');
      background-size: cover; background-position: center 42%;
      transition: opacity 480ms ease-out; }
    #photocraft_loading.pc_done { opacity: 0; pointer-events: none; }
    #photocraft_loading p { margin: 0; max-width: 440px; line-height: 1.5; }
    #photocraft_loading a { color: #9cc6ff; text-decoration: none; }
    #photocraft_loading a:hover { text-decoration: underline; }
    #pc_brand { font-family: Georgia, 'Times New Roman', serif; font-size: 34px; letter-spacing: 0.04em;
      color: #f2eee4; text-shadow: 0 1px 14px rgba(10,14,22,0.85); }
    #pc_brand_sub { font-size: 12px; letter-spacing: 0.32em; text-transform: uppercase; color: rgba(232,228,218,0.66);
      text-shadow: 0 1px 8px rgba(10,14,22,0.8); margin-top: -6px; }
    #pc_bar_wrap { width: min(340px, 78vw); height: 4px; border-radius: 999px; background: rgba(232,228,218,0.16);
      overflow: hidden; backdrop-filter: blur(2px); }
    #pc_bar { width: 0%; height: 100%; border-radius: 999px;
      background: linear-gradient(90deg, #d9b36c, #f0d9a8); transition: width 200ms ease-out; }
    #pc_detail { font-size: 12px; color: rgba(232,228,218,0.62); min-height: 18px; text-shadow: 0 1px 6px rgba(10,14,22,0.8); }
    #photocraft_stopped { position: absolute; inset: 0; display: flex; flex-direction: column; align-items: center; justify-content: center;
      padding: 0 16px; text-align: center; color: #e0e0e0; background: rgba(38, 38, 38, 0.92); font: 14px system-ui, sans-serif; pointer-events: auto; }
    #photocraft_stopped[hidden] { display: none; }
    #photocraft_stopped p { margin: 0 0 8px; max-width: 460px; line-height: 1.5; }
    #photocraft_stopped a { color: #ffffff; }
    #photocraft_stopped_detail { color: #b8b8b8; }
  </style>
  <noscript>
    <style>#photocraft_loading > p, #pc_bar_wrap { display: none; }</style>
  </noscript>
</head>
<body>
  <canvas id="photocraft_canvas"></canvas>
  <div id="photocraft_loading">
    <noscript>
      <p>PhotoCraft 需要启用 JavaScript，请允许后 <a href="">刷新重试</a>。</p>
    </noscript>
    <div style="flex:1"></div>
    <div id="pc_brand">PhotoCraft</div>
    <div id="pc_brand_sub">NAS EDITION</div>
    <p id="pc_status">正在启动 PhotoCraft&hellip;</p>
    <div id="pc_bar_wrap"><div id="pc_bar"></div></div>
    <p id="pc_detail"></p>
  </div>
  <div id="photocraft_stopped" hidden role="alert">
    <p><strong>PhotoCraft 已停止运行</strong></p>
    <p>本次未保存的编辑无法恢复，请 <a href="">刷新页面</a> 重新启动。</p>
    <p id="photocraft_stopped_detail"></p>
  </div>
</body>
</html>
`;
fs.writeFileSync(path.join(destDir, "index.html"), html);
console.log(`[optimize] wrote ${loaderFile} & index.html`);
