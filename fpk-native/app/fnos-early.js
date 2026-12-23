// PhotoCraft fnOS 集成：早期探针（classic script，必须在 wasm 主程序加载前同步执行）
// 作用：记录上游 eframe 实际注册 drag/drop 监听器的目标（canvas / document / window），
//       让 fnos-bridge.js 能把 NAS 文件以「合成拖放事件」精准投递到同一目标，
//       不改动上游任何 wasm/JS，也不重复触发（双目标注册时只投一次）。
// 原理：eframe 启动时用 addEventListener 注册 dragover/drop；我们只做记录，不拦截、不改写。
(function () {
  "use strict";
  if (window.__pcFnos) return;

  var store = (window.__pcFnos = {
    dropTarget: null,
    types: [],
    patched: false,
  });

  function describe(el) {
    if (!el) return "null";
    if (el === window) return "window";
    if (el === document) return "document";
    if (el.nodeType === 1) return el.tagName.toLowerCase() + (el.id ? "#" + el.id : "");
    return String(el);
  }

  function isDragType(t) {
    return t === "drop" || t === "dragover" || t === "dragenter" || t === "dragleave";
  }

  var orig = EventTarget.prototype.addEventListener;
  EventTarget.prototype.addEventListener = function (type, listener, options) {
    if (isDragType(type)) {
      store.types.push({ type: type, target: describe(this) });
      // drop 的注册目标即投递目标（eframe 用它读 dataTransfer.files）
      if (type === "drop" && !store.dropTarget) {
        store.dropTarget = this;
      }
    }
    return orig.call(this, type, listener, options);
  };
  store.patched = true;
})();
