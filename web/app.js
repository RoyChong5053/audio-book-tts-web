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

/* ---------------- 书架 ---------------- */

async function refreshLibrary() {
  S.library = await api.get("/api/library");
  renderLibrary();
  refreshStats();
}

function filteredLibrary() {
  const q = (S.searchQuery || "").trim().toLowerCase();
  if (!q) return S.library;
  return S.library.filter((info) =>
    (info.title || "").toLowerCase().includes(q) ||
    (info.author || "").toLowerCase().includes(q));
}

function renderLibrary() {
  const grid = $("#book-grid");
  grid.innerHTML = "";
  const items = filteredLibrary();
  const emptyEl = $("#shelf-empty");
  if (S.library.length === 0) {
    emptyEl.hidden = false;
    emptyEl.textContent = "书架是空的 —— 点「导入书籍」或把文件拖进来（TXT / Markdown / HTML / EPUB / PDF）";
  } else if (items.length === 0) {
    emptyEl.hidden = false;
    emptyEl.textContent = `没有匹配「${(S.searchQuery || "").trim()}」的书籍`;
  } else {
    emptyEl.hidden = true;
  }
  $("#shelf-count").textContent = S.library.length
    ? (items.length === S.library.length ? `${S.library.length} 本` : `${items.length}/${S.library.length} 本`)
    : "";
  const currentId = S.lastPlayed?.id || S.serverState?.bookId || null;
  for (const info of items) {
    const card = document.createElement("div");
    card.className = "book-card";
    const prog = info._progress || 0;

    const coverWrap = document.createElement("div");
    if (info.cover) {
      const img = document.createElement("img");
      img.className = "book-cover";
      img.loading = "lazy";
      img.src = `/api/book/${info.id}/cover`;
      img.onerror = () => { img.replaceWith(placeholder()); };
      coverWrap.appendChild(img);
    } else {
      coverWrap.appendChild(placeholder());
    }
    function placeholder() {
      const d = document.createElement("div");
      d.className = "book-cover-placeholder";
      // 每书独立配色：书名哈希定色相；封面显示首字
      let h = 0;
      for (const ch of info.title) h = (h * 31 + ch.codePointAt(0)) % 360;
      d.style.background = `linear-gradient(160deg, hsl(${h} 34% 27%), hsl(${(h + 42) % 360} 40% 13%))`;
      d.textContent = [...info.title][0] || "📖";
      return d;
    }

    const meta = document.createElement("div");
    meta.className = "book-meta";
    meta.innerHTML =
      `<div class="book-title"></div>` +
      `<div class="book-author"></div>` +
      `<div class="book-progress"><i></i></div>` +
      `<div class="book-pct"></div>`;
    meta.querySelector(".book-title").textContent = info.title;
    meta.querySelector(".book-author").textContent =
      [info.author, info.format ? info.format.toUpperCase() : "", `${info.chapters} 章`]
        .filter(Boolean).join(" · ");
    meta.querySelector(".book-progress i").style.width = prog + "%";
    meta.querySelector(".book-pct").textContent = prog > 0 ? `读到 ${prog}%` : "未读";

    const actions = document.createElement("div");
    actions.className = "book-actions";
    const edit = document.createElement("button");
    edit.className = "book-edit";
    edit.textContent = "编辑";
    edit.onclick = (e) => {
      e.stopPropagation();
      openBookEdit(info);
    };
    const del = document.createElement("button");
    del.className = "book-delete";
    del.textContent = "删除";
    del.onclick = async (e) => {
      e.stopPropagation();
      if (!confirm(`删除《${info.title}》？音频归档会保留在数据目录。`)) return;
      await api.send(`/api/book/${info.id}`, "DELETE");
      toast("已删除");
      if (S.lastPlayed?.id === info.id) {
        S.lastPlayed = null;
        localStorage.removeItem("abook-last");
      }
      refreshLibrary();
    };
    actions.append(edit, del);

    card.append(coverWrap, meta, actions);
    if (currentId && info.id === currentId) {
      card.classList.add("book-current");
      const badge = document.createElement("div");
      badge.className = "book-badge";
      badge.textContent = "▶ 继续收听";
      coverWrap.appendChild(badge);
    }
    card.onclick = () => openBook(info.id);
    grid.appendChild(card);
  }
  // 浮层指向的书已被删除则清掉
  if (S.lastPlayed && !S.library.some((b) => b.id === S.lastPlayed.id)) {
    S.lastPlayed = null;
    localStorage.removeItem("abook-last");
  }
  // 进度条：拉一次进度（轻量）
  loadProgresses(items);
  updateMiniPlayer();
}

async function loadProgresses(infos) {
  infos = infos || S.library;
  // 一次批量拉取全部进度（不再每本书一个请求，消除 N+1）
  let all = {};
  try {
    all = await api.get("/api/progress");
  } catch { /* 服务不可达：保持未读 */ }
  for (const info of infos) {
    const p = all[info.id];
    if (!p) { info._progress = 0; info._pctLabel = "未读"; continue; }
    // 大书初期比例 <1% 会被 floor 成 0，但已有位置不算未读
    const started = p.pc > 0 || p.c > 0 || p.s > 0 || p.co >= 0;
    info._progress = started ? Math.max(1, p.pc || 0) : 0;
    info._pctLabel = started ? (p.pc > 0 ? `读到 ${p.pc}%` : "读到 <1%") : "未读";
  }
  // 只重画进度条，避免整页闪
  const cards = $$(".book-card");
  infos.forEach((info, i) => {
    const card = cards[i];
    if (!card) return;
    card.querySelector(".book-progress i").style.width = (info._progress || 0) + "%";
    card.querySelector(".book-pct").textContent = info._pctLabel || "未读";
  });
}

/* ---------------- 书籍编辑 / 重新解析 ---------------- */

function openBookEdit(info) {
  S.editingBook = info;
  $("#book-edit-title").value = info.title || "";
  $("#book-edit-author").value = info.author || "";
  $("#book-edit-modal").hidden = false;
  $("#book-edit-title").focus();
}

async function saveBookEdit() {
  const info = S.editingBook;
  if (!info) return;
  const title = $("#book-edit-title").value.trim();
  const author = $("#book-edit-author").value.trim();
  if (!title) { toast("书名不能为空", true); return; }
  try {
    const updated = await api.send(`/api/book/${info.id}`, "PATCH", { title, author });
    $("#book-edit-modal").hidden = true;
    toast(`已保存：${updated.title}`);
    await refreshLibrary();
    if (S.bookId === info.id && S.book) {
      S.book.title = updated.title;
      S.book.author = updated.author;
      $("#reader-book-title").textContent = updated.title;
      setupMediaSession();
    }
    if (S.lastPlayed?.id === info.id) {
      S.lastPlayed.title = updated.title;
      localStorage.setItem("abook-last", JSON.stringify(S.lastPlayed));
      updateMiniPlayer();
    }
  } catch (e) {
    toast(e.message || "保存失败", true);
  }
}

async function reparseBook(info) {
  if (!info) return;
  if (!confirm(`用原始文件重新解析《${info.title}》的正文？\n进行中的播放会话会被重置，进度和书签保留。`)) return;
  showLoading("重新解析中…", "大文件可能需要数十秒");
  try {
    const updated = await api.send(`/api/book/${info.id}/reparse`, "POST", {});
    $("#book-edit-modal").hidden = true;
    toast(`已重新解析：${updated.title}（${updated.chapters} 章）`);
    await refreshLibrary();
    if (S.bookId === info.id) {
      // 阅读器正打开这本书：重新加载正文（后端会话已停止）
      await openBook(info.id);
    }
  } catch (e) {
    toast(e.message || "重新解析失败", true, 5000);
  } finally {
    hideLoading();
  }
}

/* ---------------- 导入 ---------------- */

