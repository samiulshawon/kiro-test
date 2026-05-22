/* Turbo Video Downloader — frontend */
(() => {
  const $ = (id) => document.getElementById(id);
  const urlInput = $("url");
  const analyzeBtn = $("analyze");
  const connectionsRange = $("connections");
  const connectionsOut = $("connectionsOut");
  const statusEl = $("status");
  const metaEl = $("meta");
  const thumbEl = $("thumb");
  const metaTitle = $("metaTitle");
  const metaSub = $("metaSub");
  const formatsEl = $("formats");
  const formatSel = $("format");
  const downloadBtn = $("download");
  const directRow = $("directRow");
  const downloadDirectBtn = $("downloadDirect");
  const progressWrap = $("progressWrap");
  const progressBar = $("progressBar");
  const pctEl = $("pct");
  const speedEl = $("speed");
  const downloadedEl = $("downloaded");
  const etaEl = $("eta");
  const cancelBtn = $("cancel");

  let currentInfo = null;
  let activeController = null;

  // ----- helpers -----
  const fmtBytes = (n) => {
    if (n == null || isNaN(n)) return "—";
    const u = ["B", "KB", "MB", "GB", "TB"];
    let i = 0, v = n;
    while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; }
    return `${v.toFixed(v < 10 ? 2 : 1)} ${u[i]}`;
  };
  const fmtTime = (s) => {
    if (!isFinite(s) || s < 0) return "--:--";
    s = Math.round(s);
    const m = Math.floor(s / 60), ss = s % 60;
    if (m >= 60) {
      const h = Math.floor(m / 60), mm = m % 60;
      return `${h}:${String(mm).padStart(2, "0")}:${String(ss).padStart(2, "0")}`;
    }
    return `${m}:${String(ss).padStart(2, "0")}`;
  };
  const showStatus = (msg, kind = "info") => {
    statusEl.classList.remove("hidden", "error", "warn", "info");
    statusEl.classList.add(kind);
    statusEl.textContent = msg;
  };
  const hideStatus = () => statusEl.classList.add("hidden");

  // ----- UI wiring -----
  connectionsRange.addEventListener("input", () => {
    connectionsOut.textContent = connectionsRange.value;
  });

  analyzeBtn.addEventListener("click", () => analyze());
  urlInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter") analyze();
  });
  downloadBtn.addEventListener("click", () => startDownload());
  downloadDirectBtn.addEventListener("click", () => startDownload());
  cancelBtn.addEventListener("click", () => {
    if (activeController) activeController.abort();
  });

  // ----- analyze -----
  async function analyze() {
    const url = urlInput.value.trim();
    if (!url) return showStatus("Paste a video URL first.", "warn");

    resetUi();
    analyzeBtn.disabled = true;
    showStatus("Analyzing…");

    try {
      const r = await fetch("/api/extract", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url }),
      });
      const data = await r.json();
      if (!r.ok) throw new Error(data.detail || `HTTP ${r.status}`);

      currentInfo = data;
      renderMeta(data);

      if (data.kind === "direct") {
        directRow.classList.remove("hidden");
        hideStatus();
      } else {
        renderFormats(data.formats || []);
        formatsEl.classList.remove("hidden");
        hideStatus();
      }
    } catch (e) {
      showStatus(e.message || String(e), "error");
    } finally {
      analyzeBtn.disabled = false;
    }
  }

  function renderMeta(info) {
    if (info.thumbnail) {
      thumbEl.src = info.thumbnail;
      thumbEl.style.display = "";
    } else {
      thumbEl.removeAttribute("src");
      thumbEl.style.display = "none";
    }
    metaTitle.textContent = info.title || "Untitled";
    const bits = [];
    if (info.uploader) bits.push(info.uploader);
    if (info.duration) bits.push(fmtTime(info.duration));
    if (info.kind === "direct") bits.push("direct media");
    metaSub.textContent = bits.join(" · ");
    metaEl.classList.remove("hidden");
  }

  function renderFormats(formats) {
    formatSel.innerHTML = "";
    if (!formats.length) {
      formatSel.innerHTML = '<option>No formats available</option>';
      formatSel.disabled = true;
      downloadBtn.disabled = true;
      return;
    }
    formatSel.disabled = false;
    downloadBtn.disabled = false;
    for (const f of formats) {
      const size = f.filesize ? ` · ${fmtBytes(f.filesize)}` : "";
      const note = f.is_manifest ? " · HLS/DASH (slower)" : "";
      const opt = document.createElement("option");
      opt.value = f.format_id || "";
      opt.textContent = `${f.label} · ${f.ext}${size}${note}`;
      opt.dataset.isManifest = f.is_manifest ? "1" : "0";
      formatSel.appendChild(opt);
    }
  }

  function resetUi() {
    metaEl.classList.add("hidden");
    formatsEl.classList.add("hidden");
    directRow.classList.add("hidden");
    progressWrap.classList.add("hidden");
    hideStatus();
    currentInfo = null;
  }

  // ----- download with live speed -----
  async function startDownload() {
    if (!currentInfo) return;
    const url = currentInfo.webpage_url || urlInput.value.trim();

    let formatId = "";
    let filename = currentInfo.filename_base || "video";
    let ext = currentInfo.ext;

    if (currentInfo.kind === "extracted") {
      const opt = formatSel.options[formatSel.selectedIndex];
      formatId = opt?.value || "";
      if (opt?.dataset.isManifest === "1") {
        return showStatus(
          "That format is an HLS/DASH stream. Pick a progressive (MP4) quality if available.",
          "warn"
        );
      }
      const fmt = (currentInfo.formats || []).find(
        (f) => String(f.format_id) === String(formatId)
      );
      ext = fmt?.ext || ext;
    }

    const finalName = `${sanitize(filename)}.${ext || "mp4"}`;
    const params = new URLSearchParams({
      url,
      filename: filename || "video",
      connections: connectionsRange.value,
    });
    if (formatId) params.set("format_id", formatId);

    progressWrap.classList.remove("hidden");
    setProgress(0, 0, null, 0);
    downloadBtn.disabled = true;
    downloadDirectBtn.disabled = true;
    analyzeBtn.disabled = true;
    hideStatus();

    activeController = new AbortController();
    const t0 = performance.now();
    let received = 0;
    let lastTick = t0;
    let lastBytes = 0;
    let smoothedBps = 0;

    try {
      const resp = await fetch(`/api/download?${params.toString()}`, {
        signal: activeController.signal,
      });
      if (!resp.ok) {
        let msg = `HTTP ${resp.status}`;
        try {
          const j = await resp.json();
          if (j?.detail) msg = j.detail;
        } catch (_) {}
        throw new Error(msg);
      }

      const total = Number(resp.headers.get("Content-Length")) || 0;
      const reader = resp.body.getReader();
      const chunks = [];

      // eslint-disable-next-line no-constant-condition
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        chunks.push(value);
        received += value.byteLength;

        const now = performance.now();
        const dt = (now - lastTick) / 1000;
        if (dt >= 0.25) {
          const instBps = (received - lastBytes) / dt;
          // EMA smoothing
          smoothedBps = smoothedBps === 0 ? instBps : smoothedBps * 0.7 + instBps * 0.3;
          lastTick = now;
          lastBytes = received;
          const eta = total > 0 && smoothedBps > 0
            ? (total - received) / smoothedBps
            : NaN;
          setProgress(
            total > 0 ? received / total : 0,
            received,
            total || null,
            smoothedBps,
            eta
          );
        }
      }

      // Final stats.
      const totalSec = (performance.now() - t0) / 1000;
      const avgBps = totalSec > 0 ? received / totalSec : 0;
      setProgress(1, received, total || received, avgBps, 0);

      // Save the file.
      const blob = new Blob(chunks);
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = finalName;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(a.href), 60_000);

      showStatus(
        `Done — ${fmtBytes(received)} in ${fmtTime(totalSec)} (avg ${fmtBytes(avgBps)}/s).`,
        "info"
      );
    } catch (e) {
      if (e.name === "AbortError") {
        showStatus("Download canceled.", "warn");
      } else {
        showStatus(e.message || String(e), "error");
      }
    } finally {
      activeController = null;
      downloadBtn.disabled = false;
      downloadDirectBtn.disabled = false;
      analyzeBtn.disabled = false;
    }
  }

  function setProgress(frac, received, total, bps, eta) {
    const pct = Math.max(0, Math.min(1, frac || 0));
    progressBar.style.width = `${(pct * 100).toFixed(1)}%`;
    pctEl.textContent = total ? `${(pct * 100).toFixed(1)}%` : "streaming…";
    speedEl.textContent = `${fmtBytes(bps)}/s`;
    downloadedEl.textContent = total
      ? `${fmtBytes(received)} / ${fmtBytes(total)}`
      : fmtBytes(received);
    etaEl.textContent = total && eta != null ? fmtTime(eta) : "--:--";
  }

  function sanitize(name) {
    return (name || "video").replace(/[\\/*?:"<>|\r\n\t]+/g, "_").trim() || "video";
  }
})();
