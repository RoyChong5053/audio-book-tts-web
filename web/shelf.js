/* 听书 · AudioBook Web —— 书架：列表 / 搜索 / 书籍编辑 / 导入
 * 由原 app.js 拆分（阶段 5.2）；经典脚本共享全局作用域，按 index.html 顺序加载。
 */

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