async function importFiles(files) {
  const list = Array.from(files).filter((f) =>
    /\.(txt|md|markdown|html?|xhtml|epub|pdf)$/i.test(f.name));
  if (!list.length) { toast("不支持的文件类型", true); return; }
  S.importing += list.length;
  let ok = 0;
  for (let i = 0; i < list.length; i++) {
    const f = list[i];
    const label = list.length > 1
      ? `导入中 ${i + 1}/${list.length}：${f.name}` : `导入中：${f.name}`;
    const big = f.size >= 2 * (1 << 20) || /\.(pdf|epub)$/i.test(f.name);
    const hint = big ? "大文件解析可能需要数十秒，请稍候" : "解析中";
    showLoading(label, `${fmtBytes(f.size)} · ${hint}`);
    try {
      const info = await api.upload("/api/import", f);
      if (info.duplicate) {
        toast(`已存在《${info.title}》，跳过导入`);
      } else {
        ok++;
        toast(`已导入《${info.title}》`);
      }
    } catch (e) {
      toast(`导入失败 ${f.name}：${e.message}`, true, 5000);
    }
  }
  S.importing -= list.length;
  hideLoading();
  await refreshLibrary();
}

/* ---------------- 阅读器 ---------------- */

async function openBook(bookId, opts = {}) {
  try {
    const [book, chunks, st] = await Promise.all([
      api.get(`/api/book/${bookId}`),
      api.get(`/api/book/${bookId}/chunks`),
      api.send("/api/open", "POST", { bookId }),
    ]);
    S.book = book;
    S.bookId = bookId;
    S.chunks = chunks;
    S.serverState = st;
    S.started = false;
    S.lastHighlight = -1;
    S.lastSentence = -1;

    await S.player.load(book, chunks, bookId);
    S.player.setSpeed(S.settings?.tts?.speed || 1);

    // 起始位置：保存的进度
    const pos = await api.get(`/api/progress/${bookId}`);
    S.chapter = Math.max(0, Math.min(pos.c || 0, book.chapters.length - 1));

    $("#shelf").hidden = true;
    $("#reader").hidden = false;
    $("#reader-book-title").textContent = book.title;
    renderChapter(S.chapter, pos.co >= 0 ? pos.co : (book.chapters[S.chapter]?.sentences[pos.s] || [])[1] || 0);
    // 记住存档句：恢复播放时从存档位置继续，而非章首；并标出当前句
    S.lastSentence = pos.s >= 0 ? pos.s : -1;
    if (pos.s >= 0) {
      $("#reader-content").querySelectorAll("p.sentence")[pos.s]?.classList.add("current");
    }
    updateProgressUI({ chapter: S.chapter, sentenceIndex: pos.s || 0 });
    updateRemainingUI(null, true);
    hideRetry();
    setBufferStatus("");
    renderToc();
    updatePlayerBar();
    setupMediaSession();
    startPolling();
  } catch (e) {
    toast(`打开失败：${e.message}`, true);
  }
}

function closeBook() {
  S.player.stop();
  stopPolling();
  api.send("/api/stop", "POST", {}).catch(() => {});
  $("#reader").hidden = true;
  $("#shelf").hidden = false;
  $("#toc-panel").hidden = true;
  $("#bookmark-panel").hidden = true;
  $("#archive-panel").hidden = true;
  stopArchivePreview();
  // 书架浮层记录最后收听位置（持久化，刷新后仍在）
  if (S.book && S.bookId) {
    const s = S.lastSentence >= 0 ? S.lastSentence : 0;
    S.lastPlayed = { id: S.bookId, title: S.book.title, pct: computePercent(S.chapter, s) };
    localStorage.setItem("abook-last", JSON.stringify(S.lastPlayed));
  }
  S.book = null;
  S.bookId = null;
  refreshLibrary();
}

function renderChapter(chapterIndex, highlightChar) {
  const book = S.book;
  if (!book || chapterIndex < 0 || chapterIndex >= book.chapters.length) return;
  S.chapter = chapterIndex;
  const ch = book.chapters[chapterIndex];
  $("#reader-chapter-title").textContent = ch.title;
  const content = $("#reader-content");
  content.innerHTML = "";
  S.lastHighlight = -1;
  S.lastSentence = -1;
  const frag = document.createDocumentFragment();
  ch.sentences.forEach((s, i) => {
    const p = document.createElement("p");
    p.className = "sentence";
    p.dataset.i = String(i);
    p.textContent = s[0];
    p.onclick = () => playFromSentence(chapterIndex, i);
    frag.appendChild(p);
  });
  content.appendChild(frag);
  content.scrollTop = 0;
  if (highlightChar >= 0) {
    // 恢复到高亮位置（不自动滚动，等播放再说）
    const { index } = sentenceAt(chapterIndex, highlightChar);
    markReadUpTo(index);
  }
  renderTocActive();
}

function sentenceAt(chapterIndex, charIdx) {
  return S.player.sentenceAt(chapterIndex, charIdx);
}

/** 把第 beforeIndex 句之前的句子标为已读 */
function markReadUpTo(sentenceIndex) {
  const content = $("#reader-content");
  const ps = content.querySelectorAll("p.sentence");
  ps.forEach((p, i) => {
    p.classList.toggle("read", i < sentenceIndex);
    p.classList.remove("current");
    // 把句内高亮 span 展平回文本（remove 会丢字）
    const hot = p.querySelector(".hot-part");
    if (hot) hot.replaceWith(document.createTextNode(hot.textContent));
  });
}

/** KTV 高亮：pos = player.currentPosition() */
function onHighlight(pos) {
  if (!S.book) return;
  if (pos.chapter !== S.chapter) {
    // 播放自动跨章：重绘章节
    renderChapter(pos.chapter, pos.charIndex);
  }
  const ch = S.book.chapters[S.chapter];
  if (!ch) return;
  const s = ch.sentences[pos.sentenceIndex];
  if (!s) return;

  const content = $("#reader-content");
  const ps = content.querySelectorAll("p.sentence");

  if (pos.sentenceIndex !== S.lastSentence) {
    // 换句：更新已读/当前标记；展平上一句的句内高亮（否则整句留 hot 色）
    ps.forEach((p, i) => {
      p.classList.toggle("read", i < pos.sentenceIndex);
      p.classList.toggle("current", i === pos.sentenceIndex);
      const hot = p.querySelector(".hot-part");
      if (hot) hot.replaceWith(document.createTextNode(hot.textContent));
    });
    S.lastSentence = pos.sentenceIndex;
    S.lastHighlight = -1;
    autoScrollTo(ps[pos.sentenceIndex]);
  }

  // 句内 KTV：当前句里已读字符变 hot 色
  const hotIdx = Math.max(0, Math.min(pos.charIndex - s[1], s[0].length));
  if (hotIdx !== S.lastHighlight) {
    S.lastHighlight = hotIdx;
    const p = ps[pos.sentenceIndex];
    if (p) {
      const text = s[0];
      // 优先复用已有 span + textNode 只改文本，避免每帧销毁重建 DOM（plan.md 1.7）
      const hot = p.querySelector(".hot-part");
      const tail = p.lastChild;
      if (hot && tail && tail.nodeType === Node.TEXT_NODE) {
        hot.textContent = text.slice(0, hotIdx);
        tail.nodeValue = text.slice(hotIdx);
      } else {
        p.textContent = "";
        if (hotIdx > 0) {
          const span = document.createElement("span");
          span.className = "hot-part";
          span.textContent = text.slice(0, hotIdx);
          p.appendChild(span);
        }
        p.appendChild(document.createTextNode(text.slice(hotIdx)));
      }
    }
  }
  updateProgressUI(pos);
  updateRemainingUI(pos);
}

function autoScrollTo(el) {
  if (!el || !S.settings?.autoScroll) return;
  if (Date.now() < S.suppressScrollUntil) return;
  const content = $("#reader-content");
  const target = el.offsetTop - content.clientHeight / 3;
  content.scrollTo({ top: Math.max(0, target), behavior: "smooth" });
}

