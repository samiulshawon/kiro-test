/* Turbo Video Downloader — frontend */
(() => {
  const $ = (id) => document.getElementById(id);

  // ---- DOM refs ----
  const urlInput = $("url");
  const analyzeBtn = $("analyze");
  const hostBadge = $("hostBadge");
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
  const directNote = $("directNote");
  const downloadDirectBtn = $("downloadDirect");
  const progressWrap = $("progressWrap");
  const progressBar = $("progressBar");
  const pctEl = $("pct");
  const speedEl = $("speed");
  const downloadedEl = $("downloaded");
  const etaEl = $("eta");
  const cancelBtn = $("cancel");
  const credsForm = $("credsForm");
  const credsTitle = $("credsTitle");
  const credsHint = $("credsHint");
  const credsFields = $("credsFields");
  const credsSubmit = $("credsSubmit");
  const credsSave = $("credsSave");
  const credsForget = $("credsForget");

  // ---- State ----
  let HOSTS = []; // [{name, domains, fields, hint}]
  let currentInfo = null;
  let activeController = null;
  let pendingHostName = null; // host name awaiting credentials

  // ---- helpers ----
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
  const sanitize = (n) =>
    (n || "video").replace(/[\\/*?:"<>|\r\n\t]+/g, "_").trim() || "video";

  // ---- Credential storage (localStorage, per host) ----
  const credsKey = (host) => `tvd:creds:${host.toLowerCase()}`;
  const loadCreds = (host) => {
    try {
      const raw = localStorage.getItem(credsKey(host));
      return raw ? JSON.parse(raw) : null;
    } catch (_) {
      return null;
    }
  };
  const saveCreds = (host, values) => {
    try {
      localStorage.setItem(credsKey(host), JSON.stringify(values));
    } catch (_) {}
  };
  const forgetCreds = (host) => {
    try {
      localStorage.removeItem(credsKey(host));
    } catch (_) {}
  };
  const allStoredCredentials = () => {
    const out = {};
    for (const h of HOSTS) {
      const v = loadCreds(h.name);
      if (v) out[h.name] = v;
    }
    return out;
  };

  // ---- Host detection from URL ----
  const detectHost = (url) => {
    try {
      const u = new URL(url);
      const host = u.hostname.toLowerCase();
      for (const h of HOSTS) {
        if (h.domains.some((d) => host.includes(d))) return h;
      }
    } catch (_) {}
    return null;
  };

  // ---- UI wiring ----
  connectionsRange.addEventListener("input", () => {
    connectionsOut.textContent = connectionsRange.value;
  });
  analyzeBtn.addEventListener("click", () => analyze());
  urlInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter") analyze();
  });
  urlInput.addEventListener("input", () => updateHostBadge());
  downloadBtn.addEventListener("click", () => startDownload());
  downloadDirectBtn.addEventListener("click", () => startDownload());
  cancelBtn.addEventListener("click", () => {
    if (activeController) activeController.abort();
  });
  credsSubmit.addEventListener("click", () => submitCreds());
  credsForget.addEventListener("click", () => {
    if (pendingHostName) {
      forgetCreds(pendingHostName);
      showStatus(`Cleared saved credentials for ${pendingHostName}.`, "warn");
    }
  });

  // ---- Init: pull host list ----
  fetch("/api/hosts")
    .then((r) => r.json())
    .then((list) => {
      HOSTS = list;
      updateHostBadge();
    })
    .catch(() => {});

  function updateHostBadge() {
    const h = detectHost(urlInput.value.trim());
    if (h) {
      hostBadge.textContent = `${h.name} link detected`;
      hostBadge.classList.remove("hidden");
    } else {
      hostBadge.classList.add("hidden");
    }
  }

  // ---- analyze ----
  async function analyze() {
    const url = urlInput.value.trim();
    if (!url) return showStatus("Paste a URL first.", "warn");

    resetUi();
    analyzeBtn.disabled = true;
    showStatus("Analyzing…");

    try {
      const r = await fetch("/api/extract", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url, credentials: allStoredCredentials() }),
      });
      const data = await r.json();
      if (!r.ok) throw new Error(data.detail || `HTTP ${r.status}`);

      if (data.kind === "credentials_required") {
        renderCredsForm(data);
        return; // wait for user
      }

      currentInfo = data;
      renderMeta(data);

      if (data.kind === "direct" || data.kind === "hosted") {
        directNote.textContent =
          data.kind === "hosted"
            ? `Resolved via ${data.host} premium API — ready to download at full speed.`
            : "Direct media link detected — ready to download.";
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

  // ---- Credentials form ----
  function renderCredsForm(data) {
    pendingHostName = data.host;
    credsTitle.textContent = `${data.host} credentials required`;
    credsHint.textContent = data.hint || "";
    credsFields.innerHTML = "";

    const saved = loadCreds(data.host) || {};
    for (const f of data.fields || []) {
      const wrap = document.createElement("label");
      wrap.className = "creds-field";

      const lbl = document.createElement("span");
      lbl.textContent = f.label;

      const inp = document.createElement("input");
      inp.type = f.type === "password" ? "password" : "text";
      inp.placeholder = f.placeholder || "";
      inp.dataset.key = f.key;
      inp.value = saved[f.key] || "";
      inp.autocomplete = "off";
      inp.spellcheck = false;

      wrap.appendChild(lbl);
      wrap.appendChild(inp);
      if (f.help) {
        const help = document.createElement("small");
        help.textContent = f.help;
        wrap.appendChild(help);
      }
      credsFields.appendChild(wrap);
    }
    credsForm.classList.remove("hidden");
    hideStatus();
    // Focus first empty field for fast entry.
    const first = credsFields.querySelector('input:not([value]):not([data-key="twofa"])') ||
                  credsFields.querySelector("input");
    if (first) first.focus();
  }

  async function submitCreds() {
    if (!pendingHostName) return;
    const inputs = credsFields.querySelectorAll("input[data-key]");
    const values = {};
    for (const i of inputs) {
      if (i.value) values[i.dataset.key] = i.value;
    }
    if (credsSave.checked) saveCreds(pendingHostName, values);
    credsForm.classList.add("hidden");
    pendingHostName = null;
    await analyze();
  }

  // ---- meta + formats render ----
  function renderMeta(info) {
    if (info.thumbnail) {
      thumbEl.src = info.thumbnail;
      thumbEl.style.display = "";
    } else {
      thumbEl.removeAttribute("src");
      thumbEl.style.display = "none";
    }
    metaTitle.textContent = info.title || info.filename_base || "Untitled";
    const bits = [];
    if (info.host) bits.push(info.host);
    if (info.uploader) bits.push(info.uploader);
    if (info.duration) bits.push(fmtTime(info.duration));
    if (info.size) bits.push(fmtBytes(info.size));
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
      opt.value = f.ticket || "";
      opt.dataset.ext = f.ext || "mp4";
      opt.dataset.isManifest = f.is_manifest ? "1" : "0";
      opt.textContent = `${f.label} · ${f.ext}${size}${note}`;
      formatSel.appendChild(opt);
    }
  }

  function resetUi() {
    metaEl.classList.add("hidden");
    formatsEl.classList.add("hidden");
    directRow.classList.add("hidden");
    progressWrap.classList.add("hidden");
    credsForm.classList.add("hidden");
    pendingHostName = null;
    hideStatus();
    currentInfo = null;
  }

  // ---- download with live speed ----
  async function startDownload() {
    if (!currentInfo) return;

    let ticket = "";
    let ext = currentInfo.ext || "mp4";

    if (currentInfo.kind === "extracted") {
      const opt = formatSel.options[formatSel.selectedIndex];
      ticket = opt?.value || "";
      ext = opt?.dataset.ext || ext;
      if (opt?.dataset.isManifest === "1") {
        return showStatus(
          "That format is an HLS/DASH stream. Pick a progressive (MP4) quality if available.",
          "warn"
        );
      }
    } else {
      ticket = currentInfo.ticket || "";
    }
    if (!ticket) {
      return showStatus("No download ticket — please re-analyze.", "error");
    }

    const baseName = currentInfo.filename_base || "video";
    const finalName = `${sanitize(baseName)}.${ext}`;
    const params = new URLSearchParams({
      ticket,
      filename: baseName,
      ext,
      connections: connectionsRange.value,
    });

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
          smoothedBps =
            smoothedBps === 0 ? instBps : smoothedBps * 0.7 + instBps * 0.3;
          lastTick = now;
          lastBytes = received;
          const eta =
            total > 0 && smoothedBps > 0 ? (total - received) / smoothedBps : NaN;
          setProgress(
            total > 0 ? received / total : 0,
            received,
            total || null,
            smoothedBps,
            eta
          );
        }
      }

      const totalSec = (performance.now() - t0) / 1000;
      const avgBps = totalSec > 0 ? received / totalSec : 0;
      setProgress(1, received, total || received, avgBps, 0);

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
})();
