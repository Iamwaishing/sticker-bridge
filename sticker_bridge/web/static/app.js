(() => {
  const DEMO_URL = "https://e.kakao.com/t/mangomee-meme-collection?t_obj=search";
  const STORAGE_KEY = "sticker_bridge_creds_v1";

  const state = {
    pack: null,
    selected: new Set(),
    mode: "url", // "url" | "upload"
    pollTimer: null,
    authRequired: false,
    authenticated: true,
    serverCreds: { telegram_configured: false },
    creds: loadCreds(),
  };

  // DOM refs
  const $ = (id) => document.getElementById(id);
  const el = {
    lockScreen: $("lock-screen"),
    lockForm: $("lock-form"),
    inputAppPassword: $("input-app-password"),
    btnUnlock: $("btn-unlock"),
    lockError: $("lock-error"),
    appShell: $("app-shell"),
    authLogoutBox: $("auth-logout-box"),
    btnLogout: $("btn-logout"),

    tabUrl: $("tab-url"),
    tabUpload: $("tab-upload"),
    panelUrl: $("panel-url"),
    panelUpload: $("panel-upload"),
    inputUrl: $("input-url"),
    inputFiles: $("input-files"),
    btnPaste: $("btn-paste"),
    btnFetch: $("btn-fetch"),
    btnDemo: $("btn-demo"),
    fetchError: $("fetch-error"),

    sectionPack: $("section-pack"),
    packCover: $("pack-cover"),
    packSourceBadge: $("pack-source-badge"),
    packAnimBadge: $("pack-anim-badge"),
    packCountBadge: $("pack-count-badge"),
    inputTitle: $("input-pack-title"),
    inputAuthor: $("input-pack-author"),
    selectedCounter: $("selected-counter"),
    btnSelectAll: $("btn-select-all"),
    btnSelectNone: $("btn-select-none"),
    chkForceStatic: $("chk-force-static"),
    stickerGrid: $("sticker-grid"),

    sectionTargets: $("section-targets"),
    inputEmoji: $("input-emoji"),
    chkWa: $("chk-target-whatsapp"),
    chkTg: $("chk-target-telegram"),
    chkTgUpload: $("chk-tg-upload"),

    sectionJob: $("section-job"),
    jobProgressBox: $("job-progress-box"),
    jobStatusTitle: $("job-status-title"),
    jobPercent: $("job-percent"),
    jobProgressBar: $("job-progress-bar"),
    jobStatusMsg: $("job-status-msg"),
    jobError: $("job-error"),
    jobResults: $("job-results"),

    stickyBar: $("sticky-bar"),
    stickyCount: $("sticky-count"),
    stickyTargets: $("sticky-targets"),
    btnConvert: $("btn-convert"),

    btnOpenSettings: $("btn-open-settings"),
    btnCloseSettings: $("btn-close-settings"),
    modalBackdrop: $("modal-backdrop"),
    credDot: $("cred-dot"),
    credTgToken: $("cred-tg-token"),
    credTgUserId: $("cred-tg-userid"),
    serverTgHint: $("server-tg-hint"),
    btnSaveCreds: $("btn-save-creds"),
    btnClearCreds: $("btn-clear-creds"),
    toast: $("toast"),
  };

  function loadCreds() {
    try {
      return JSON.parse(localStorage.getItem(STORAGE_KEY) || "{}");
    } catch {
      return {};
    }
  }

  function saveCreds(creds) {
    state.creds = creds;
    localStorage.setItem(STORAGE_KEY, JSON.stringify(creds));
    syncCredUI();
  }

  function hasTgCreds() {
    return Boolean(
      (state.creds.tgToken && state.creds.tgUserId) || state.serverCreds.telegram_configured
    );
  }

  function syncCredUI() {
    el.credTgToken.value = state.creds.tgToken || "";
    el.credTgUserId.value = state.creds.tgUserId || "";
    el.credDot.classList.toggle("hidden", !hasTgCreds());
    el.serverTgHint.classList.toggle("hidden", !state.serverCreds.telegram_configured);
    el.authLogoutBox.classList.toggle("hidden", !state.authRequired);
  }

  function applyAuthView() {
    const locked = state.authRequired && !state.authenticated;
    el.lockScreen.classList.toggle("hidden", !locked);
    el.appShell.classList.toggle("hidden", locked);
    if (locked) {
      el.inputAppPassword.focus();
    }
  }

  let toastTimer = null;
  function showToast(msg) {
    el.toast.textContent = msg;
    el.toast.classList.remove("hidden");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.toast.classList.add("hidden"), 2400);
  }

  function formatSize(bytes) {
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
  }

  function proxyUrl(url) {
    if (!url) return "";
    if (url.startsWith("/")) return url;
    return `/api/proxy-image?url=${encodeURIComponent(url)}`;
  }

  function setError(box, msg) {
    if (!msg) {
      box.classList.add("hidden");
      box.textContent = "";
    } else {
      box.textContent = msg;
      box.classList.remove("hidden");
    }
  }

  async function readJson(resp, fallbackMsg) {
    if (resp.status === 401 && state.authRequired) {
      state.authenticated = false;
      applyAuthView();
      throw new Error("登入已過期，請重新輸入密碼。");
    }
    const text = await resp.text();
    let data = null;
    try {
      data = text ? JSON.parse(text) : {};
    } catch {
      if (!resp.ok) {
        throw new Error(`${fallbackMsg}（HTTP ${resp.status}）`);
      }
      throw new Error(fallbackMsg);
    }
    if (!resp.ok) {
      throw new Error((data && data.detail) || `${fallbackMsg}（HTTP ${resp.status}）`);
    }
    return data;
  }

  // Unlock login handler
  el.lockForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const password = el.inputAppPassword.value;
    if (!password) return;
    setError(el.lockError, null);
    el.btnUnlock.disabled = true;
    el.btnUnlock.textContent = "驗證中...";
    try {
      const resp = await fetch("/api/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ password }),
      });
      const text = await resp.text();
      let data = {};
      try { data = text ? JSON.parse(text) : {}; } catch {}
      if (!resp.ok) {
        throw new Error(data.detail || `驗證失敗（HTTP ${resp.status}）`);
      }
      el.inputAppPassword.value = "";
      state.authenticated = true;
      applyAuthView();
      syncCredUI();
      showToast("已解鎖進入");
    } catch (err) {
      setError(el.lockError, err.message);
    } finally {
      el.btnUnlock.disabled = false;
      el.btnUnlock.textContent = "解鎖進入";
    }
  });

  el.btnLogout.addEventListener("click", async () => {
    await fetch("/api/auth/logout", { method: "POST" }).catch(() => {});
    state.authenticated = false;
    closeModal();
    applyAuthView();
    showToast("已鎖定網站");
  });

  // Tabs
  function switchTab(mode) {
    state.mode = mode;
    el.tabUrl.classList.toggle("active", mode === "url");
    el.tabUrl.setAttribute("aria-selected", String(mode === "url"));
    el.tabUpload.classList.toggle("active", mode === "upload");
    el.tabUpload.setAttribute("aria-selected", String(mode === "upload"));
    el.panelUrl.classList.toggle("hidden", mode !== "url");
    el.panelUpload.classList.toggle("hidden", mode !== "upload");
    setError(el.fetchError, null);
  }

  el.tabUrl.addEventListener("click", () => switchTab("url"));
  el.tabUpload.addEventListener("click", () => switchTab("upload"));

  // Clipboard paste
  el.btnPaste.addEventListener("click", async () => {
    try {
      const text = await navigator.clipboard.readText();
      if (text) {
        el.inputUrl.value = text.trim();
        showToast("已貼上連結");
      }
    } catch {
      el.inputUrl.focus();
      showToast("請長按輸入框貼上連結");
    }
  });

  // Demo pack
  el.btnDemo.addEventListener("click", () => {
    el.inputUrl.value = DEMO_URL;
    fetchPackFromUrl(DEMO_URL);
  });

  // Fetch URL
  el.btnFetch.addEventListener("click", () => {
    fetchPackFromUrl(el.inputUrl.value.trim());
  });

  el.inputUrl.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      fetchPackFromUrl(el.inputUrl.value.trim());
    }
  });

  async function fetchPackFromUrl(url) {
    if (!url) {
      setError(el.fetchError, "請先貼上貼圖網址（例如 https://e.kakao.com/t/...）。");
      return;
    }
    setError(el.fetchError, null);
    el.btnFetch.disabled = true;
    el.btnFetch.querySelector(".btn-text").textContent = "抓取中...";
    try {
      const resp = await fetch("/api/fetch", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url }),
      });
      const data = await readJson(resp, "抓取貼圖失敗");
      renderPack(data);
    } catch (err) {
      setError(el.fetchError, err.message);
    } finally {
      el.btnFetch.disabled = false;
      el.btnFetch.querySelector(".btn-text").textContent = "抓取貼圖預覽";
    }
  }

  // Mobile local file upload
  el.inputFiles.addEventListener("change", async () => {
    const files = Array.from(el.inputFiles.files || []);
    if (!files.length) return;
    setError(el.fetchError, null);
    const fd = new FormData();
    files.forEach((f) => fd.append("files", f));
    fd.append("title", "我的手機貼圖包");
    fd.append("author", "Sticker Bridge");
    showToast(`正在載入 ${files.length} 張圖片...`);
    try {
      const resp = await fetch("/api/upload-local", { method: "POST", body: fd });
      const data = await readJson(resp, "上傳失敗");
      renderPack(data);
    } catch (err) {
      setError(el.fetchError, err.message);
    }
  });

  // Render pack preview
  function renderPack(pack) {
    state.pack = pack;
    state.selected = new Set(pack.stickers.map((s) => s.index));

    const coverSrc = pack.cover_url || (pack.stickers[0] && pack.stickers[0].preview_url) || "";
    el.packCover.src = proxyUrl(coverSrc);
    el.packSourceBadge.textContent = (pack.source || "PACK").toUpperCase();
    el.packAnimBadge.textContent = pack.is_animated ? "動態貼圖" : "靜態貼圖";
    el.packCountBadge.textContent = `${pack.count} 張`;
    el.inputTitle.value = pack.title || "";
    el.inputAuthor.value = pack.author || "";

    el.stickerGrid.innerHTML = "";
    pack.stickers.forEach((sticker) => {
      const tile = document.createElement("button");
      tile.type = "button";
      tile.className = "sticker-tile selected";
      tile.dataset.index = String(sticker.index);
      tile.setAttribute("role", "listitem");
      tile.setAttribute("aria-pressed", "true");
      tile.innerHTML = `
        <img src="${proxyUrl(sticker.preview_url || sticker.static_url)}" alt="貼圖 #${sticker.index}" loading="lazy" />
        <span class="tile-check">✓</span>
        <span class="tile-num">#${sticker.index}</span>
      `;
      tile.addEventListener("click", () => toggleSticker(sticker.index, tile));
      el.stickerGrid.appendChild(tile);
    });

    el.sectionPack.classList.remove("hidden");
    el.sectionTargets.classList.remove("hidden");
    el.stickyBar.classList.remove("hidden");
    el.sectionJob.classList.add("hidden");
    updateSelectionSummary();
    el.sectionPack.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  function toggleSticker(index, tileEl) {
    if (state.selected.has(index)) {
      state.selected.delete(index);
      tileEl.classList.remove("selected");
      tileEl.setAttribute("aria-pressed", "false");
    } else {
      state.selected.add(index);
      tileEl.classList.add("selected");
      tileEl.setAttribute("aria-pressed", "true");
    }
    updateSelectionSummary();
  }

  el.btnSelectAll.addEventListener("click", () => {
    if (!state.pack) return;
    state.selected = new Set(state.pack.stickers.map((s) => s.index));
    el.stickerGrid.querySelectorAll(".sticker-tile").forEach((t) => {
      t.classList.add("selected");
      t.setAttribute("aria-pressed", "true");
    });
    updateSelectionSummary();
  });

  el.btnSelectNone.addEventListener("click", () => {
    state.selected.clear();
    el.stickerGrid.querySelectorAll(".sticker-tile").forEach((t) => {
      t.classList.remove("selected");
      t.setAttribute("aria-pressed", "false");
    });
    updateSelectionSummary();
  });

  function getSelectedTargets() {
    const out = [];
    if (el.chkWa.checked) out.push("whatsapp");
    if (el.chkTg.checked) out.push("telegram");
    return out;
  }

  function updateSelectionSummary() {
    const total = state.pack ? state.pack.stickers.length : 0;
    const count = state.selected.size;
    el.selectedCounter.textContent = `已選 ${count} / ${total} 張`;
    el.stickyCount.textContent = `${count} 張貼圖`;

    const labelMap = { whatsapp: "WhatsApp", telegram: "Telegram" };
    const targets = getSelectedTargets();
    el.stickyTargets.textContent = targets.length
      ? targets.map((t) => labelMap[t]).join(" · ")
      : "未選擇目標平台";
    el.btnConvert.disabled = count === 0 || targets.length === 0;
  }

  [el.chkWa, el.chkTg].forEach((chk) => {
    chk.addEventListener("change", () => {
      const card = chk.closest(".target-card");
      if (card) card.classList.toggle("selected", chk.checked);
      updateSelectionSummary();
    });
  });

  // Auto-upload toggle gently prompts credentials if missing
  el.chkTgUpload.addEventListener("change", () => {
    if (el.chkTgUpload.checked && !hasTgCreds()) {
      openModal();
      showToast("請填寫 Telegram Bot Token 同 User ID");
    }
  });

  // Start conversion
  el.btnConvert.addEventListener("click", async () => {
    if (!state.pack) return;
    const targets = getSelectedTargets();
    if (!targets.length || !state.selected.size) return;

    const payload = {
      url: state.pack.source === "local" ? null : state.pack.source_url,
      local_pack_id: state.pack.source === "local" ? state.pack.pack_id : null,
      source: state.pack.source,
      targets,
      selected_indices: Array.from(state.selected).sort((a, b) => a - b),
      title: el.inputTitle.value.trim() || state.pack.title,
      author: el.inputAuthor.value.trim() || state.pack.author,
      force_static: el.chkForceStatic.checked,
      default_emoji: el.inputEmoji.value.trim() || "😊",
      telegram_upload: el.chkTgUpload.checked,
      telegram_bot_token: el.chkTgUpload.checked ? state.creds.tgToken || null : null,
      telegram_user_id: el.chkTgUpload.checked ? state.creds.tgUserId || null : null,
    };

    el.btnConvert.disabled = true;
    el.btnConvert.textContent = "轉換中...";
    el.sectionJob.classList.remove("hidden");
    el.jobProgressBox.classList.remove("hidden");
    el.jobResults.classList.add("hidden");
    setError(el.jobError, null);
    el.jobStatusTitle.textContent = "正在處理貼圖...";
    el.jobPercent.textContent = "5%";
    el.jobProgressBar.style.width = "5%";
    el.jobStatusMsg.textContent = "正在建立任務與下載貼圖原檔...";
    el.sectionJob.scrollIntoView({ behavior: "smooth", block: "start" });

    try {
      const resp = await fetch("/api/convert", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await readJson(resp, "建立轉換任務失敗");
      pollJob(data.job_id);
    } catch (err) {
      setError(el.jobError, err.message);
      el.btnConvert.disabled = false;
      el.btnConvert.textContent = "開始轉換";
    }
  });

  function pollJob(jobId) {
    clearInterval(state.pollTimer);

    const tick = async () => {
      try {
        const resp = await fetch(`/api/jobs/${jobId}`);
        const data = await readJson(resp, "無法查詢進度");

        let pct = 12;
        if (data.status === "completed") {
          pct = 100;
        } else if (data.total > 0) {
          const activeStages = ["download", ...getSelectedTargets()];
          const sIdx = Math.max(0, activeStages.indexOf(data.stage));
          const perStage = 90 / activeStages.length;
          pct = Math.min(96, Math.round(6 + sIdx * perStage + (data.current / data.total) * perStage));
        }
        el.jobPercent.textContent = `${pct}%`;
        el.jobProgressBar.style.width = `${pct}%`;
        el.jobStatusMsg.textContent = data.message || "處理中...";

        if (data.status === "completed") {
          clearInterval(state.pollTimer);
          el.jobStatusTitle.textContent = "轉換完成！";
          renderResults(data.results || {});
          el.btnConvert.disabled = false;
          el.btnConvert.textContent = "再次轉換";
        } else if (data.status === "failed") {
          clearInterval(state.pollTimer);
          el.jobStatusTitle.textContent = "轉換失敗";
          setError(el.jobError, data.error || "未知錯誤");
          el.btnConvert.disabled = false;
          el.btnConvert.textContent = "重試轉換";
        }
      } catch (err) {
        clearInterval(state.pollTimer);
        setError(el.jobError, err.message);
        el.btnConvert.disabled = false;
        el.btnConvert.textContent = "開始轉換";
      }
    };

    tick();
    state.pollTimer = setInterval(tick, 900);
  }

  function renderResults(results) {
    el.jobResults.innerHTML = "";
    const meta = {
      whatsapp: {
        name: "WhatsApp",
        dot: "dot-wa",
        short: "WA",
        primaryClass: "action-wa",
        tip: "手機匯入：下載 .wastickers 後點開檔案，選擇用「Sticker Maker」或「Sticker.ly」開啟即可一鍵加入 WhatsApp。",
      },
      telegram: {
        name: "Telegram",
        dot: "dot-tg",
        short: "TG",
        primaryClass: "action-tg",
        tip: "如未開啟 Bot 一鍵上架，可解壓 ZIP 後向 @Stickers 輸入 /newvideo（動圖）或 /newpack 上傳。",
      },
    };

    Object.entries(results).forEach(([key, res]) => {
      const m = meta[key] || { name: key, dot: "", short: key.slice(0, 2).toUpperCase(), primaryClass: "action-secondary", tip: "" };
      const card = document.createElement("div");
      card.className = "result-card";

      const statsText = res.success && res.stats
        ? `${res.sticker_count} 張 · ${res.stats.format || ""} · 最大 ${res.stats.max_kb} KB`
        : "失敗";

      let html = `
        <div class="result-top">
          <div class="result-title">
            <span class="platform-dot ${m.dot}">${m.short}</span>
            <span>${m.name}</span>
          </div>
          <span class="result-stats">${statsText}</span>
        </div>
      `;

      if (!res.success) {
        html += `<div class="alert-error">${escapeHtml(res.error || "轉換失敗")}</div>`;
      } else {
        html += `<div class="result-actions">`;

        (res.links || []).forEach((ln) => {
          html += `
            <div class="copy-row">
              <a class="action-link ${m.primaryClass}" href="${escapeAttr(ln.url)}" target="_blank" rel="noopener">
                <span>${escapeHtml(ln.label)}</span>
                <span class="action-meta">開啟 ↗</span>
              </a>
              <button type="button" class="btn-copy" data-copy="${escapeAttr(ln.url)}">複製</button>
            </div>
          `;
          if (ln.deep_link) {
            html += `
              <a class="action-link action-secondary" href="${escapeAttr(ln.deep_link)}">
                <span>手機 App 直接跳轉加入</span>
                <span class="action-meta">App ↗</span>
              </a>
            `;
          }
        });

        (res.artifacts || []).forEach((art, idx) => {
          const isPrimary = idx === 0 && !(res.links && res.links.length);
          const cls = isPrimary ? m.primaryClass : "action-secondary";
          html += `
            <a class="action-link ${cls}" href="${escapeAttr(art.download_url)}" download="${escapeAttr(art.filename)}">
              <span>${escapeHtml(art.label)}</span>
              <span class="action-meta">${formatSize(art.size_bytes)}</span>
            </a>
          `;
        });

        html += `</div>`;
        if (m.tip) {
          html += `<p class="result-tip">${m.tip}</p>`;
        }
        if (res.warnings && res.warnings.length) {
          html += `<div class="result-warnings">${res.warnings.map(escapeHtml).join("<br/>")}</div>`;
        }
      }

      card.innerHTML = html;
      el.jobResults.appendChild(card);
    });

    el.jobResults.querySelectorAll("[data-copy]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await navigator.clipboard.writeText(btn.dataset.copy);
          showToast("已複製貼圖安裝連結！");
        } catch {
          showToast("請手動複製連結");
        }
      });
    });

    el.jobResults.classList.remove("hidden");
  }

  function escapeHtml(str) {
    return String(str)
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;");
  }

  function escapeAttr(str) {
    return escapeHtml(str).replaceAll('"', "&quot;");
  }

  // Modal controls
  function openModal() {
    syncCredUI();
    el.modalBackdrop.classList.remove("hidden");
  }
  function closeModal() {
    el.modalBackdrop.classList.add("hidden");
  }

  el.btnOpenSettings.addEventListener("click", openModal);
  el.btnCloseSettings.addEventListener("click", closeModal);
  el.modalBackdrop.addEventListener("click", (e) => {
    if (e.target === el.modalBackdrop) closeModal();
  });
  document.querySelectorAll("[data-open-cred]").forEach((btn) => {
    btn.addEventListener("click", openModal);
  });

  el.btnSaveCreds.addEventListener("click", () => {
    saveCreds({
      tgToken: el.credTgToken.value.trim(),
      tgUserId: el.credTgUserId.value.trim(),
    });
    closeModal();
    showToast("已儲存憑證設定於本機瀏覽器");
  });

  el.btnClearCreds.addEventListener("click", () => {
    saveCreds({});
    showToast("已清除本機憑證");
  });

  // Boot: check server health & auth state
  fetch("/api/health")
    .then((r) => r.json())
    .then((data) => {
      state.authRequired = Boolean(data.auth_required);
      state.authenticated = Boolean(data.authenticated);
      if (data.server_credentials) {
        state.serverCreds = data.server_credentials;
      }
      applyAuthView();
      syncCredUI();
    })
    .catch(() => {
      applyAuthView();
      syncCredUI();
    });

  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
  }
})();