function renderToc() {
  const list = $("#toc-list");
  list.innerHTML = "";
  if (!S.book) return;
  S.book.chapters.forEach((ch, i) => {
    const item = document.createElement("div");
    item.className = "toc-item";
    item.textContent = ch.title;
    item.onclick = () => {
      $("#toc-panel").hidden = true;
      jumpToChapter(i);
    };
    list.appendChild(item);
  });
  renderTocActive();
}

function renderTocActive() {
  const items = $$("#toc-list .toc-item");
  items.forEach((el, i) => el.classList.toggle("active", i === S.chapter));
  const active = items[S.chapter];
  if (active) active.scrollIntoView({ block: "nearest" });
}

/* ---------------- 播放控制 ---------------- */

async function togglePlay() {
  if (!S.book) return;
  const p = S.player;
  if (p.playing && !p.paused) {
    p.pause();
    await api.send("/api/pause", "POST", {});
    reportNow();
    updatePlayerBar();
    return;
  }
  if (p.paused) {
    await api.send("/api/play", "POST", {});
    stopArchivePreview();
    await p.resume();
    updatePlayerBar();
    return;
  }
  // 还没开始：从当前高亮/进度位置播
  const pos = currentVisualPosition();
  await startPlayback(pos.chapter, pos.sentence, pos.charOffset);
}

function currentVisualPosition() {
  // 正在播放/暂停时用播放器位置；结束后或已停止用章节高亮/进度（避免回到旧块）
  const ppos = S.player.currentPosition();
  if (ppos && S.player.playing && S.player.currentChunk >= 0) {
    return { chapter: ppos.chapter, sentence: ppos.sentenceIndex, charOffset: ppos.charIndex };
  }
  if (S.lastSentence >= 0 && S.book) {
    const ch = S.book.chapters[S.chapter];
    const s = ch.sentences[S.lastSentence];
    if (s) return { chapter: S.chapter, sentence: S.lastSentence, charOffset: S.lastHighlight >= 0 ? s[1] + S.lastHighlight : s[1] };
  }
  return { chapter: S.chapter, sentence: 0, charOffset: -1 };
}

async function startPlayback(chapter, sentence, charOffset) {
  if (!S.book) return;
  stopArchivePreview();
  try {
    await api.send("/api/play", "POST", { chapter, sentence, charOffset });
  } catch (e) { toast(e.message, true); }
  S.started = true;
  updatePlayerBar();
  await S.player.playFrom(chapter, sentence, charOffset);
  updatePlayerBar();
}

async function playFromSentence(chapterIndex, sentenceIndex) {
  if (!S.book) return;
  if (chapterIndex !== S.chapter) renderChapter(chapterIndex, -1);
  const wasPlaying = S.player.playing && !S.player.paused;
  const ppos = S.player.currentPosition();
  if (wasPlaying && ppos && ppos.chapter === chapterIndex && ppos.sentenceIndex === sentenceIndex) {
    return; // 点的就是正在播的句子的位置，忽略
  }
  await startPlayback(chapterIndex, sentenceIndex, -1);
}

async function jumpToChapter(chapterIndex) {
  if (!S.book) return;
  const wasPlaying = S.player.playing && !S.player.paused;
  if (!wasPlaying && S.player.playing) S.player.stop(); // 暂停中跳章：丢弃旧暂停点
  renderChapter(chapterIndex, -1);
  if (wasPlaying) {
    await startPlayback(chapterIndex, 0, -1);
  } else {
    await api.send("/api/open", "POST", { bookId: S.bookId, chapter: chapterIndex, sentence: 0 });
  }
}

async function prevSentence() { await stepSentence(-1); }
async function nextSentence() { await stepSentence(1); }

async function stepSentence(dir) {
  if (!S.book) return;
  const pos = S.player.currentPosition() || currentVisualPosition();
  const ch = S.book.chapters[pos.chapter];
  if (!ch) return;
  // currentPosition() 用 sentenceIndex，currentVisualPosition() 用 sentence，二者兼容
  let s = (pos.sentenceIndex ?? pos.sentence) + dir;
  let chapter = pos.chapter;
  if (s < 0) {
    if (chapter > 0) { chapter--; s = S.book.chapters[chapter].sentences.length - 1; }
    else s = 0;
  } else if (s >= ch.sentences.length) {
    if (chapter < S.book.chapters.length - 1) { chapter++; s = 0; }
    else s = ch.sentences.length - 1;
  }
  const wasPlaying = S.player.playing && !S.player.paused;
  if (!wasPlaying && S.player.playing) S.player.stop(); // 暂停中切句：丢弃旧暂停点
  if (chapter !== S.chapter) renderChapter(chapter, -1);
  if (wasPlaying) await startPlayback(chapter, s, -1);
  else {
    // 未播放：只移动视觉位置
    const sent = S.book.chapters[chapter].sentences[s];
    if (sent) {
      S.lastSentence = s;
      S.lastHighlight = -1;
      markReadUpTo(s);
      const ps = $("#reader-content").querySelectorAll("p.sentence");
      ps[s]?.classList.add("current");
      autoScrollTo(ps[s]);
    }
  }
}

async function prevChapter() { if (S.chapter > 0) await jumpToChapter(S.chapter - 1); }
async function nextChapter() {
  if (S.book && S.chapter < S.book.chapters.length - 1) await jumpToChapter(S.chapter + 1);
}

/** 进度条百分比（0-100）→ (章, 句) 跳转；拖动中只更新视觉，松手才真跳。 */
async function seekToPercent(pct) {
  if (!S.book) return;
  const chapters = S.book.chapters;
  let total = 0;
  for (const c of chapters) total += c.text.length;
  if (total <= 0) return;
  const target = Math.floor((total * Math.max(0, Math.min(100, pct))) / 100);
  let chars = 0;
  let chapter = chapters.length - 1;
  let offset = 0;
  for (let ci = 0; ci < chapters.length; ci++) {
    if (target < chars + chapters[ci].text.length || ci === chapters.length - 1) {
      chapter = ci;
      offset = Math.max(0, target - chars);
      break;
    }
    chars += chapters[ci].text.length;
  }
  const { index: s } = S.player.sentenceAt(chapter, offset);
  updateProgressUI({ chapter, sentenceIndex: s });
  const seekChunk = S.player.chunkForSentence(chapter, s);
  updateRemainingUI(seekChunk >= 0 ? { chunkIndex: seekChunk, chunkFraction: 0 } : null, true);
  const wasPlaying = S.player.playing && !S.player.paused;
  if (!wasPlaying && S.player.playing) S.player.stop(); // 暂停中跳转：丢弃旧暂停点
  if (chapter !== S.chapter) renderChapter(chapter, -1);
  if (wasPlaying) {
    await startPlayback(chapter, s, -1);
  } else {
    await api.send("/api/open", "POST", { bookId: S.bookId, chapter, sentence: s }).catch(() => {});
    const ps = $("#reader-content").querySelectorAll("p.sentence");
    S.lastSentence = s;
    S.lastHighlight = -1;
    markReadUpTo(s);
    ps[s]?.classList.add("current");
    autoScrollTo(ps[s]);
  }
}

/* ---------------- 进度上报 / UI ---------------- */

function computePercent(chapter, sentence) {
  const book = S.book;
  if (!book || !book.totalCharsHint) { /* noop */ }
  let total = 0;
  for (const c of book.chapters) total += c.text.length;
  if (total <= 0) return 0;
  let chars = 0;
  for (let i = 0; i < chapter; i++) chars += book.chapters[i].text.length;
  const ch = book.chapters[chapter];
  const atEnd = chapter === book.chapters.length - 1 && sentence >= ch.sentences.length - 1;
  chars += atEnd ? ch.text.length : ch.sentences[sentence][1];
  return Math.max(0, Math.min(100, Math.floor((chars * 100) / total)));
}

