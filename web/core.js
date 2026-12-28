/* 听书 · AudioBook Web —— 核心：API 封装 / 全局状态 S / 工具 / 主题
 * 由原 app.js 拆分（阶段 5.2）；经典脚本共享全局作用域，按 index.html 顺序加载。
 */

/* 听书 · AudioBook Web —— 主应用
 *
 * 书架 / 阅读器 / KTV 高亮 / 设置 / 快捷键 / Media Session。
 * 播放引擎在 player.js（AudioBookPlayer）。
 */

"use strict";

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

const api = {
  async get(url) {
    const r = await fetch(url);
    if (!r.ok) throw new Error((await safeText(r)) || `HTTP ${r.status}`);
    return r.json();
  },
  async send(url, method, body) {
    const opts = { method };
    if (body !== undefined) {
      opts.headers = { "Content-Type": "application/json" };
      opts.body = JSON.stringify(body);
    }
    const r = await fetch(url, opts);
    if (!r.ok) throw new Error((await safeText(r)) || `HTTP ${r.status}`);
    return r.json();
  },
  async upload(url, file) {
    const fd = new FormData();
    fd.append("file", file, file.name);
    const r = await fetch(url, { method: "POST", body: fd });
    if (!r.ok) throw new Error((await safeText(r)) || `HTTP ${r.status}`);
    return r.json();
  },
};

async function safeText(r) {
  try {
    const t = await r.text();
    try { return JSON.parse(t).detail || t; } catch { return t; }
  } catch { return ""; }
}

/* ---------------- 全局状态 ---------------- */

const S = {
  settings: null,
  meta: null,
  library: [],
  book: null,          // 当前打开的书（含 chapters）
  bookId: null,
  chapter: 0,
  chunks: [],
  serverState: null,
  player: new AudioBookPlayer(),
  started: false,      // 本次打开是否已定位过播放起点
  suppressScrollUntil: 0,
  lastHighlight: -1,
  lastSentence: -1,
  lastPlayed: null,   // 书架「继续收听」浮层：{ id, title, pct }
  searchQuery: "",    // 书架搜索关键字
  editingBook: null,  // 正在编辑的书（BookInfo）
  sleepTimer: 0,
  toastTimer: 0,
  pollTimer: 0,
  importing: 0,
  errorShown: "",
  sessionLost: false,
};
window.__S = S; // 调试钩子

/* ---------------- 工具 ---------------- */

function toast(msg, isErr = false, ms = 3200) {
  const el = $("#toast");
  el.textContent = msg;
  el.className = "toast" + (isErr ? " err" : "");
  el.hidden = false;
  clearTimeout(S.toastTimer);
  S.toastTimer = setTimeout(() => { el.hidden = true; }, ms);
}

let loadingTimer = 0;
let loadingBaseSub = "";

/** 显示加载遮罩；sub 为副标题，自动追加「已耗时 Ns」计时 */
function showLoading(text, sub = "") {
  $("#loading-text").textContent = text;
  loadingBaseSub = sub;
  $("#loading-sub").textContent = sub;
  $("#loading-overlay").hidden = false;
  clearInterval(loadingTimer);
  const started = Date.now();
  loadingTimer = setInterval(() => {
    const sec = Math.floor((Date.now() - started) / 1000);
    if (sec <= 0) return;
    const subEl = $("#loading-sub");
    if (subEl) subEl.textContent = `${loadingBaseSub ? loadingBaseSub + " · " : ""}已耗时 ${sec}s`;
  }, 1000);
}
function hideLoading() {
  clearInterval(loadingTimer);
  loadingTimer = 0;
  $("#loading-overlay").hidden = true;
}

function fmtBytes(n) {
  if (n >= 1 << 30) return (n / (1 << 30)).toFixed(2) + " GB";
  if (n >= 1 << 20) return (n / (1 << 20)).toFixed(1) + " MB";
  if (n >= 1 << 10) return (n / (1 << 10)).toFixed(1) + " KB";
  return n + " B";
}

function fmtMs(ms) {
  const s = Math.round(ms / 1000);
  if (s < 60) return s + " 秒";
  const m = Math.floor(s / 60);
  if (m < 60) return `${m} 分 ${s % 60} 秒`;
  return `${Math.floor(m / 60)} 时 ${m % 60} 分`;
}

/* ---------------- 主题 ---------------- */

function applyTheme() {
  let themeId = S.settings?.theme || "dark";
  if (themeId === "auto") {
    // 跟随系统：亮色用 paper，暗色用 dark（系统偏好变化时由 init 里的 matchMedia 监听重调）
    const light = !!(window.matchMedia && window.matchMedia("(prefers-color-scheme: light)").matches);
    themeId = light ? "paper" : "dark";
  }
  const themes = S.meta?.themes || [];
  const t = themes.find((x) => x.id === themeId) || themes[0];
  if (!t) return;
  const root = document.documentElement.style;
  root.setProperty("--bg", t.bg);
  root.setProperty("--panel", t.panel);
  root.setProperty("--text", t.text);
  root.setProperty("--dim", t.dim);
  root.setProperty("--accent", t.accent);
  root.setProperty("--hot", t.hot);
  root.setProperty("--sentence-bg", t.sentenceBg);
  root.setProperty("--field-bg", t.fieldBg);
  root.setProperty("--field-border", t.fieldBorder);
  document.querySelector('meta[name="theme-color"]')?.setAttribute("content", t.bg);
}

function applyTypography() {
  const s = S.settings;
  if (!s) return;
  const root = document.documentElement.style;
  root.setProperty("--font-size", s.fontSize + "px");
  root.setProperty("--line-height", String(s.lineHeight));
  root.setProperty("--margin", s.margin + "px");
  root.setProperty("--reader-font", s.serif
    ? 'Georgia, "Times New Roman", "Noto Serif CJK SC", "Songti SC", "SimSun", serif'
    : 'system-ui, -apple-system, "Segoe UI", "Noto Sans CJK SC", "PingFang SC", "Microsoft YaHei", sans-serif');
}
