/* 听书 · AudioBook Web —— 启动：快捷键 / Media Session / 播放器事件 / init
 * 由原 app.js 拆分（阶段 5.2）；经典脚本共享全局作用域，按 index.html 顺序加载。
 */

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
