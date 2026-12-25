// PhotoCraft fnOS 极速加载器（v3：zstd 分片 + PS 式启动页）
// 针对 NAS 局域网 HTTP + 远程中继（fnos.net）高延迟/偶发断流场景优化：
//   1. IndexedDB 持久化缓存已解压的 WebAssembly（按版本 hash 索引）：二次打开 0 网络流量、秒级进主界面
//   2. 分片独立压缩（优先 zstd：37MB→18MB，远程加载减半；老包 gzip 兼容），原样 octet-stream，无 Content-Encoding 头
//   3. 6 路并发下载 + 每片独立流式解压（DecompressionStream），下载完成瞬间解压也已就绪
//   4. 单分片失败独立指数退避重试（最多 5 次），不再因偶发抖动重下全部数据
//   5. 实时进度条 + 速率 + 分片计数；启动完成后启动页淡出（PS 式转场）

const DB_NAME = "photocraft-fnos-cache";
const STORE_NAME = "wasm";
const CONCURRENCY = 6;
const MAX_RETRIES = 5;
const FMT_DECOMPRESS = {
  zstd: () => new DecompressionStream("zstd"),
  gzip: () => new DecompressionStream("gzip"),
};

const $status = () => document.querySelector("#pc_status");
const $bar = () => document.querySelector("#pc_bar");
const $detail = () => document.querySelector("#pc_detail");

function setProgress(pct, statusText, detailText) {
  const b = $bar();
  if (b && pct !== null) b.style.width = `${Math.max(0, Math.min(100, pct)).toFixed(1)}%`;
  const s = $status();
  if (s && statusText !== undefined) s.textContent = statusText;
  const d = $detail();
  if (d && detailText !== undefined) d.textContent = detailText;
}

function showFatal(msg) {
  const wrap = document.querySelector("#photocraft_loading");
  if (!wrap) return;
  wrap.replaceChildren();
  const p = document.createElement("p");
  p.append(`${msg} `);
  const a = document.createElement("a");
  a.href = "";
  a.textContent = "点击重试";
  p.append(a);
  wrap.append(p);
}

// ---- IndexedDB：持久化已解压的 wasm（无痕模式或受限 iframe 下自动静默降级）----
function openDB() {
  return new Promise((resolve) => {
    if (!("indexedDB" in window)) return resolve(null);
    try {
      const req = indexedDB.open(DB_NAME, 1);
      req.onupgradeneeded = () => {
        if (!req.result.objectStoreNames.contains(STORE_NAME)) {
          req.result.createObjectStore(STORE_NAME);
        }
      };
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => resolve(null);
    } catch {
      resolve(null);
    }
  });
}

async function idbGet(db, key) {
  if (!db) return null;
  return new Promise((resolve) => {
    try {
      const tx = db.transaction(STORE_NAME, "readonly");
      const req = tx.objectStore(STORE_NAME).get(key);
      req.onsuccess = () => resolve(req.result || null);
      req.onerror = () => resolve(null);
    } catch {
      resolve(null);
    }
  });
}

async function idbPutAndPrune(db, keepKey, value) {
  if (!db) return;
  try {
    const tx = db.transaction(STORE_NAME, "readwrite");
    const store = tx.objectStore(STORE_NAME);
    store.put(value, keepKey);
    const keysReq = store.getAllKeys();
    keysReq.onsuccess = () => {
      for (const k of keysReq.result || []) {
        if (k !== keepKey) store.delete(k);
      }
    };
  } catch {
    // 配额不足等静默忽略
  }
}

async function decompBytes(gzBuf, expectedRawSize, format) {
  if (DecompressionStream === undefined) {
    throw new Error("当前浏览器不支持 DecompressionStream，请升级浏览器");
  }
  const make = FMT_DECOMPRESS[format];
  if (!make) throw new Error(`未知压缩格式 ${format}`);
  const ds = make();
  const writer = ds.writable.getWriter();
  const writePromise = writer.write(gzBuf).then(() => writer.close());

  const out = new Uint8Array(expectedRawSize);
  const reader = ds.readable.getReader();
  let offset = 0;
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    if (offset + value.byteLength > out.byteLength) {
      throw new Error(`解压溢出 (${offset + value.byteLength} > ${out.byteLength})`);
    }
    out.set(value, offset);
    offset += value.byteLength;
  }
  await writePromise;
  if (offset !== expectedRawSize) {
    throw new Error(`解压长度不匹配 (${offset} != ${expectedRawSize})`);
  }
  return out;
}