let reportTimer = 0;
function reportNow() {
  const pos = S.player.currentPosition();
  if (!pos || !S.bookId) return;
  const percent = computePercent(pos.chapter, pos.sentenceIndex);
  api.send("/api/report", "POST", {
    chunkIndex: pos.chunkIndex,
    chapter: pos.chapter,
    sentence: pos.sentenceIndex,
    fraction: pos.sentenceFraction,
    charOffset: pos.charIndex,
    percent,
  }).catch(() => {});
}

function updateProgressUI(pos) {
  const percent = computePercent(pos.chapter, pos.sentenceIndex);
  $("#progress-fill").style.width = percent + "%";
  $("#progress-percent").textContent = percent + "%";
  const ch = S.book?.chapters[pos.chapter];
  $("#progress-chapter").textContent = ch ? ch.title : "";
}

/* 预计剩余收听时间（当前语速下）：当前块剩余 + 之后所有有文本块，节流更新 */
let remainingUpdatedAt = 0;
function estimateRemainingMs(pos) {
  const chunks = S.chunks;
  if (!chunks || !chunks.length || !pos) return null;
  const ci = pos.chunkIndex;
  if (ci == null || ci < 0 || ci >= chunks.length) return null;
  const cur = chunks[ci];
  const frac = Math.max(0, Math.min(1, pos.chunkFraction || 0));
  let ms = Math.max(0, (cur.durationMs || 0) * (1 - frac));
  for (let i = ci + 1; i < chunks.length; i++) {
    const c = chunks[i];
    if (c.hasText) ms += c.durationMs || 0;
  }
  return ms;
}

function updateRemainingUI(pos, force = false) {
  const el = $("#progress-remaining");
  if (!el) return;
  const now = Date.now();
  if (!force && now - remainingUpdatedAt < 900) return;
  remainingUpdatedAt = now;
  const ms = estimateRemainingMs(pos);
  if (ms == null) { el.textContent = ""; return; }
  const speed = S.player.speed || 1;
  const realMs = ms / speed;
  el.textContent = realMs > 500 ? `还剩 ${fmtMs(realMs)}` : "即将读完";
}

function updatePlayerBar() {
  const p = S.player;
  const icon = p.playing && !p.paused ? "#i-pause" : "#i-play";
  for (const sel of ["#btn-play", "#mini-play"]) {
    $(sel).querySelector("use")?.setAttribute("href", icon);
  }
  updateMiniPlayer();
  updateSleepButton();
}

/** 书架「继续收听」浮层：仅在书架可见且有最后收听记录时显示 */
function updateMiniPlayer() {
  const mp = $("#mini-player");
  const inReader = $("#reader").hidden === false;
  if (inReader || !S.lastPlayed) { mp.hidden = true; return; }
  mp.hidden = false;
  $("#mini-title").textContent = S.lastPlayed.title;
  $("#mini-sub").textContent = S.lastPlayed.pct > 0
    ? `读到 ${S.lastPlayed.pct}% · 空格或 ▶ 继续`
    : "未读 · 空格或 ▶ 开始";
}

/** 从书架浮层恢复收听：打开书并从存档句播放 */
async function resumeLastPlayed() {
  const r = S.lastPlayed;
  if (!r) return;
  await openBook(r.id);
  if (!S.book) return;
  await togglePlay();
}

async function execCmd(c) {
  if (!S.book) {
    // 阅读器没开：play/toggle 先把书打开
    if ((c === "play" || c === "toggle" || c === "pause") && S.serverState?.bookId) {
      await openBook(S.serverState.bookId);
      if (c !== "pause") await togglePlay();
    }
    return;
  }
  switch (c) {
    case "toggle": await togglePlay(); break;
    case "play":
      if (!(S.player.playing && !S.player.paused)) await togglePlay();
      break;
    case "pause":
      if (S.player.playing && !S.player.paused) await togglePlay();
      break;
    case "stop":
      S.player.stop();
      await api.send("/api/stop", "POST", {}).catch(() => {});
      updatePlayerBar();
      break;
    case "next": await nextSentence(); break;
    case "prev": await prevSentence(); break;
    case "nextch": await nextChapter(); break;
    case "prevch": await prevChapter(); break;
  }
}

function setBufferStatus(text, cls = "") {
  const el = $("#buffer-status");
  el.textContent = text || "";
  el.className = "buffer-status" + (cls ? " " + cls : "");
}

/* 缓冲/预加载失败后的「重试」：保留错误状态，点击从当前位置重新取块播放 */
let retryShowing = false;
function showRetry(msg = "") {
  retryShowing = true;
  const b = $("#btn-retry");
  b.hidden = false;
  b.title = msg ? `${msg}（点击重试）` : "重新缓冲并继续播放";
}
function hideRetry() {
  if (!retryShowing) return;
  retryShowing = false;
  $("#btn-retry").hidden = true;
}
async function retryPlayback() {
  if (!S.book) { hideRetry(); return; }
  hideRetry();
  stopArchivePreview();
  const pos = currentVisualPosition();
  setBufferStatus("重试中…", "warn");
  S.player.stop();
  try { await api.send("/api/play", "POST", pos); } catch (e) { toast(e.message, true); }
  S.started = true;
  updatePlayerBar();
  await S.player.playFrom(pos.chapter, pos.sentence, pos.charOffset);
  updatePlayerBar();
}

/* ---------------- 服务端状态轮询 ---------------- */

function startPolling() {
  stopPolling();
  const poll = async () => {
    try {
      const st = await api.get("/api/state");
      S.serverState = st;
      renderServerState(st);
    } catch { /* 服务重启中，忽略 */ }
  };
  poll();
  S.pollTimer = setInterval(poll, 2000);
}
function stopPolling() {
  if (S.pollTimer) clearInterval(S.pollTimer);
  S.pollTimer = 0;
}

function renderServerState(st) {
  // 错误提示（只报一次）
  if (st.error && st.error !== S.errorShown) {
    S.errorShown = st.error;
    toast(st.error, true, 6000);
  }
  if (!st.error) S.errorShown = "";

  // 服务端会话丢失（服务重启 / CLI stop）→ 自动重新打开当前书，避免后续播放报「没有打开的书」
  if (S.book && st.bookId === S.bookId) S.sessionLost = false;
  if (S.book && !st.bookId && !S.openingFromServer && !S.sessionLost) {
    S.sessionLost = true;
    S.openingFromServer = true;
    const pos = currentVisualPosition();
    api.send("/api/open", "POST", { bookId: S.bookId, chapter: pos.chapter, sentence: pos.sentence })
      .catch(() => {})
      .finally(() => { S.openingFromServer = false; });
  }

  // CLI 命令（abook next/prev/toggle…）
  for (const c of st.cmds || []) execCmd(c);

  // CLI 打开了别的书 → 自动跳转
  if (st.bookId && st.bookId !== S.bookId && !S.openingFromServer) {
    S.openingFromServer = true;
    openBook(st.bookId).finally(() => { S.openingFromServer = false; });
  }

  // 缓冲状态栏（重试按钮可见时保留错误信息，不被轮询覆盖）
  if (!S.book) return;
  const p = S.player;
  if (retryShowing) {
    // keep error
  } else if (p.playing && !p.paused) {
    if (st.retrying) setBufferStatus("TTS 重试中…", "warn");
    else if (st.bufferedAheadMs < 30_000 && st.chunkCount > 0) {
      setBufferStatus(`前方缓冲 ${fmtMs(st.bufferedAheadMs)} / 目标 ${fmtMs(st.preloadTargetMs)}`, "warn");
    } else setBufferStatus(st.prefetching ? "后台预读中…" : "");
  } else {
    setBufferStatus(st.prefetching ? "后台预读中…" : "");
  }
  updateMiniPlayer();
}

/* ---------------- 收听统计 ---------------- */

async function refreshStats() {
  try {
    const st = await api.get("/api/stats");
    const el = $("#stats-today");
    if (!el) return;
    if (st.todayMs > 0) {
      el.hidden = false;
      const mins = Math.floor(st.todayMs / 60000);
      el.textContent = mins >= 1 ? `今日收听 ${mins} 分钟` : "今日收听 <1 分钟";
    } else {
      el.hidden = true;
    }
  } catch { /* 忽略 */ }
}

