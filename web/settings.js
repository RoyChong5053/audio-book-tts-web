/* 听书 · AudioBook Web —— 设置弹窗：TTS / Profile / 主题 / 分块 / 存储
 * 由原 app.js 拆分（阶段 5.2）；经典脚本共享全局作用域，按 index.html 顺序加载。
 */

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