// ---- 单分片下载 + 校验字节数 + 解压 + 自动重试 ----
async function fetchAndDecompressChunk(chunk, onDelta) {
  const url = `./app/chunks/${chunk.file}`;
  const format = chunk.format || "gzip"; // 老包无 format 字段 = gzip，向前兼容
  let lastErr;
  for (let attempt = 0; attempt < MAX_RETRIES; attempt++) {
    let reported = 0;
    try {
      const resp = await fetch(url, {
        cache: attempt === 0 ? "force-cache" : "reload",
      });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);

      // 按压缩体积准确分配，流式读取并实时更新进度条
      const gz = new Uint8Array(chunk.netSize);
      let offset = 0;

      if (resp.body && resp.body.getReader) {
        const reader = resp.body.getReader();
        while (true) {
          const { done, value } = await reader.read();
          if (done) break;
          if (offset + value.byteLength > gz.byteLength) {
            throw new Error(`分片超长 (${offset + value.byteLength} > ${gz.byteLength})`);
          }
          gz.set(value, offset);
          offset += value.byteLength;
          onDelta(value.byteLength);
          reported += value.byteLength;
        }
      } else {
        const buf = new Uint8Array(await resp.arrayBuffer());
        if (buf.byteLength !== chunk.netSize) {
          throw new Error(`大小不匹配 (${buf.byteLength} != ${chunk.netSize})`);
        }
        gz.set(buf);
        offset = buf.byteLength;
        onDelta(buf.byteLength);
        reported = buf.byteLength;
      }

      if (offset !== chunk.netSize) {
        throw new Error(`传输中断 (${offset} / ${chunk.netSize})`);
      }
      // 校验魔数：zstd 28 b5 2f fd / gzip 1f 8b
      const magic = format === "zstd" ? [0x28, 0xb5, 0x2f, 0xfd] : [0x1f, 0x8b];
      for (let i = 0; i < magic.length; i++) {
        if (gz[i] !== magic[i]) {
          throw new Error(`非 ${format} 分片（魔数 ${gz.slice(0, 4).join(",")}）`);
        }
      }

      // 立即在并发 worker 内完成该分片解压，与其它分片网络 I/O 重叠
      return await decompBytes(gz, chunk.rawSize, format);
    } catch (err) {
      lastErr = err;
      if (reported > 0) onDelta(-reported);
      const waitMs = Math.min(4000, 400 * Math.pow(2, attempt));
      await new Promise((r) => setTimeout(r, waitMs));
    }
  }
  throw new Error(`分片 ${chunk.file} 下载失败: ${lastErr}`);
}

async function downloadAllChunks(manifest) {
  const full = new Uint8Array(manifest.rawSize);
  const totalNet = manifest.totalNetBytes;
  const totalMiB = (totalNet / 1048576).toFixed(1);
  let loadedNet = 0;
  let doneCount = 0;
  const t0 = performance.now();

  const updateUI = () => {
    const elapsed = Math.max(0.05, (performance.now() - t0) / 1000);
    const pct = (loadedNet / totalNet) * 90;
    const mb = (loadedNet / 1048576).toFixed(1);
    const speed = (loadedNet / 1048576 / elapsed).toFixed(2);
    setProgress(
      pct,
      "正在准备画布…",
      `${mb} / ${totalMiB} MB · ${speed} MB/s · 分片 ${doneCount}/${manifest.chunks.length}`
    );
  };

  let cursor = 0;
  const workers = Array.from({ length: Math.min(CONCURRENCY, manifest.chunks.length) }, async () => {
    while (cursor < manifest.chunks.length) {
      const ch = manifest.chunks[cursor++];
      const rawBytes = await fetchAndDecompressChunk(ch, (delta) => {
        loadedNet = Math.max(0, loadedNet + delta);
        updateUI();
      });
      full.set(rawBytes, ch.rawOffset);
      doneCount++;
      updateUI();
    }
  });
  await Promise.all(workers);

  if (full[0] !== 0x00 || full[1] !== 0x61 || full[2] !== 0x73 || full[3] !== 0x6d) {
    throw new Error("拼装结果不是有效的 WebAssembly");
  }
  return full;
}

async function main() {
  try {
    setProgress(2, "正在检查本地缓存…", "");
    const [manifestResp, appMod, db] = await Promise.all([
      fetch("./app/chunks.json", { cache: "no-cache" }),
      import("./app/photocraft-web.js"),
      openDB(),
    ]);
    if (!manifestResp.ok) throw new Error(`chunks.json HTTP ${manifestResp.status}`);
    const manifest = await manifestResp.json();
    const cacheKey = `wasm-${manifest.hash}`;

    let wasmBytes = await idbGet(db, cacheKey);
    const fromCache = wasmBytes instanceof Uint8Array && wasmBytes.byteLength === manifest.rawSize;

    if (fromCache) {
      setProgress(92, "命中本地缓存，正在启动…", `已省去 ${(manifest.totalNetBytes / 1048576).toFixed(1)} MB 下载`);
    } else {
      wasmBytes = await downloadAllChunks(manifest);
      setProgress(92, "正在编译并启动 PhotoCraft…", "正在写入本地缓存，下次打开将秒进");
      idbPutAndPrune(db, cacheKey, wasmBytes);
    }

    const wasmResp = new Response(wasmBytes, {
      headers: { "Content-Type": "application/wasm" },
    });
    const wasm = await appMod.default({ module_or_path: wasmResp });
    setProgress(100, "启动完成", "");
    // PS 式转场：主界面已可接管，启动页淡出后移除
    const splash = document.querySelector("#photocraft_loading");
    if (splash) {
      splash.classList.add("pc_done");
      setTimeout(() => splash.remove(), 520);
    }
    window.wasmBindings = appMod;
    window.__pcEngineReady = true; // e2e-fnos.py 等 appMod.default() 完成（wasm-bindgen 初始化成功即视为就绪）
    dispatchEvent(new CustomEvent("TrunkApplicationStarted", { detail: { wasm } }));
  } catch (err) {
    console.error("photocraft turbo-boot failed:", err);
    showFatal(`PhotoCraft 加载失败：${err && err.message ? err.message : err}`);
  }
}

main();