/* ---------------- 书签 ---------------- */

async function refreshBookmarks() {
  const list = $("#bookmark-list");
  list.innerHTML = "";
  if (!S.bookId) return;
  const items = await api.get(`/api/bookmarks?bookId=${encodeURIComponent(S.bookId)}`);
  for (const b of items) {
    const el = document.createElement("div");
    el.className = "bookmark-item";
    const ch = document.createElement("span");
    ch.className = "bm-chapter";
    ch.textContent = b.title || `第 ${b.c + 1} 章`;
    ch.onclick = async () => {
      $("#bookmark-panel").hidden = true;
      const wasPlaying = S.player.playing && !S.player.paused;
      if (!wasPlaying && S.player.playing) S.player.stop(); // 暂停中跳书签：丢弃旧暂停点
      if (b.c !== S.chapter) renderChapter(b.c, -1);
      updateProgressUI({ chapter: b.c, sentenceIndex: b.s });
      if (wasPlaying) {
        await startPlayback(b.c, b.s, -1);
      } else {
        // 未播放/暂停：移动视觉位置 + 同步服务端（与 seekToPercent 行为一致）
        await api.send("/api/open", "POST", { bookId: S.bookId, chapter: b.c, sentence: b.s }).catch(() => {});
        const ps = $("#reader-content").querySelectorAll("p.sentence");
        S.lastSentence = b.s;
        S.lastHighlight = -1;
        markReadUpTo(b.s);
        ps[b.s]?.classList.add("current");
        autoScrollTo(ps[b.s]);
      }
    };
    el.appendChild(ch);
    const del = document.createElement("span");
    del.className = "bm-del";
    del.textContent = "✕";
    del.onclick = async () => {
      await api.send(`/api/bookmark/${b.id}`, "DELETE");
      refreshBookmarks();
    };
    el.appendChild(del);
    if (b.note) {
      const note = document.createElement("div");
      note.className = "bm-note";
      note.textContent = b.note;
      el.appendChild(note);
    }
    list.appendChild(el);
  }
}

async function addBookmark() {
  if (!S.book) return;
  const pos = S.player.currentPosition() || currentVisualPosition();
  const ch = S.book.chapters[pos.chapter];
  const note = $("#bookmark-note").value.trim();
  await api.send("/api/bookmarks", "POST", {
    bookId: S.bookId,
    chapter: pos.chapter,
    sentence: pos.sentenceIndex ?? pos.sentence,
    chapterTitle: ch ? ch.title : "",
    note,
  });
  $("#bookmark-note").value = "";
  toast("已加书签");
  refreshBookmarks();
}

/* ---------------- 归档（播放/暂停周期自动落盘的 WAV 等） ---------------- */

function stopArchivePreview() {
  $$("#archive-list audio").forEach((x) => x.pause());
}

