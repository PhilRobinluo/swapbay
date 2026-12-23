(() => {
  "use strict";

  const appState = {
    view: "switchboard",
    xrayMode: false,
    demo: false,
    port: 4375,
    lanes: null,
    scheduler: null,
    connectors: null,
    scan: null,
    doctor: null,
    weights: null,
    toastTimer: null,
    sse: null,
  };

  function t(k) {
    return window.swapbayI18n.t(k);
  }

  function esc(val) {
    return String(val ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function toast(text, kind = "") {
    const el = document.getElementById("toast-banner");
    if (!el) return;
    el.textContent = text;
    el.className = `toast-banner ${kind}`.trim();
    if (appState.toastTimer) clearTimeout(appState.toastTimer);
    appState.toastTimer = setTimeout(() => {
      el.classList.add("hidden");
    }, 4000);
  }

  function showXray(text) {
    const bar = document.getElementById("xray-bar");
    const txt = document.getElementById("xray-bar-text");
    if (!bar || !txt) return;
    txt.textContent = text || t("xray_active");
    bar.classList.remove("hidden");
  }

  function setXrayMode(on) {
    appState.xrayMode = Boolean(on);
    document.body.classList.toggle("xray-mode", appState.xrayMode);
    const btn = document.getElementById("btn-xray-toggle");
    if (btn) {
      btn.classList.toggle("active", appState.xrayMode);
      btn.setAttribute("aria-pressed", String(appState.xrayMode));
    }
    const bar = document.getElementById("xray-bar");
    if (appState.xrayMode) {
      showXray(t("xray_active"));
    } else if (bar) {
      bar.classList.add("hidden");
    }
  }

  function applyStaticI18n() {
    document.querySelectorAll("[data-i18n]").forEach((el) => {
      el.textContent = t(el.getAttribute("data-i18n"));
    });
    const lang = window.swapbayI18n.getLang();
    document.querySelectorAll(".lang-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.lang === lang);
    });
    updateBannerText();
  }

  function updateBannerText() {
    const el = document.getElementById("scan-banner-text");
    if (!el || !appState.scan) return;
    const hw = appState.scan.hardware || {};
    const ws = appState.scan.weights_summary || {};
    const engs = (appState.scan.engines || []).filter((e) => e.installed).length;
    const lang = window.swapbayI18n.getLang();
    el.textContent =
      lang === "zh"
        ? `已识别 ${hw.chip || "Apple Silicon"} · ${hw.total_memory_gb || 0} GB 统一内存 · ${engs} 个引擎 · ${ws.count || 0} 个本地权重（只读扫描）`
        : `Detected ${hw.chip || "Apple Silicon"} · ${hw.total_memory_gb || 0} GB unified memory · ${engs} engines · ${ws.count || 0} local weights (read-only)`;
  }

  function updateChrome() {
    const lanes = appState.lanes || {};
    const demo = Boolean(lanes.demo || appState.demo);
    appState.demo = demo;

    const dot = document.getElementById("sidebar-live-dot");
    const statusChip = document.getElementById("topbar-status");
    const st = lanes.status || "idle";
    if (dot) {
      dot.className = `live-dot ${st === "ready" ? "" : st === "error" ? "warn" : "busy"}`.trim();
    }
    if (statusChip) {
      statusChip.textContent = `${t(`status_${st}`) || st}${lanes.active_label ? ` · ${lanes.active_label}` : ""}`;
      statusChip.className = `status-chip ${st === "ready" ? "" : st === "error" ? "err" : "busy"}`.trim();
    }

    const demoPill = document.getElementById("topbar-demo-pill");
    const sideBadge = document.getElementById("sidebar-demo-badge");
    const footMode = document.getElementById("foot-mode");
    if (demoPill) demoPill.classList.toggle("hidden", !demo);
    if (sideBadge) sideBadge.classList.toggle("hidden", !demo);
    if (footMode) footMode.textContent = demo ? t("mode_demo") : t("mode_live");

    const topUrl = document.getElementById("topbar-url");
    const footPort = document.getElementById("foot-port");
    const footProt = document.getElementById("foot-protected");
    if (topUrl) topUrl.textContent = `127.0.0.1:${appState.port}/v1`;
    if (footPort) footPort.textContent = `:${appState.port}`;
    if (footProt && Array.isArray(lanes.forbidden_stop_ports)) {
      const protOnly = lanes.forbidden_stop_ports.filter((p) => p !== appState.port);
      footProt.textContent = protOnly.map((p) => `:${p}`).join(", ") || "none";
    }

    const lamps = document.getElementById("sidebar-lamps");
    if (lamps) {
      const activeId = lanes.active_lane || "";
      const activeObj = (lanes.lanes || []).find((l) => l.id === activeId);
      const prot = lanes.protected_lanes || [];
      const rows = [];
      if (activeObj) {
        rows.push(`
          <button class="lamp-row" type="button" data-jump-node="${esc(activeObj.id)}">
            <span class="lamp-name"><span class="lamp-dot ${activeObj.mem_tight ? "tight" : "on"}"></span><span>${esc(activeObj.label)}</span></span>
            <span class="lamp-role mono">:${esc(activeObj.port)}</span>
          </button>`);
      }
      for (const p of prot) {
        rows.push(`
          <button class="lamp-row" type="button" data-jump-node="${esc(p.id)}">
            <span class="lamp-name"><span class="lamp-dot amber"></span><span>${esc(p.label)}</span></span>
            <span class="lamp-role mono">:${esc(p.port)}</span>
          </button>`);
      }
      lamps.innerHTML = rows.join("");
      lamps.querySelectorAll("[data-jump-node]").forEach((btn) => {
        btn.onclick = () => {
          switchView("switchboard");
          window.swapbaySwitchboard?.selectNode(btn.dataset.jumpNode);
        };
      });
    }
  }

  function renderQueueView() {
    const panel = document.getElementById("queue-panel");
    if (!panel || !appState.scheduler) return;
    const active = appState.scheduler.active_leases || [];
    const waiting = appState.scheduler.waiting_queue || [];
    const hist = appState.scheduler.history || [];

    const activeHtml = !active.length
      ? `<p class="empty-line">${esc(t("queue_empty_active"))}</p>`
      : `<table class="data-table"><thead><tr><th>Priority</th><th>Client</th><th>Model</th><th>Engine</th><th>Elapsed</th></tr></thead><tbody>${active
          .map(
            (r) =>
              `<tr><td><span class="mini-tag">${esc(r.priority_label)}</span></td><td class="mono">${esc(r.client)}</td><td class="mono">${esc(r.effective_model)}</td><td class="mono">${esc(r.backend_name)}</td><td class="mono">${esc(r.running_s)}s</td></tr>`
          )
          .join("")}</tbody></table>`;

    const waitHtml = !waiting.length
      ? `<p class="empty-line">${esc(t("queue_empty_waiting"))}</p>`
      : `<table class="data-table"><thead><tr><th>Pos</th><th>Priority</th><th>Client</th><th>Model</th><th>Wait</th><th></th></tr></thead><tbody>${waiting
          .map(
            (r) =>
              `<tr><td class="mono">#${esc(r.queue_position)}</td><td><span class="mini-tag">${esc(r.priority_label)}</span></td><td class="mono">${esc(r.client)}</td><td class="mono">${esc(r.requested_model)}</td><td class="mono">${esc(r.queue_wait_s)}s</td><td><button class="btn btn-sm" type="button" data-cancel-id="${esc(r.request_id)}">${esc(t("queue_cancel"))}</button></td></tr>`
          )
          .join("")}</tbody></table>`;

    const histHtml = `<table class="data-table"><thead><tr><th>Priority</th><th>Client</th><th>Model</th><th>Backend</th><th>TTFT</th><th>TPS</th><th>State</th></tr></thead><tbody>${hist
      .slice(0, 15)
      .map(
        (r) =>
          `<tr><td><span class="mini-tag ${r.rerouted_reason ? "warn" : ""}">${esc(r.priority_label)}</span></td><td class="mono">${esc(r.client)}</td><td class="mono">${esc(r.effective_model)}</td><td class="mono">${esc(r.backend_name)}</td><td class="mono">${r.ttft_s ?? "--"}s</td><td class="mono">${r.tps ?? "--"}</td><td><span class="mini-tag ${r.state === "done" ? "ok" : "warn"}">${esc(r.state)}</span></td></tr>`
      )
      .join("")}</tbody></table>`;

    panel.innerHTML = `
      <div class="panel-section"><h2>${esc(t("queue_active_title"))}</h2>${activeHtml}</div>
      <div class="panel-section"><h2>${esc(t("queue_waiting_title"))}</h2>${waitHtml}</div>
      <div class="panel-section"><h2>${esc(t("queue_history_title"))}</h2>${histHtml}</div>
    `;
    panel.querySelectorAll("[data-cancel-id]").forEach((b) => {
      b.onclick = async () => {
        await fetch("/api/scheduler/cancel", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ request_id: b.dataset.cancelId }),
        });
        await refreshScheduler();
      };
    });
  }

  function renderScanView() {
    const panel = document.getElementById("scan-panel");
    if (!panel || !appState.scan) return;
    const s = appState.scan;
    const engines = s.engines || [];
    const weights = s.weights || [];
    const harnesses = s.harnesses || [];

    panel.innerHTML = `
      <div class="panel-section">
        <h2>${esc(t("scan_engines_title"))}</h2>
        <table class="data-table"><thead><tr><th>Engine</th><th>Port</th><th>Status</th><th>Binary</th></tr></thead><tbody>
          ${engines
            .map(
              (e) =>
                `<tr><td><strong>${esc(e.label)}</strong></td><td class="mono">:${esc(e.default_port)}</td><td><span class="mini-tag ${e.running ? "ok" : e.installed ? "" : "warn"}">${esc(e.running ? "running" : e.installed ? "installed" : "missing")}</span></td><td class="mono">${esc(e.binary_path || e.app_path || "--")}</td></tr>`
            )
            .join("")}
        </tbody></table>
      </div>
      <div class="panel-section">
        <h2>${esc(t("scan_weights_title"))} (${weights.length})</h2>
        <table class="data-table"><thead><tr><th>Model</th><th>Format</th><th>Size</th><th>Path</th></tr></thead><tbody>
          ${weights
            .slice(0, 20)
            .map(
              (w) =>
                `<tr><td><strong>${esc(w.display_name)}</strong>${w.protected ? ` <span class="mini-tag lock">${esc(t("weight_protected_tag"))}</span>` : ""}</td><td class="mono">${esc(w.format.toUpperCase())}</td><td class="mono">${esc(w.size_gb)} GB</td><td class="mono">${esc(w.path)}</td></tr>`
            )
            .join("")}
        </tbody></table>
      </div>
      <div class="panel-section">
        <h2>${esc(t("scan_harnesses_title"))}</h2>
        <table class="data-table"><thead><tr><th>Harness</th><th>Status</th><th>Config</th></tr></thead><tbody>
          ${harnesses
            .map(
              (h) =>
                `<tr><td><strong>${esc(h.label)}</strong></td><td><span class="mini-tag ${h.points_to_swapbay ? "ok" : ""}">${esc(h.points_to_swapbay ? "-> swapbay" : h.installed ? "installed" : "missing")}</span></td><td class="mono">${esc(h.config_path)}</td></tr>`
            )
            .join("")}
        </tbody></table>
      </div>
      <div class="panel-section">
        <h2>${esc(t("scan_config_title"))}</h2>
        <pre class="sw-insp-code mono">${esc(JSON.stringify(s.recommended_config || {}, null, 2))}</pre>
      </div>
    `;
  }

  function renderDoctorView() {
    const panel = document.getElementById("doctor-panel");
    if (!panel || !appState.doctor) return;
    const checks = appState.doctor.checks || [];
    panel.innerHTML = `
      <div class="panel-section">
        <table class="data-table"><thead><tr><th>Check</th><th>Status</th><th>Detail</th></tr></thead><tbody>
          ${checks
            .map(
              (c) =>
                `<tr><td><strong>${esc(c.label)}</strong></td><td><span class="mini-tag ${c.ok ? "ok" : "warn"}">${c.ok ? "OK" : "WARN"}</span></td><td class="mono">${esc(c.detail)}</td></tr>`
            )
            .join("")}
        </tbody></table>
      </div>
    `;
  }

  function switchView(view) {
    appState.view = view;
    document.querySelectorAll(".view-panel").forEach((sec) => {
      sec.classList.toggle("hidden", sec.id !== `view-${view}`);
    });
    document.querySelectorAll(".nav-item").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.view === view);
    });
    if (view !== "switchboard") {
      const adv = document.getElementById("nav-advanced");
      if (adv) adv.open = true;
    }
    if (view === "switchboard") window.swapbaySwitchboard?.redraw();
    if (view === "queue") refreshScheduler();
    if (view === "scan") refreshScan(false);
    if (view === "doctor") refreshDoctor();
  }

  async function refreshLanes() {
    const r = await fetch("/api/lanes", { cache: "no-store" });
    if (r.ok) {
      appState.lanes = await r.json();
      updateChrome();
      window.swapbaySwitchboard?.update({ lanes: appState.lanes });
    }
  }

  async function refreshScheduler() {
    const r = await fetch("/api/scheduler", { cache: "no-store" });
    if (r.ok) {
      appState.scheduler = await r.json();
      window.swapbaySwitchboard?.update({ scheduler: appState.scheduler });
      if (appState.view === "queue") renderQueueView();
    }
  }

  async function refreshConnectors() {
    const r = await fetch("/api/connectors", { cache: "no-store" });
    if (r.ok) {
      appState.connectors = await r.json();
      window.swapbaySwitchboard?.update({ connectors: appState.connectors });
    }
  }

  async function refreshWeights(force = false) {
    const r = await fetch(`/api/lanes/local-weights${force ? "?refresh=1" : ""}`, { cache: "no-store" });
    if (r.ok) {
      appState.weights = await r.json();
      window.swapbaySwitchboard?.update({ weights: appState.weights });
    }
  }

  async function refreshScan(force = false) {
    const r = await fetch(`/api/scan${force ? "?refresh=1" : ""}`, { cache: "no-store" });
    if (r.ok) {
      appState.scan = await r.json();
      updateBannerText();
      if (appState.view === "scan") renderScanView();
    }
  }

  async function refreshDoctor() {
    const r = await fetch("/api/doctor", { cache: "no-store" });
    if (r.ok) {
      appState.doctor = await r.json();
      if (appState.view === "doctor") renderDoctorView();
    }
  }

  async function requestSwitch(laneId, force = false) {
    const r = await fetch("/api/lanes/switch", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ lane: laneId, force: Boolean(force) }),
    });
    const data = await r.json().catch(() => ({}));
    if (data.state) {
      appState.lanes = data.state;
      updateChrome();
      window.swapbaySwitchboard?.update({ lanes: appState.lanes });
    }
    toast(data.message || data.error || t("toast_switch_started"), r.ok ? "ok" : "warn");
  }

  function startSSE() {
    if (typeof EventSource !== "function") return;
    try {
      const es = new EventSource("/api/lanes/events");
      es.addEventListener("lanes", (ev) => {
        try {
          appState.lanes = JSON.parse(ev.data);
          updateChrome();
          window.swapbaySwitchboard?.update({ lanes: appState.lanes });
        } catch (_) {}
      });
      appState.sse = es;
    } catch (_) {}
  }

  function bindGlobalEvents() {
    document.querySelectorAll(".nav-item").forEach((btn) => {
      btn.addEventListener("click", (ev) => {
        if (appState.xrayMode) {
          ev.preventDefault();
          ev.stopPropagation();
          showXray(btn.getAttribute("data-xray") || "");
          return;
        }
        switchView(btn.dataset.view || "switchboard");
      });
    });

    document.querySelectorAll(".lang-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        window.swapbayI18n.setLang(btn.dataset.lang);
        applyStaticI18n();
        updateChrome();
        if (appState.view === "queue") renderQueueView();
        if (appState.view === "scan") renderScanView();
        if (appState.view === "doctor") renderDoctorView();
      });
    });

    const xrayBtn = document.getElementById("btn-xray-toggle");
    if (xrayBtn) xrayBtn.addEventListener("click", () => setXrayMode(!appState.xrayMode));
    const xrayExit = document.getElementById("btn-xray-exit");
    if (xrayExit) xrayExit.addEventListener("click", () => setXrayMode(false));

    document.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape" && appState.xrayMode) setXrayMode(false);
      if (ev.key === "?" && !["INPUT", "TEXTAREA"].includes((ev.target?.tagName || "").toUpperCase())) {
        setXrayMode(!appState.xrayMode);
      }
    });

    const banScan = document.getElementById("btn-banner-scan");
    if (banScan) {
      banScan.addEventListener("click", async () => {
        await refreshScan(true);
        switchView("scan");
      });
    }
    const banDismiss = document.getElementById("btn-banner-dismiss");
    if (banDismiss) {
      banDismiss.addEventListener("click", () => {
        document.getElementById("scan-banner")?.classList.add("hidden");
      });
    }

    const scanRefresh = document.getElementById("btn-scan-refresh");
    if (scanRefresh) scanRefresh.addEventListener("click", () => refreshScan(true));
    const scanWrite = document.getElementById("btn-scan-write");
    if (scanWrite) {
      scanWrite.addEventListener("click", async () => {
        const r = await fetch("/api/scan/write", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
        const d = await r.json().catch(() => ({}));
        toast(d.message || d.error || "Saved", r.ok ? "ok" : "warn");
      });
    }
    const docRefresh = document.getElementById("btn-doctor-refresh");
    if (docRefresh) docRefresh.addEventListener("click", refreshDoctor);
  }

  async function bootstrap() {
    applyStaticI18n();
    bindGlobalEvents();
    window.swapbaySwitchboard?.init();

    const hr = await fetch("/api/health", { cache: "no-store" }).catch(() => null);
    if (hr && hr.ok) {
      const hd = await hr.json();
      appState.demo = Boolean(hd.demo);
      appState.port = Number(hd.port || 4375);
    }

    await Promise.all([refreshLanes(), refreshScheduler(), refreshConnectors(), refreshWeights(false), refreshScan(false)]);
    startSSE();
    setInterval(() => {
      refreshLanes();
      refreshScheduler();
    }, 3000);
  }

  window.swapbayApp = {
    get port() {
      return appState.port;
    },
    toast,
    showXray,
    isXrayMode: () => appState.xrayMode,
    requestSwitch,
    refreshConnectors,
    refreshWeights,
    refreshLanes,
    switchView,
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bootstrap);
  } else {
    bootstrap();
  }
})();
