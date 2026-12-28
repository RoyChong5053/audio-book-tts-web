/* 听书 · AudioBook Web —— 阅读器：正文 / 播放控制 / 进度 / 轮询 / 统计 / 书签 / 归档 / 睡眠定时
 * 由原 app.js 拆分（阶段 5.2）；经典脚本共享全局作用域，按 index.html 顺序加载。
 */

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