async function refreshArchives() {
  const list = $("#archive-list");
  list.innerHTML = "";
  if (!S.bookId) return;
  const bid = encodeURIComponent(S.bookId);
  let items = [];
  try {
    items = await api.get(`/api/archives/${bid}`);
  } catch (e) {
    list.innerHTML = `<div class="archive-empty">加载归档失败：${e.message}</div>`;
    return;
  }
  if (!items.length) {
    list.innerHTML = '<div class="archive-empty">暂无归档。播放并暂停/停止后会自动按模型保存为 WAV 等音频文件。</div>';
    return;
  }
  for (const a of items) {
    const el = document.createElement("div");
    el.className = "archive-item";
    const name = document.createElement("div");
    name.className = "ar-name";
    name.textContent = a.name;
    el.appendChild(name);
    const meta = document.createElement("div");
    meta.className = "ar-meta";
    const d = new Date(a.mtime);
    const ts = `${d.getMonth() + 1}/${d.getDate()} ${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
    meta.textContent = `${a.model} · ${fmtBytes(a.size)} · ${ts}`;
    el.appendChild(meta);

    const actions = document.createElement("div");
    actions.className = "ar-actions";
    let audio = null;
    const playBtn = document.createElement("button");
    playBtn.className = "btn ghost";
    playBtn.textContent = "试听";
    playBtn.onclick = () => {
      // 同一时刻只保留一个试听器
      list.querySelectorAll("audio.ar-audio").forEach((x) => {
        if (x !== audio) { x.pause(); x.hidden = true; }
      });
      if (!audio) {
        audio = document.createElement("audio");
        audio.className = "ar-audio";
        audio.controls = true;
        audio.preload = "auto";
        audio.src = `/api/archives/${bid}/file?name=${encodeURIComponent(a.name)}&inline=1`;
        audio.addEventListener("play", () => {
          // 试听归档时暂停主朗读，避免两路声音
          if (S.player.playing && !S.player.paused) togglePlay();
        });
        el.appendChild(audio);
      }
      audio.hidden = false;
      if (audio.paused) audio.play().catch(() => {}); else audio.pause();
    };
    actions.appendChild(playBtn);

    const dl = document.createElement("a");
    dl.className = "btn ghost";
    dl.textContent = "下载";
    dl.href = `/api/archives/${bid}/file?name=${encodeURIComponent(a.name)}`;
    dl.download = a.name;
    actions.appendChild(dl);

    const del = document.createElement("button");
    del.className = "btn ghost ar-del";
    del.textContent = "删除";
    del.onclick = async () => {
      if (!confirm(`删除归档「${a.name}」？`)) return;
      try {
        await api.send(`/api/archives/${bid}/file?name=${encodeURIComponent(a.name)}`, "DELETE");
        toast("已删除归档");
        refreshArchives();
      } catch (e) {
        toast(e.message || "删除失败", true);
      }
    };
    actions.appendChild(del);
    el.appendChild(actions);
    list.appendChild(el);
  }
}

/* ---------------- 睡眠定时 ---------------- */

function updateSleepButton() {
  const btn = $("#btn-sleep");
  const at = S.settings?.sleepAt || 0;
  const leftEl = $("#sleep-left");
  if (at > Date.now()) {
    leftEl.textContent = `${Math.ceil((at - Date.now()) / 60000)}分`;
    btn.classList.add("active");
  } else {
    leftEl.textContent = "";
    btn.classList.remove("active");
  }
}

function setSleepTimer(minutes) {
  const at = minutes > 0 ? Date.now() + minutes * 60_000 : 0;
  S.settings.sleepAt = at;
  S.settings.sleepMinutes = minutes;
  api.send("/api/settings", "PUT", { sleepAt: at, sleepMinutes: minutes }).catch(() => {});
  updateSleepButton();
  renderSleepRemaining();
}

function renderSleepRemaining() {
  const el = $("#sleep-remaining");
  const at = S.settings?.sleepAt || 0;
  if (at > Date.now()) {
    const ms = at - Date.now();
    el.textContent = `${Math.floor(ms / 60000)} 分 ${Math.floor((ms % 60000) / 1000)} 秒后暂停`;
  } else {
    el.textContent = "";
  }
}

setInterval(() => {
  const at = S.settings?.sleepAt || 0;
  if (at > 0 && at <= Date.now()) {
    setSleepTimer(0);
    if (S.player.playing && !S.player.paused) {
      S.player.pause();
      api.send("/api/pause", "POST", {}).catch(() => {});
      reportNow();
      updatePlayerBar();
      toast("睡眠定时到，已暂停");
    }
  }
  if (!$("#sleep-modal").hidden) renderSleepRemaining();
  updateSleepButton();
}, 1000);

/* ---------------- 设置弹窗 ---------------- */

async function openSettings() {
  await loadSettingsAndMeta();
  fillSettingsForm();
  $("#settings-modal").hidden = false;
  refreshStorage();
}

async function loadSettingsAndMeta() {
  const [settings, meta] = await Promise.all([
    api.get("/api/settings"),
    api.get("/api/meta"),
  ]);
  S.settings = settings;
  S.meta = meta;
}

function fillSettingsForm() {
  const s = S.settings;
  const m = S.meta;
  if (!s || !m) return;

  // Profile 下拉
  const sel = $("#profile-select");
  sel.innerHTML = "";
  s.profiles.forEach((p, i) => {
    const o = document.createElement("option");
    o.value = String(i);
    o.textContent = p.name;
    sel.appendChild(o);
  });
  sel.value = String(s.activeProfile);

  $("#set-base").value = s.tts.base_url;
  // API key 不回传（安全）：已配置则留空并提示，未配置则为空输入框
  const keySet = !!s.tts.hasKey;
  $("#set-key").value = keySet ? "" : (s.tts.api_key || "");
  $("#set-key").setAttribute("placeholder", keySet ? "已配置（留空不修改）" : "sk-...");
  $("#set-model").value = s.tts.model;
  $("#set-voice").value = s.tts.voice;
  $("#set-timeout").value = s.tts.timeout_sec;

  const fmtSel = $("#set-format");
  fmtSel.innerHTML = "";
  m.formats.forEach((f) => {
    const o = document.createElement("option");
    o.value = f.id;
    o.textContent = f.label;
    fmtSel.appendChild(o);
  });
  fmtSel.value = s.tts.format;

  const presetSel = $("#set-chunk-preset");
  presetSel.innerHTML = "";
  m.chunkPresets.forEach((p) => {
    const o = document.createElement("option");
    o.value = p.id;
    o.textContent = p.label;
    presetSel.appendChild(o);
  });
  presetSel.value = s.chunkPreset;
  $("#set-chunk-chars").hidden = s.chunkPreset !== "custom";
  $("#set-chunk-chars").value = s.chunkChars;

  $("#set-prefetch").value = s.prefetchMinutes;
  $("#set-prefetch-label").textContent = s.prefetchMinutes + " 分钟";

  const themeSel = $("#set-theme");
  themeSel.innerHTML = "";
  m.themes.forEach((t) => {
    const o = document.createElement("option");
    o.value = t.id;
    o.textContent = t.label;
    themeSel.appendChild(o);
  });
  themeSel.value = s.theme;

  $("#set-font-size").value = s.fontSize;
  $("#set-font-size-label").textContent = s.fontSize + "px";
  $("#set-line-height").value = s.lineHeight;
  $("#set-line-height-label").textContent = String(s.lineHeight);
  $("#set-margin").value = s.margin;
  $("#set-margin-label").textContent = s.margin + "px";
  $("#set-serif").checked = s.serif;
  $("#set-autoscroll").checked = s.autoScroll;

  $("#speed-select").value = String(s.tts.speed || 1);
}

async function saveSettingsPatch(patch) {
  try {
    S.settings = await api.send("/api/settings", "PUT", patch);
    applyTheme();
    applyTypography();
    return true;
  } catch (e) {
    toast(`保存失败：${e.message}`, true);
    return false;
  }
}

function bindSettings() {
  // TTS 基础字段：change 时保存
  const ttsField = (id, key, parse) => {
    $(id).addEventListener("change", async () => {
      const v = parse ? parse($(id).value) : $(id).value;
      await saveSettingsPatch({ tts: { ...S.settings.tts, [key]: v } });
      toast("已保存");
    });
  };
  ttsField("#set-base", "base_url");
  ttsField("#set-key", "api_key");
  ttsField("#set-model", "model");
  ttsField("#set-voice", "voice");
  ttsField("#set-timeout", "timeout_sec", (v) => parseInt(v, 10) || 300);
  ttsField("#set-format", "format");

  // Profile
  $("#profile-select").addEventListener("change", async () => {
    const idx = parseInt($("#profile-select").value, 10);
    const s = await api.send(`/api/profiles/${idx}/activate`, "POST", {});
    S.settings = s;
    fillSettingsForm();
    toast("已切换 Profile");
  });
  // Profile 名称内联编辑（替代 prompt 弹窗）
  let profileEditMode = null; // "add" | "rename" | null
  const profileEditRow = $("#profile-edit-row");
  const profileNameInput = $("#profile-name-input");
  const openProfileEdit = (mode) => {
    profileEditMode = mode;
    const p = S.settings.profiles[S.settings.activeProfile];
    profileNameInput.value = mode === "rename" && p ? p.name : "";
    $("#profile-edit-label").textContent = mode === "rename" ? "重命名" : "新名称";
    profileEditRow.hidden = false;
    profileNameInput.focus();
    profileNameInput.select();
  };
  const closeProfileEdit = () => {
    profileEditMode = null;
    profileEditRow.hidden = true;
  };
  const commitProfileEdit = async () => {
    const name = profileNameInput.value.trim();
    if (!name) { toast("名称不能为空", true); profileNameInput.focus(); return; }
    try {
      let r = null;
      if (profileEditMode === "add") {
        r = await api.send("/api/profiles", "POST", {
          name, base: S.settings.tts.base_url, key: "", model: S.settings.tts.model, voice: S.settings.tts.voice,
        });
      } else if (profileEditMode === "rename") {
        const idx = S.settings.activeProfile;
        const p = S.settings.profiles[idx];
        r = await api.send(`/api/profiles/${idx}`, "PUT", { ...p, name });
      }
      if (r) S.settings.profiles = r.profiles;
      fillSettingsForm();
      closeProfileEdit();
    } catch (e) {
      toast(e.message || "操作失败", true);
    }
  };
  $("#profile-edit-ok").onclick = commitProfileEdit;
  $("#profile-edit-cancel").onclick = closeProfileEdit;
  profileNameInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); commitProfileEdit(); }
    else if (e.key === "Escape") { e.stopPropagation(); closeProfileEdit(); }
  });
  $("#profile-add").onclick = () => openProfileEdit("add");
  $("#profile-rename").onclick = () => openProfileEdit("rename");
  $("#profile-delete").onclick = async () => {
    try {
      const r = await api.send(`/api/profiles/${S.settings.activeProfile}`, "DELETE");
      S.settings.profiles = r.profiles;
      fillSettingsForm();
    } catch (e) { toast(e.message, true); }
  };

  // 拉取模型
  $("#btn-fetch-models").onclick = async () => {
    const st = $("#tts-test-status");
    st.textContent = "拉取中…";
    st.className = "status-text";
    try {
      const r = await api.get("/api/models");
      st.textContent = `共 ${r.models.length} 个，点输入框可选`;
      st.className = "status-text";
      // datalist 候选：点模型输入框即弹出选择
      const dl = $("#model-list");
      dl.innerHTML = "";
      for (const m of r.models) {
        const o = document.createElement("option");
        o.value = m;
        dl.appendChild(o);
      }
      $("#set-model").focus();
    } catch (e) {
      st.textContent = e.message;
      st.className = "status-text err";
    }
  };

  // 测试朗读
  $("#btn-tts-test").onclick = async () => {
    const st = $("#tts-test-status");
    st.textContent = "合成中…";
    st.className = "status-text";
    const t0 = Date.now();
    try {
      const r = await fetch("/api/tts/test", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text: "你好，这是一段语音合成测试。" }),
      });
      if (!r.ok) throw new Error(await safeText(r));
      const blob = await r.blob();
      st.textContent = `成功（${((Date.now() - t0) / 1000).toFixed(1)}s，${fmtBytes(blob.size)}）`;
      st.className = "status-text ok";
      const url = URL.createObjectURL(blob);
      const audio = new Audio(url);
      audio.play().catch(() => {});
    } catch (e) {
      st.textContent = e.message;
      st.className = "status-text err";
    }
  };

  // 分块
  $("#set-chunk-preset").addEventListener("change", async () => {
    const v = $("#set-chunk-preset").value;
    $("#set-chunk-chars").hidden = v !== "custom";
    await saveSettingsPatch({ chunkPreset: v });
  });
  $("#set-chunk-chars").addEventListener("change", async () => {
    await saveSettingsPatch({ chunkChars: parseInt($("#set-chunk-chars").value, 10) || 80 });
  });

  // 预读
  $("#set-prefetch").addEventListener("input", () => {
    $("#set-prefetch-label").textContent = $("#set-prefetch").value + " 分钟";
  });
  $("#set-prefetch").addEventListener("change", async () => {
    await saveSettingsPatch({ prefetchMinutes: parseInt($("#set-prefetch").value, 10) });
  });

  // 阅读
  $("#set-theme").addEventListener("change", async () => {
    await saveSettingsPatch({ theme: $("#set-theme").value });
  });
  const bindRange = (id, labelId, key, suffix, parse) => {
    $(id).addEventListener("input", () => {
      $(labelId).textContent = $(id).value + suffix;
    });
    $(id).addEventListener("change", async () => {
      await saveSettingsPatch({ [key]: parse($(id).value) });
      applyTypography();
    });
  };
  bindRange("#set-font-size", "#set-font-size-label", "fontSize", "px", (v) => parseInt(v, 10));
  bindRange("#set-line-height", "#set-line-height-label", "lineHeight", "", (v) => parseFloat(v));
  bindRange("#set-margin", "#set-margin-label", "margin", "px", (v) => parseInt(v, 10));
  $("#set-serif").addEventListener("change", async () => {
    await saveSettingsPatch({ serif: $("#set-serif").checked });
    applyTypography();
  });
  $("#set-autoscroll").addEventListener("change", async () => {
    await saveSettingsPatch({ autoScroll: $("#set-autoscroll").checked });
  });

  // 存储
  $("#btn-clear-chunks").onclick = async () => {
    if (!confirm("清空所有音频缓存？（归档文件保留）")) return;
    const r = await api.send("/api/storage/clear", "POST", { scope: "chunks" });
    toast(`已释放 ${fmtBytes(r.removedBytes)}`);
    refreshStorage();
  };

  // 弹窗关闭
  const closeSettings = () => {
    closeProfileEdit();
    $("#settings-modal").hidden = true;
  };
  $("#settings-close").onclick = closeSettings;
  $("#settings-modal").addEventListener("click", (e) => {
    if (e.target === $("#settings-modal")) closeSettings();
  });
}

async function refreshStorage() {
  try {
    const st = await api.get("/api/storage");
    $("#storage-bytes").textContent = `${fmtBytes(st.bytes)} · ${st.path}`;
  } catch { /* noop */ }
}

/* ---------------- 快捷键 / Media Session ---------------- */

function bindKeyboard() {
  document.addEventListener("keydown", (e) => {
    const tag = (e.target.tagName || "").toLowerCase();
    if (tag === "input" || tag === "textarea" || tag === "select") return;
    // 空格落在按钮上时交给按钮原生激活，避免双重 toggle
    if (e.key === " " && tag === "button") return;
    if ($("#help-modal").hidden === false) {
      if (e.key === "Escape" || e.key === "?") { $("#help-modal").hidden = true; }
      return;
    }
    if ($("#settings-modal").hidden === false || $("#sleep-modal").hidden === false
        || $("#book-edit-modal").hidden === false) {
      if (e.key === "Escape") {
        $("#settings-modal").hidden = true;
        $("#sleep-modal").hidden = true;
        $("#book-edit-modal").hidden = true;
        $("#profile-edit-row").hidden = true;
      }
      return;
    }
    if (e.key === "?") {
      e.preventDefault();
      $("#help-modal").hidden = false;
      return;
    }
    if ($("#reader").hidden) {
      if (e.key === "i" || e.key === "I") $("#file-input").click();
      if (e.key === "/") { e.preventDefault(); $("#shelf-search").focus(); }
      if (e.key === " ") { e.preventDefault(); resumeLastPlayed(); }
      return;
    }
    switch (e.key) {
      case " ":
        e.preventDefault();
        togglePlay();
        break;
      case "ArrowRight":
      case "l":
        e.preventDefault();
        nextSentence();
        break;
      case "ArrowLeft":
      case "h":
        e.preventDefault();
        prevSentence();
        break;
      case "PageDown":
      case "j":
        e.preventDefault();
        nextChapter();
        break;
      case "PageUp":
      case "k":
        e.preventDefault();
        prevChapter();
        break;
      case "b":
      case "B":
        $("#bookmark-panel").hidden = !$("#bookmark-panel").hidden;
        if (!$("#bookmark-panel").hidden) refreshBookmarks();
        break;
      case "o":
      case "O":
        $("#toc-panel").hidden = !$("#toc-panel").hidden;
        break;
      case "Escape":
        $("#toc-panel").hidden = true;
        $("#bookmark-panel").hidden = true;
        $("#archive-panel").hidden = true;
        stopArchivePreview();
        break;
    }
  });
}

function setupMediaSession() {
  if (!("mediaSession" in navigator) || !S.book) return;
  const ms = navigator.mediaSession;
  try {
    ms.metadata = new MediaMetadata({
      title: S.book.title,
      artist: S.book.author || "听书",
      album: S.book.chapters[S.chapter]?.title || "",
    });
    ms.setActionHandler("play", () => togglePlay());
    ms.setActionHandler("pause", () => togglePlay());
    ms.setActionHandler("previoustrack", () => prevSentence());
    ms.setActionHandler("nexttrack", () => nextSentence());
    ms.setActionHandler("stop", () => { S.player.stop(); api.send("/api/stop", "POST", {}).catch(() => {}); updatePlayerBar(); });
    ms.setActionHandler("seekbackward", () => prevSentence());
    ms.setActionHandler("seekforward", () => nextSentence());
  } catch { /* noop */ }
}

/* ---------------- 播放器事件接线 ---------------- */

function bindPlayer() {
  const p = S.player;
  p.on("highlight", onHighlight);
  p.on("chapter", (ci) => {
    if (ci !== S.chapter) {
      renderChapter(ci, -1);
      setupMediaSession();
    }
  });
  p.on("chunkStarted", (idx) => {
    // 归档：告诉服务端这块开始播了
    api.send("/api/report", "POST", { chunkIndex: idx }).catch(() => {});
    reportTimer = setTimeout(reportNow, 500);
  });
  p.on("progress", () => reportNow());
  p.on("state", () => updatePlayerBar());
  p.on("buffering", (on) => {
    if (on) { hideRetry(); setBufferStatus("缓冲中…", "warn"); }
  });
  p.on("preloading", (info) => {
    hideRetry();
    setBufferStatus(`正在预加载… 已缓冲 ${fmtMs(info.buffered)} / 目标 20 秒`);
  });
  p.on("finished", () => {
    toast("本书朗读完毕");
    // 末句的句内高亮展平并全标已读，避免整句留黄
    const ps = document.querySelectorAll("#reader-content p.sentence");
    markReadUpTo(ps.length);
    // 结束时 currentPosition() 会落在末块起点而非终点，显式上报终点 100%
    const lastCh = S.book ? S.book.chapters.length - 1 : 0;
    const lastS = S.book ? Math.max(0, (S.book.chapters[lastCh]?.sentences.length || 1) - 1) : 0;
    api.send("/api/report", "POST", {
      chapter: lastCh, sentence: lastS, fraction: 1, charOffset: -1, percent: 100,
    }).catch(() => {});
    api.send("/api/pause", "POST", {}).catch(() => {});
    updatePlayerBar();
  });
  p.on("error", (msg) => {
    toast(msg, true, 6000);
    setBufferStatus(msg, "err");
    showRetry(msg);
  });
}

/* ---------------- 启动 ---------------- */

async function init() {
  await loadSettingsAndMeta();
  applyTheme();
  applyTypography();
  // 主题跟随系统：系统亮暗切换时实时刷新（仅 theme=auto 时生效）
  if (window.matchMedia) {
    const mq = window.matchMedia("(prefers-color-scheme: light)");
    const onSchemeChange = () => { if ((S.settings?.theme || "") === "auto") applyTheme(); };
    if (mq.addEventListener) mq.addEventListener("change", onSchemeChange);
    else if (mq.addListener) mq.addListener(onSchemeChange);
  }
  bindSettings();
  bindPlayer();
  bindKeyboard();
  refreshStats();
  setInterval(refreshStats, 30000);

  // 恢复上次会话的「继续收听」浮层
  try {
    const r = JSON.parse(localStorage.getItem("abook-last") || "null");
    if (r && r.id && typeof r.title === "string") S.lastPlayed = r;
  } catch { /* noop */ }

  // 书架
  $("#btn-import").onclick = () => $("#file-input").click();
  $("#file-input").addEventListener("change", (e) => {
    if (e.target.files.length) importFiles(e.target.files);
    e.target.value = "";
  });
  $("#btn-settings").onclick = openSettings;
  $("#btn-reader-settings").onclick = openSettings;

  // 书架搜索
  const searchInput = $("#shelf-search");
  searchInput.addEventListener("input", () => {
    S.searchQuery = searchInput.value;
    renderLibrary();
  });
  searchInput.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      searchInput.value = "";
      S.searchQuery = "";
      renderLibrary();
      searchInput.blur();
    }
  });

  // 书籍编辑 / 重新解析弹窗
  $("#book-edit-close").onclick = () => { $("#book-edit-modal").hidden = true; };
  $("#book-edit-modal").addEventListener("click", (e) => {
    if (e.target === $("#book-edit-modal")) $("#book-edit-modal").hidden = true;
  });
  $("#book-edit-save").onclick = saveBookEdit;
  $("#book-edit-reparse").onclick = () => reparseBook(S.editingBook);

  // 快捷键帮助
  $$(".open-help").forEach((b) => {
    b.onclick = () => { $("#help-modal").hidden = false; };
  });
  $("#help-close").onclick = () => { $("#help-modal").hidden = true; };
  $("#help-modal").addEventListener("click", (e) => {
    if (e.target === $("#help-modal")) $("#help-modal").hidden = true;
  });

  // 拖拽导入
  const overlay = $("#drop-overlay");
  let dragDepth = 0;
  document.addEventListener("dragenter", (e) => {
    e.preventDefault();
    if ($("#shelf").hidden) return;
    dragDepth++;
    overlay.hidden = false;
  });
  document.addEventListener("dragover", (e) => e.preventDefault());
  document.addEventListener("dragleave", (e) => {
    e.preventDefault();
    if (--dragDepth <= 0) { dragDepth = 0; overlay.hidden = true; }
  });
  document.addEventListener("drop", (e) => {
    e.preventDefault();
    dragDepth = 0;
    overlay.hidden = true;
    if (e.dataTransfer?.files?.length) importFiles(e.dataTransfer.files);
  });

  // mini-player（书架继续收听浮层）
  $("#mini-play").onclick = () => resumeLastPlayed();
  $("#mini-open").onclick = () => { if (S.lastPlayed) openBook(S.lastPlayed.id); };
  $("#mini-info").onclick = () => { if (S.lastPlayed) openBook(S.lastPlayed.id); };

  // 阅读器
  $("#btn-back").onclick = closeBook;
  $("#btn-play").onclick = () => togglePlay();
  $("#btn-retry").onclick = () => retryPlayback();
  // 单句循环开关
  $("#btn-loop").onclick = () => {
    const p = S.player;
    p.loopSentence = !p.loopSentence;
    $("#btn-loop").classList.toggle("active", p.loopSentence);
    toast(p.loopSentence ? "单句循环：开" : "单句循环：关");
  };
  $("#btn-prev-sentence").onclick = () => prevSentence();
  $("#btn-next-sentence").onclick = () => nextSentence();
  $("#btn-prev-chapter").onclick = () => prevChapter();
  $("#btn-next-chapter").onclick = () => nextChapter();

  // 进度条：点击/拖动跳转（拖动中只更新视觉，松手才跳）
  const track = $("#progress-track");
  let seeking = false;
  let dragPct = 0;
  const pctFrom = (e) => {
    const r = track.getBoundingClientRect();
    return r.width > 0 ? Math.max(0, Math.min(100, ((e.clientX - r.left) / r.width) * 100)) : 0;
  };
  const paintDrag = () => {
    $("#progress-fill").style.width = dragPct + "%";
    $("#progress-percent").textContent = Math.round(dragPct) + "%";
  };
  track.addEventListener("pointerdown", (e) => {
    seeking = true;
    dragPct = pctFrom(e);
    track.setPointerCapture(e.pointerId);
    paintDrag();
  });
  track.addEventListener("pointermove", (e) => {
    if (!seeking) return;
    dragPct = pctFrom(e);
    paintDrag();
  });
  track.addEventListener("pointerup", async () => {
    if (!seeking) return;
    seeking = false;
    await seekToPercent(dragPct);
  });
  track.addEventListener("pointercancel", () => { seeking = false; });
  $("#speed-select").addEventListener("change", () => {
    const r = parseFloat($("#speed-select").value);
    S.player.setSpeed(r);
    updateRemainingUI(S.player.currentPosition(), true);
    if (S.settings) {
      S.settings.tts.speed = r;
      api.send("/api/settings", "PUT", { tts: { ...S.settings.tts, speed: r } }).catch(() => {});
    }
  });

  // 进度条点击/拖动跳转的绑定见 init() 开头的 pointer 事件

  // 目录 / 书签 / 归档
  $("#btn-toc").onclick = () => {
    const panel = $("#toc-panel");
    panel.hidden = !panel.hidden;
    $("#bookmark-panel").hidden = true;
    $("#archive-panel").hidden = true;
    stopArchivePreview();
    if (!panel.hidden) renderToc();
  };
  $("#toc-close").onclick = () => { $("#toc-panel").hidden = true; };
  $("#btn-bookmarks").onclick = () => {
    const panel = $("#bookmark-panel");
    panel.hidden = !panel.hidden;
    $("#toc-panel").hidden = true;
    $("#archive-panel").hidden = true;
    stopArchivePreview();
    if (!panel.hidden) refreshBookmarks();
  };
  $("#bookmark-close").onclick = () => { $("#bookmark-panel").hidden = true; };
  $("#bookmark-add-btn").onclick = addBookmark;
  $("#btn-archives").onclick = () => {
    const panel = $("#archive-panel");
    panel.hidden = !panel.hidden;
    $("#toc-panel").hidden = true;
    $("#bookmark-panel").hidden = true;
    if (!panel.hidden) refreshArchives();
  };
  $("#archive-close").onclick = () => {
    $("#archive-panel").hidden = true;
    stopArchivePreview();
  };

  // 睡眠
  $("#btn-sleep").onclick = () => {
    $("#sleep-modal").hidden = false;
    renderSleepRemaining();
  };
  $("#sleep-close").onclick = () => { $("#sleep-modal").hidden = true; };
  $$(".sleep-options .btn").forEach((b) => {
    b.onclick = () => {
      setSleepTimer(parseInt(b.dataset.min, 10));
      $("#sleep-modal").hidden = true;
      toast(parseInt(b.dataset.min, 10) > 0 ? `睡眠定时：${b.dataset.min} 分钟` : "睡眠定时已关闭");
    };
  });
  $("#sleep-modal").addEventListener("click", (e) => {
    if (e.target === $("#sleep-modal")) $("#sleep-modal").hidden = true;
  });

  // 手动滚动时暂停自动滚动几秒
  $("#reader-content").addEventListener("wheel", () => { S.suppressScrollUntil = Date.now() + 8000; }, { passive: true });
  $("#reader-content").addEventListener("touchmove", () => { S.suppressScrollUntil = Date.now() + 8000; }, { passive: true });

  await refreshLibrary();

  // PWA：注册 service worker（可选）
  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
  }
}

document.addEventListener("DOMContentLoaded", init);