(() => {
  const CLIENT_VERSION = document.body.dataset.appVersion || "0.3.1";
  const isIOS =
    /iPad|iPhone|iPod/.test(navigator.userAgent) ||
    (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  const isStandalone =
    window.matchMedia("(display-mode: standalone)").matches || Boolean(window.navigator.standalone);

  // Hard lock all iOS/mobile zoom gestures (pinch, double-tap, wheel zoom)
  ["gesturestart", "gesturechange", "gestureend"].forEach((evt) => {
    document.addEventListener(evt, (e) => e.preventDefault(), { passive: false });
  });
  document.addEventListener(
    "touchmove",
    (e) => {
      if (e.touches && e.touches.length > 1) {
        e.preventDefault();
      }
    },
    { passive: false }
  );
  let lastTouchEnd = 0;
  document.addEventListener(
    "touchend",
    (e) => {
      const target = e.target;
      if (target && target.closest && target.closest("button, a, input, textarea, label")) {
        return;
      }
      const now = Date.now();
      if (now - lastTouchEnd <= 300) {
        e.preventDefault();
      }
      lastTouchEnd = now;
    },
    { passive: false }
  );

  const state = {
    pack: null,
    selected: new Set(),
    mode: "url",
    pollTimer: null,
    authRequired: false,
    authenticated: true,
    buildSha: "",
    cachedFiles: new Map(),
    prefetchPromises: new Map(),
  };

  const $ = (id) => document.getElementById(id);
  const el = {
    lockScreen: $("lock-screen"),
    lockForm: $("lock-form"),
    inputAppPassword: $("input-app-password"),
    btnUnlock: $("btn-unlock"),
    lockError: $("lock-error"),
    appShell: $("app-shell"),
    btnClearCache: $("btn-clear-cache"),
    btnLogout: $("btn-logout"),

    updateBanner: $("update-banner"),
    updateBannerTitle: $("update-banner-title"),
    updateBannerDesc: $("update-banner-desc"),
    btnApplyUpdate: $("btn-apply-update"),
    headerVer: $("header-ver"),
    footerVersion: $("footer-version"),
    footerStatus: $("footer-status"),
    btnCheckUpdate: $("btn-check-update"),

    tabUrl: $("tab-url"),
    tabUpload: $("tab-upload"),
    panelUrl: $("panel-url"),
    panelUpload: $("panel-upload"),
    inputUrl: $("input-url"),
    inputFiles: $("input-files"),
    btnPaste: $("btn-paste"),
    batchBar: $("batch-bar"),
    batchCountPill: $("batch-count-pill"),
    btnClearUrls: $("btn-clear-urls"),
    chkBatchStatic: $("chk-batch-static"),
    btnFetch: $("btn-fetch"),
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
    btnConvert: $("btn-convert"),
    toast: $("toast"),
  };

  function applyAuthView() {
    const locked = state.authRequired && !state.authenticated;
    el.lockScreen.classList.toggle("hidden", !locked);
    el.appShell.classList.toggle("hidden", locked);
    el.btnLogout.classList.toggle("hidden", !state.authRequired);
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

  async function purgeBrowserCaches() {
    try {
      if ("caches" in window) {
        const keys = await caches.keys();
        await Promise.all(keys.map((k) => caches.delete(k)));
      }
      if ("serviceWorker" in navigator) {
        const regs = await navigator.serviceWorker.getRegistrations();
        await Promise.all(regs.map((r) => r.update().catch(() => {})));
      }
    } catch {}
  }

  // Version & Update Check
  async function checkForUpdate(interactive = false) {
    if (interactive) {
      el.btnCheckUpdate.classList.add("spinning");
      el.btnCheckUpdate.disabled = true;
    }
    try {
      const resp = await fetch(`/api/check-update?client_version=${encodeURIComponent(CLIENT_VERSION)}`, {
        cache: "no-store",
      });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = await resp.json();
      if (data.build_sha) {
        state.buildSha = data.build_sha;
        el.footerVersion.textContent = `Sticker Bridge v${CLIENT_VERSION} · ${data.build_sha}`;
      }

      if (data.client_outdated) {
        el.updateBannerTitle.textContent = `發現新版本 v${data.current_version}`;
        el.updateBannerDesc.textContent = "伺服器已更新，按右側按鈕即可載入最新版";
        el.updateBanner.classList.remove("hidden");
        el.footerStatus.textContent = `可更新至 v${data.current_version}`;
        if (interactive) showToast(`發現新版本 v${data.current_version}！`);
      } else if (data.repo_has_newer) {
        el.updateBannerTitle.textContent = `GitHub 有新提交（${data.latest_sha}）`;
        el.updateBannerDesc.textContent = "Railway 正在自動部署中，稍候按此刷新";
        el.updateBanner.classList.remove("hidden");
        el.footerStatus.textContent = `新提交 ${data.latest_sha} 部署中`;
        if (interactive) showToast("GitHub 有新版本，等待 Railway 完成部署");
      } else {
        el.updateBanner.classList.add("hidden");
        el.footerStatus.textContent = "目前已是最新版本";
        if (interactive) showToast(`已是最新版本 (v${CLIENT_VERSION})`);
      }
    } catch {
      if (interactive) showToast("未能連線檢查更新，請稍後再試");
    } finally {
      if (interactive) {
        el.btnCheckUpdate.classList.remove("spinning");
        el.btnCheckUpdate.disabled = false;
      }
    }
  }

  el.btnCheckUpdate.addEventListener("click", () => checkForUpdate(true));

  el.btnApplyUpdate.addEventListener("click", async () => {
    el.btnApplyUpdate.disabled = true;
    el.btnApplyUpdate.textContent = "更新中...";
    await purgeBrowserCaches();
    window.location.reload();
  });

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
    applyAuthView();
    showToast("已鎖定網站");
  });

  el.btnClearCache.addEventListener("click", async () => {
    await purgeBrowserCaches();
    try {
      localStorage.clear();
      sessionStorage.clear();
    } catch {}
    clearInterval(state.pollTimer);
    state.pack = null;
    state.selected.clear();
    state.cachedFiles.clear();
    state.prefetchPromises.clear();
    el.inputUrl.value = "";
    el.inputFiles.value = "";
    syncUrlInputUi();
    el.packCover.removeAttribute("src");
    el.stickerGrid.innerHTML = "";
    el.jobResults.innerHTML = "";
    el.sectionPack.classList.add("hidden");
    el.sectionJob.classList.add("hidden");
    el.stickyBar.classList.add("hidden");
    setError(el.fetchError, null);
    setError(el.jobError, null);
    showToast("已即時清除網頁快取同預覽紀錄！");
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

  function extractUrls(raw) {
    const text = String(raw || "").trim();
    if (!text) return [];
    const matches = text.match(/https?:\/\/[^\s<>"'，。、；！？）】]+/gi) || [];
    const seen = new Set();
    const out = [];
    for (const m of matches) {
      const cleaned = m.replace(/[.,;!?)\]]+$/, "");
      if (cleaned && !seen.has(cleaned)) {
        seen.add(cleaned);
        out.push(cleaned);
      }
    }
    if (out.length) return out;
    // Fallback for bare links without scheme (e.g. e.kakao.com/t/...)
    for (const line of text.split(/\s+/)) {
      const cleaned = line.trim();
      if (cleaned && !seen.has(cleaned)) {
        seen.add(cleaned);
        out.push(cleaned);
      }
    }
    return out;
  }

  function syncUrlInputUi() {
    el.inputUrl.style.height = "auto";
    el.inputUrl.style.height = `${Math.min(el.inputUrl.scrollHeight, 136)}px`;
    const urls = extractUrls(el.inputUrl.value);
    const isBatch = urls.length >= 2;
    el.batchBar.classList.toggle("hidden", !isBatch);
    if (isBatch) {
      el.batchCountPill.textContent = `批量 ${urls.length} 套`;
      if (!el.btnFetch.disabled) {
        el.btnFetch.querySelector(".btn-text").textContent = `批量轉換 ${urls.length} 套並打包 (.zip)`;
      }
    } else if (!el.btnFetch.disabled) {
      el.btnFetch.querySelector(".btn-text").textContent = "抓取貼圖預覽";
    }
  }

  el.inputUrl.addEventListener("input", syncUrlInputUi);

  el.btnClearUrls.addEventListener("click", () => {
    el.inputUrl.value = "";
    syncUrlInputUi();
    setError(el.fetchError, null);
    el.inputUrl.focus();
  });

  // Smart clipboard paste: appends new link(s) on a new line when links already exist
  el.btnPaste.addEventListener("click", async () => {
    try {
      const text = (await navigator.clipboard.readText()).trim();
      if (!text) return;
      const existing = extractUrls(el.inputUrl.value);
      const incoming = extractUrls(text);
      if (existing.length && incoming.length) {
        const existingSet = new Set(existing);
        const added = incoming.filter((u) => !existingSet.has(u));
        if (!added.length) {
          showToast("呢條連結已經喺清單入面");
          return;
        }
        el.inputUrl.value = `${el.inputUrl.value.trimEnd()}\n${added.join("\n")}`;
        syncUrlInputUi();
        showToast(`已加入，共 ${existing.length + added.length} 條連結`);
      } else {
        el.inputUrl.value = text;
        syncUrlInputUi();
        const total = extractUrls(el.inputUrl.value).length;
        showToast(total >= 2 ? `已貼上 ${total} 條連結` : "已貼上連結");
      }
    } catch {
      el.inputUrl.focus();
      showToast("請長按輸入框貼上連結");
    }
  });

  function handleUrlSubmit() {
    const urls = extractUrls(el.inputUrl.value);
    if (!urls.length) {
      setError(el.fetchError, "請先貼上貼圖網址（例如 https://e.kakao.com/t/...）。");
      return;
    }
    if (urls.length === 1) {
      fetchPackFromUrl(urls[0]);
    } else {
      startBatchConvert(urls);
    }
  }

  el.btnFetch.addEventListener("click", handleUrlSubmit);

  el.inputUrl.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) {
      e.preventDefault();
      handleUrlSubmit();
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
      syncUrlInputUi();
    }
  }

  async function startBatchConvert(urls) {
    if (urls.length > 30) {
      setError(el.fetchError, "每次批量轉換最多支援 30 套貼圖，請分批進行。");
      return;
    }
    setError(el.fetchError, null);
    el.btnFetch.disabled = true;
    el.btnFetch.querySelector(".btn-text").textContent = `批量轉換中 (${urls.length} 套)...`;
    el.sectionPack.classList.add("hidden");
    el.stickyBar.classList.add("hidden");
    el.sectionJob.classList.remove("hidden");
    el.jobProgressBox.classList.remove("hidden");
    el.jobResults.classList.add("hidden");
    setError(el.jobError, null);
    el.jobStatusTitle.textContent = `正在批量轉換 ${urls.length} 套貼圖...`;
    el.jobPercent.textContent = "2%";
    el.jobProgressBar.style.width = "2%";
    el.jobStatusMsg.textContent = "正在準備批量轉換任務...";
    el.sectionJob.scrollIntoView({ behavior: "smooth", block: "start" });

    try {
      const resp = await fetch("/api/convert-batch", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          urls,
          force_static: el.chkBatchStatic.checked,
        }),
      });
      const data = await readJson(resp, "建立批量轉換任務失敗");
      pollJob(data.job_id);
    } catch (err) {
      setError(el.jobError, err.message);
      el.btnFetch.disabled = false;
      syncUrlInputUi();
    }
  }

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

  function updateSelectionSummary() {
    const total = state.pack ? state.pack.stickers.length : 0;
    const count = state.selected.size;
    el.selectedCounter.textContent = `已選 ${count} / ${total} 張`;
    el.stickyCount.textContent = `${count} 張貼圖`;
    el.btnConvert.disabled = count === 0;
  }

  el.btnConvert.addEventListener("click", async () => {
    if (!state.pack || !state.selected.size) return;

    const payload = {
      url: state.pack.source === "local" ? null : state.pack.source_url,
      local_pack_id: state.pack.source === "local" ? state.pack.pack_id : null,
      source: state.pack.source,
      targets: ["whatsapp"],
      selected_indices: Array.from(state.selected).sort((a, b) => a - b),
      title: el.inputTitle.value.trim() || state.pack.title,
      author: el.inputAuthor.value.trim() || state.pack.author,
      force_static: el.chkForceStatic.checked,
    };

    el.btnConvert.disabled = true;
    el.btnConvert.textContent = "轉換中...";
    el.sectionJob.classList.remove("hidden");
    el.jobProgressBox.classList.remove("hidden");
    el.jobResults.classList.add("hidden");
    setError(el.jobError, null);
    el.jobStatusTitle.textContent = "正在轉成 WhatsApp 貼圖...";
    el.jobPercent.textContent = "5%";
    el.jobProgressBar.style.width = "5%";
    el.jobStatusMsg.textContent = "正在下載並壓縮成 512×512 動態 WebP...";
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
      el.btnConvert.textContent = "轉成 WhatsApp";
    }
  });

  function pollJob(jobId) {
    clearInterval(state.pollTimer);

    const tick = async () => {
      try {
        const resp = await fetch(`/api/jobs/${jobId}`, { cache: "no-store" });
        const data = await readJson(resp, "無法查詢進度");

        let pct = 12;
        if (data.status === "completed") {
          pct = 100;
        } else if (data.total > 0) {
          if (data.stage === "batch") {
            pct = Math.max(3, Math.min(97, Math.round((data.current / data.total) * 100)));
          } else {
            const base = data.stage === "whatsapp" ? 50 : 6;
            pct = Math.min(96, Math.round(base + (data.current / data.total) * 44));
          }
        }
        el.jobPercent.textContent = `${pct}%`;
        el.jobProgressBar.style.width = `${pct}%`;
        el.jobStatusMsg.textContent = data.message || "處理中...";

        if (data.status === "completed") {
          clearInterval(state.pollTimer);
          el.jobStatusTitle.textContent =
            data.stage === "batch" ? "批量 WhatsApp 貼圖包已完成！" : "WhatsApp 貼圖包已完成！";
          renderResults(data.results || {});
          el.btnConvert.disabled = false;
          el.btnConvert.textContent = "再次轉換";
          el.btnFetch.disabled = false;
          syncUrlInputUi();
        } else if (data.status === "failed") {
          clearInterval(state.pollTimer);
          el.jobStatusTitle.textContent = "轉換失敗";
          setError(el.jobError, data.error || "未知錯誤");
          el.btnConvert.disabled = false;
          el.btnConvert.textContent = "重試轉換";
          el.btnFetch.disabled = false;
          syncUrlInputUi();
        }
      } catch (err) {
        clearInterval(state.pollTimer);
        setError(el.jobError, err.message);
        el.btnConvert.disabled = false;
        el.btnConvert.textContent = "轉成 WhatsApp";
        el.btnFetch.disabled = false;
        syncUrlInputUi();
      }
    };

    tick();
    state.pollTimer = setInterval(tick, 800);
  }

  function buildShareableFile(blob, art) {
    const primaryType = art.mime_type || "application/octet-stream";
    let file = new File([blob], art.filename, { type: primaryType });
    if (
      typeof navigator.canShare === "function" &&
      !navigator.canShare({ files: [file] }) &&
      primaryType !== "application/octet-stream"
    ) {
      const fallback = new File([blob], art.filename, { type: "application/octet-stream" });
      if (navigator.canShare({ files: [fallback] })) {
        file = fallback;
      }
    }
    return file;
  }

  function prefetchArtifactFile(art) {
    const existing = state.cachedFiles.get(art.download_url);
    if (existing) return Promise.resolve(existing);

    const inflight = state.prefetchPromises.get(art.download_url);
    if (inflight) return inflight;

    const task = (async () => {
      try {
        const resp = await fetch(art.download_url, { cache: "no-store" });
        if (!resp.ok) return null;
        const blob = await resp.blob();
        const file = buildShareableFile(blob, art);
        state.cachedFiles.set(art.download_url, file);
        return file;
      } catch {
        return null;
      } finally {
        state.prefetchPromises.delete(art.download_url);
      }
    })();

    state.prefetchPromises.set(art.download_url, task);
    return task;
  }

  function triggerSafeDownload(art) {
    // Avoid target="_blank" after async waits because iOS Safari silently blocks popup clicks.
    window.location.assign(art.download_url);
  }

  function handleArtifactShare(art, btn) {
    const labelSpan = btn.querySelector(".action-label");
    const metaSpan = btn.querySelector(".action-meta");
    const baseLabel = btn.dataset.baseLabel || (labelSpan ? labelSpan.textContent : art.label);

    if (typeof navigator.share === "function") {
      const cached = state.cachedFiles.get(art.download_url);
      if (cached) {
        // Call navigator.share synchronously inside the click handler (zero await before share)
        // so iOS transient user-activation never expires.
        if (!navigator.canShare || navigator.canShare({ files: [cached] })) {
          navigator
            .share({ files: [cached] })
            .then(() => {
              if (labelSpan) labelSpan.textContent = baseLabel;
            })
            .catch((err) => {
              if (err && err.name === "AbortError") return;
              showToast("改用直接下載檔案...");
              triggerSafeDownload(art);
            });
          return;
        }
        triggerSafeDownload(art);
        return;
      }

      // Not cached yet: finish the single shared download, then share (or prompt one-tap save if gesture expired)
      btn.disabled = true;
      if (labelSpan) labelSpan.textContent = "載入檔案中...";
      prefetchArtifactFile(art)
        .then(async (file) => {
          btn.disabled = false;
          if (metaSpan) metaSpan.textContent = `已就緒 · ${formatSize(art.size_bytes)}`;
          if (!file) {
            if (labelSpan) labelSpan.textContent = baseLabel;
            if (metaSpan) metaSpan.textContent = formatSize(art.size_bytes);
            showToast("下載失敗，檔案可能已過期，請重新轉換。");
            return;
          }
          if (!navigator.canShare || navigator.canShare({ files: [file] })) {
            try {
              await navigator.share({ files: [file] });
              if (labelSpan) labelSpan.textContent = baseLabel;
              return;
            } catch (err) {
              if (err && err.name === "AbortError") {
                if (labelSpan) labelSpan.textContent = baseLabel;
                return;
              }
              if (err && err.name === "NotAllowedError") {
                // Download took longer than iOS gesture window; file is now cached for instant next tap
                if (labelSpan) labelSpan.textContent = "已準備好！再點按一下儲存";
                showToast("檔案已載入完成，請再點按一下儲存！");
                return;
              }
            }
          }
          if (labelSpan) labelSpan.textContent = baseLabel;
          triggerSafeDownload(art);
        })
        .catch(() => {
          btn.disabled = false;
          if (labelSpan) labelSpan.textContent = baseLabel;
          showToast("載入檔案失敗，請重試。");
        });
      return;
    }

    triggerSafeDownload(art);
  }

  function buildArtifactControl(art, isPrimary, useShareSheet) {
    if (useShareSheet) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = isPrimary ? "action-link action-wa" : "action-link action-secondary";
      btn.dataset.baseLabel = art.label;
      btn.innerHTML = `
        <span class="action-label">${escapeHtml(art.label)}</span>
        <span class="action-meta">${formatSize(art.size_bytes)}</span>
      `;
      btn.addEventListener("click", () => handleArtifactShare(art, btn));
      return btn;
    }
    const link = document.createElement("a");
    link.className = isPrimary ? "action-link action-wa" : "action-link action-secondary";
    link.href = art.download_url;
    link.download = art.filename;
    link.innerHTML = `
      <span class="action-label">${escapeHtml(art.label)}</span>
      <span class="action-meta">${formatSize(art.size_bytes)}</span>
    `;
    return link;
  }

  function startBackgroundPreload(art, btn) {
    const metaSpan = btn.querySelector(".action-meta");
    if (metaSpan) metaSpan.textContent = `準備中 · ${formatSize(art.size_bytes)}`;
    prefetchArtifactFile(art).then((file) => {
      if (!metaSpan) return;
      metaSpan.textContent = file
        ? `已就緒 · ${formatSize(art.size_bytes)}`
        : formatSize(art.size_bytes);
    });
  }

  function renderResults(results) {
    el.jobResults.innerHTML = "";
    state.cachedFiles.clear();
    state.prefetchPromises.clear();
    const res = results.whatsapp;
    if (!res) return;

    const isBatch = Boolean(res.stats && res.stats.batch);
    const card = document.createElement("div");
    card.className = "result-card";
    const statsText = res.success && res.stats
      ? isBatch
        ? `${res.stats.pack_count} 套 · 共 ${res.sticker_count} 張`
        : `${res.sticker_count} 張 · 最大 ${res.stats.max_kb} KB`
      : "失敗";

    let html = `
      <div class="result-top">
        <div class="result-title">
          <span class="platform-dot dot-wa">WA</span>
          <span>${isBatch ? "批量 WhatsApp 貼圖包" : "WhatsApp 貼圖包"}</span>
        </div>
        <span class="result-stats">${statsText}</span>
      </div>
    `;

    if (!res.success) {
      html += `<div class="alert-error">${escapeHtml(res.error || "轉換失敗")}</div>`;
      card.innerHTML = html;
      el.jobResults.appendChild(card);
      el.jobResults.classList.remove("hidden");
      return;
    }

    card.innerHTML = html;
    const actionsWrap = document.createElement("div");
    actionsWrap.className = "result-actions";

    const supportsFileShare = typeof navigator.share === "function" && typeof File !== "undefined";
    const useShareSheet = isIOS && isStandalone && supportsFileShare;
    const artifacts = res.artifacts || [];

    if (isBatch) {
      const batchZip = artifacts.find((a) => a.kind === "batch_zip");
      const individualPacks = artifacts.filter((a) => a.kind !== "batch_zip");

      if (batchZip) {
        const primaryCtrl = buildArtifactControl(batchZip, true, useShareSheet);
        actionsWrap.appendChild(primaryCtrl);
        if (useShareSheet && batchZip.size_bytes <= 80 * 1024 * 1024) {
          startBackgroundPreload(batchZip, primaryCtrl);
        }
      }
      card.appendChild(actionsWrap);

      if (individualPacks.length) {
        const details = document.createElement("details");
        details.className = "batch-details";
        const summary = document.createElement("summary");
        summary.textContent = `單獨下載各套 (.wastickers) · 共 ${individualPacks.length} 個檔案`;
        details.appendChild(summary);

        const list = document.createElement("div");
        list.className = "batch-details-list";
        individualPacks.forEach((art) => {
          list.appendChild(buildArtifactControl(art, false, useShareSheet));
        });
        details.appendChild(list);
        card.appendChild(details);
      }
    } else {
      artifacts.forEach((art) => {
        const isPrimaryWastickers = art.kind === "wastickers";
        const ctrl = buildArtifactControl(art, isPrimaryWastickers, useShareSheet);
        actionsWrap.appendChild(ctrl);
        if (useShareSheet && isPrimaryWastickers) {
          startBackgroundPreload(art, ctrl);
        }
      });
      card.appendChild(actionsWrap);
    }

    const tip = document.createElement("p");
    tip.className = "result-tip";
    if (isBatch) {
      tip.textContent = useShareSheet
        ? "點按下載 ZIP 後揀「儲存至檔案」，喺檔案 App 點一下解壓，入面每一套 .wastickers 都可以直接用「Sticker Maker」開啟。"
        : "下載 ZIP 解壓後，入面每一套 .wastickers 都可以用「Sticker Maker」（Viko & Co）開啟加入 WhatsApp。";
    } else {
      tip.textContent = useShareSheet
        ? "點按下載後揀「儲存至檔案」，再喺檔案 App 點按即可用「Sticker Maker」開啟。"
        : "下載 .wastickers 檔案後，用「Sticker Maker」（Viko & Co）開啟即可加入 WhatsApp。";
    }
    card.appendChild(tip);

    if (res.warnings && res.warnings.length) {
      const warn = document.createElement("div");
      warn.className = "result-warnings";
      warn.innerHTML = res.warnings.map(escapeHtml).join("<br/>");
      card.appendChild(warn);
    }

    el.jobResults.appendChild(card);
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

  // Boot: check server health, auth state & silent update check
  el.headerVer.textContent = `v${CLIENT_VERSION}`;
  el.footerVersion.textContent = `Sticker Bridge v${CLIENT_VERSION}`;

  fetch("/api/health", { cache: "no-store" })
    .then((r) => r.json())
    .then((data) => {
      state.authRequired = Boolean(data.auth_required);
      state.authenticated = Boolean(data.authenticated);
      if (data.build_sha) {
        state.buildSha = data.build_sha;
        el.footerVersion.textContent = `Sticker Bridge v${CLIENT_VERSION} · ${data.build_sha}`;
      }
      applyAuthView();
      checkForUpdate(false);
    })
    .catch(() => applyAuthView());

  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
  }
})();
