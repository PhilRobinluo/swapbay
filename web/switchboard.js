(() => {
  "use strict";

  const SW_NS = "http://www.w3.org/2000/svg";

  const SIM_NODES = {
    live: null,
    "sim-fast": new Set(["orca", "t3", "pi", "core", "fast-mlx"]),
    "sim-heavy": new Set(["orca", "pi", "core", "heavy-gguf"]),
    "sim-voice": new Set(["voice", "voice-fast"]),
  };

  const SIM_WIRES = {
    live: null,
    "sim-fast": new Set(["orca-pi", "t3-pi", "pi-core", "core-fast-mlx"]),
    "sim-heavy": new Set(["orca-pi", "pi-core", "core-heavy-gguf"]),
    "sim-voice": new Set(["voice-bypass"]),
  };

  const ICONS = {
    shell: `<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="14" rx="2"></rect><line x1="8" y1="21" x2="16" y2="21"></line><line x1="12" y1="18" x2="12" y2="21"></line></svg>`,
    plug: `<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M12 22v-5"></path><path d="M9 8V2"></path><path d="M15 8V2"></path><path d="M18 8v5a6 6 0 0 1-12 0V8z"></path></svg>`,
    dial: `<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"></circle><circle cx="12" cy="12" r="2.2"></circle><line x1="12" y1="12" x2="17" y2="7"></line></svg>`,
    cpu: `<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><rect x="4" y="4" width="16" height="16" rx="2"></rect><rect x="9" y="9" width="6" height="6"></rect><path d="M9 1v3M15 1v3M9 20v3M15 20v3M20 9h3M20 14h3M1 9h3M1 14h3"></path></svg>`,
    shield: `<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"></path></svg>`,
    mic: `<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M12 1a3 3 0 0 0-3 3v8a3 3 0 0 0 6 0V4a3 3 0 0 0-3-3z"></path><path d="M19 10v2a7 7 0 0 1-14 0v-2"></path><line x1="12" y1="19" x2="12" y2="23"></line></svg>`,
  };

  const state = {
    selectedNode: "",
    simMode: "live",
    pickerOpen: false,
    feedback: null,
    data: {
      lanes: null,
      scheduler: null,
      connectors: null,
      weights: null,
    },
    resizeObserver: null,
    initialized: false,
  };

  function t(key) {
    return window.swapbayI18n.t(key);
  }

  function esc(val) {
    return String(val ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function svgEl(tag, attrs = {}) {
    const el = document.createElementNS(SW_NS, tag);
    for (const [k, v] of Object.entries(attrs)) {
      el.setAttribute(k, String(v));
    }
    return el;
  }

  function getConnector(id) {
    return (state.data.connectors?.connectors || []).find((c) => c.id === id) || null;
  }

  function getMutexLanes() {
    return state.data.lanes?.lanes || [];
  }

  function getProtectedLanes() {
    return state.data.lanes?.protected_lanes || [];
  }

  function statusLabel(status) {
    const map = {
      ready: t("state_active"),
      idle: t("state_standby"),
      draining: t("state_draining"),
      stopping: t("state_stopping"),
      starting: t("state_starting"),
      error: t("state_error"),
    };
    return map[status] || status;
  }

  function renderEngineRows() {
    const mutexRow = document.getElementById("sw-mutex-row");
    const protRow = document.getElementById("sw-prot-row");
    if (!mutexRow || !protRow) return;

    const lanesSnap = state.data.lanes || {};
    const activeLane = lanesSnap.active_lane || "";
    const pendingLane = lanesSnap.pending_lane || "";
    const laneStatus = lanesSnap.status || "idle";
    const mutex = getMutexLanes();
    const prot = getProtectedLanes();

    mutexRow.style.gridTemplateColumns = `repeat(${Math.max(1, mutex.length)}, minmax(0, 1fr))`;
    protRow.style.gridTemplateColumns = `repeat(${Math.max(1, prot.length)}, minmax(0, 1fr))`;

    if (!mutex.length) {
      mutexRow.innerHTML = `<div class="sw-node-sub mono">No mutex bays configured — run swapbay scan --write</div>`;
    } else {
      mutexRow.innerHTML = mutex
        .map((l) => {
          const isAct = l.id === activeLane;
          const isPend = Boolean(pendingLane && l.id === pendingLane && !isAct);
          const dotCls = isAct
            ? laneStatus === "error"
              ? "err"
              : l.mem_tight
              ? "vermilion"
              : laneStatus === "ready"
              ? "emerald"
              : "amber"
            : isPend
            ? "amber"
            : "muted";
          const stTxt = isAct
            ? statusLabel(laneStatus)
            : isPend
            ? t("state_pending")
            : t("state_standby");
          const stCls = isAct ? (l.mem_tight ? "tight" : laneStatus === "ready" ? "ok" : "amber") : "";
          const cls = `sw-node ${isAct ? "is-active-lane" : ""} ${isPend ? "is-pending-lane" : ""} ${l.mem_tight ? "is-tight" : ""}`;
          return `
            <button class="${cls}" type="button" data-sw-node="${esc(l.id)}" data-xray="${esc(`${l.label} (${l.engine}, :${l.port}). ${l.bench_summary || ""}`)}">
              <div class="sw-node-top">
                <span class="sw-dot ${dotCls}"></span>
                <span class="sw-node-title">${esc(l.label)}</span>
                <span class="sw-node-state ${stCls}">${esc(stTxt)}</span>
              </div>
              <span class="sw-node-sub mono">${esc(l.context_label)} · :${esc(l.port)} · ${esc(Math.round(l.mem_estimate_gb || 0))}G</span>
            </button>`;
        })
        .join("");
    }

    if (!prot.length) {
      protRow.innerHTML = `<div class="sw-node-sub mono">None configured</div>`;
    } else {
      protRow.innerHTML = prot
        .map((p) => {
          return `
            <button class="sw-node is-protected" type="button" data-sw-node="${esc(p.id)}" data-xray="${esc(`${p.label} (:${p.port}). Always-on protected bay — hard-locked against stopping.`)}">
              <div class="sw-node-top">
                <span class="sw-dot amber"></span>
                <span class="sw-node-title">${esc(p.label)}</span>
                <span class="sw-node-state amber">${esc(t("state_locked"))}</span>
              </div>
              <span class="sw-node-sub mono">${esc(p.engine)} · :${esc(p.port)}</span>
            </button>`;
        })
        .join("");
    }

    bindNodeClicks();
  }

  function updateStaticLabels() {
    const lanesSnap = state.data.lanes || {};
    const mutex = getMutexLanes();
    const prot = getProtectedLanes();
    const memGb = Math.round(Number(lanesSnap.memory_gb || 0));
    const headMeta = document.getElementById("sw-head-meta");
    if (headMeta) {
      const memLabel = memGb > 0 ? `${memGb} GB · ` : "";
      headMeta.textContent = `${memLabel}${mutex.length} Mutex · ${prot.length} Protected`;
    }
    const portEl = document.getElementById("sw-core-port");
    if (portEl && window.swapbayApp?.port) {
      portEl.textContent = `:${window.swapbayApp.port}`;
    }
    const piSub = document.querySelector('[data-sw-node="pi"] .sw-node-sub');
    if (piSub && window.swapbayApp?.port) {
      piSub.textContent = `:${window.swapbayApp.port}/v1`;
    }

    // Update connector badges on Layer 2
    for (const cid of ["pi", "opencode", "magpie"]) {
      const btn = document.querySelector(`[data-sw-node="${cid}"]`);
      if (!btn) continue;
      const c = getConnector(cid);
      const connected = c?.status === "connected";
      const dot = btn.querySelector(".sw-dot");
      const st = btn.querySelector(".sw-node-state");
      if (dot) dot.className = `sw-dot ${connected ? "emerald" : "slate"}`;
      if (st) {
        st.textContent = connected ? t("state_connected") : t("state_available");
        st.className = `sw-node-state ${connected ? "ok" : ""}`;
      }
    }

    // Priority counts
    const sched = state.data.scheduler || {};
    const leases = sched.active_leases || [];
    const waiting = sched.waiting_queue || [];
    const stats = sched.stats || {};
    const countP = (prio) => ({
      a: leases.filter((x) => x.priority === prio).length,
      q: waiting.filter((x) => x.priority === prio).length,
    });
    const setTxt = (id, v) => {
      const el = document.getElementById(id);
      if (el) el.textContent = v;
    };
    const p0 = countP("realtime");
    const p1 = countP("interactive");
    const p2 = countP("hook");
    const p3 = countP("batch");
    setTxt("sw-p0-val", `${p0.a + p0.q}`);
    setTxt("sw-p1-val", `${p1.a}/${p1.q}`);
    setTxt("sw-p2-val", `${stats.hook_rerouted ?? p2.a}`);
    setTxt("sw-p3-val", `${p3.a}/${p3.q}`);

    // Cooldown badge
    const cdRem = Math.ceil(Number(lanesSnap.cooldown_remaining_s || 0));
    const cdEl = document.getElementById("sw-core-cd");
    const forceBtn = document.getElementById("sw-core-force-btn");
    if (cdEl) {
      cdEl.textContent = cdRem > 0 ? `${t("cd_cooling")} ${cdRem}s` : t("cd_ready");
      cdEl.className = `sw-cd-badge mono ${cdRem > 0 ? "is-cooling" : ""}`;
    }
    if (forceBtn) {
      const waitingSwitch = cdRem > 0 && Number(lanesSnap.queued || 0) > 0;
      forceBtn.classList.toggle("hidden", !waitingSwitch);
      const nextObj = mutex.find((l) => l.queued > 0 && l.id !== lanesSnap.active_lane);
      forceBtn.dataset.forceLane = lanesSnap.pending_lane || nextObj?.id || "";
    }

    // Segmented Unified Memory Bar
    const totalGb = Number(lanesSnap.memory_gb || 128);
    const activeMeta = mutex.find((l) => l.id === lanesSnap.active_lane) || null;
    const protGb = prot.reduce((acc, p) => acc + Number(p.mem_estimate_gb || 0), 0);
    const activeGb = Number(activeMeta?.mem_estimate_gb || 0);
    const freeGb =
      lanesSnap.free_memory_gb !== null && lanesSnap.free_memory_gb !== undefined
        ? Number(lanesSnap.free_memory_gb)
        : Math.max(0, totalGb - protGb - activeGb - 18);
    const usedGb = Math.max(0, Math.min(totalGb, totalGb - freeGb));
    const osGb = Math.max(8, Math.round((usedGb - protGb - activeGb) > 0 ? usedGb - protGb - activeGb : 16));

    const segOs = document.getElementById("sw-mem-os");
    const segProt = document.getElementById("sw-mem-prot");
    const segAct = document.getElementById("sw-mem-active");
    const swAct = document.getElementById("sw-swatch-active");
    if (segOs) segOs.style.width = `${Math.max(4, (osGb / totalGb) * 100).toFixed(1)}%`;
    if (segProt) segProt.style.width = `${protGb > 0 ? Math.max(4, (protGb / totalGb) * 100) : 0}%`;
    if (segAct) {
      segAct.style.width = `${activeGb > 0 ? Math.max(4, (activeGb / totalGb) * 100) : 0}%`;
      segAct.className = `sw-mem-seg active ${activeMeta?.mem_tight ? "vermilion" : "emerald"}`;
    }
    if (swAct) swAct.className = `sw-swatch active ${activeMeta?.mem_tight ? "vermilion" : ""}`;

    setTxt("sw-mem-legend-os", `${t("mem_os")} ~${Math.round(osGb)}G`);
    setTxt("sw-mem-legend-prot", `${t("mem_prot")} ~${protGb.toFixed(1)}G`);
    setTxt("sw-mem-legend-active", `${activeMeta ? activeMeta.label : "Bay"} ~${Math.round(activeGb)}G`);
    setTxt("sw-mem-summary", `${Math.round(freeGb)}G ${t("mem_free")} · ${Math.round(totalGb)}G`);
  }

  function nodePin(canvasEl, id, side = "bottom", xRatio = 0.5, yRatio = 0.5) {
    const el = canvasEl.querySelector(`[data-sw-node="${id}"]`);
    if (!el) return null;
    const cr = canvasEl.getBoundingClientRect();
    const r = el.getBoundingClientRect();
    if (!r.width || !r.height) return null;
    if (side === "top") return { x: r.left - cr.left + r.width * xRatio, y: r.top - cr.top };
    if (side === "bottom") return { x: r.left - cr.left + r.width * xRatio, y: r.bottom - cr.top };
    if (side === "right") return { x: r.right - cr.left, y: r.top - cr.top + r.height * yRatio };
    if (side === "left") return { x: r.left - cr.left, y: r.top - cr.top + r.height * yRatio };
    return { x: r.left - cr.left + r.width / 2, y: r.top - cr.top + r.height / 2 };
  }

  function bezierV(a, b) {
    const dy = b.y - a.y;
    const c1y = a.y + Math.max(10, dy * 0.52);
    const c2y = b.y - Math.max(10, dy * 0.48);
    return `M ${a.x.toFixed(1)} ${a.y.toFixed(1)} C ${a.x.toFixed(1)} ${c1y.toFixed(1)}, ${b.x.toFixed(1)} ${c2y.toFixed(1)}, ${b.x.toFixed(1)} ${b.y.toFixed(1)}`;
  }

  function drawWires() {
    const canvasEl = document.getElementById("sw-canvas");
    const svg = document.getElementById("sw-wires");
    if (!canvasEl || !svg) return;
    const cr = canvasEl.getBoundingClientRect();
    if (cr.width < 120 || cr.height < 120) return;

    svg.setAttribute("viewBox", `0 0 ${Math.round(cr.width)} ${Math.round(cr.height)}`);
    svg.setAttribute("width", String(Math.round(cr.width)));
    svg.setAttribute("height", String(Math.round(cr.height)));
    svg.innerHTML = "";

    const lanesSnap = state.data.lanes || {};
    const activeLane = lanesSnap.active_lane || "";
    const pendingLane = lanesSnap.pending_lane || "";
    const transitioning = ["draining", "stopping", "starting"].includes(lanesSnap.status);
    const mutex = getMutexLanes();
    const prot = getProtectedLanes();

    const simMode = state.simMode;
    const simWires = SIM_WIRES[simMode];
    const simNodes = SIM_NODES[simMode];
    // Map sim keys dynamically if host has different lane IDs
    const dynSimNodes = simNodes ? new Set(simNodes) : null;
    const dynSimWires = simWires ? new Set(simWires) : null;
    if (simMode === "sim-fast" && mutex[0]) {
      dynSimNodes.add(mutex[0].id);
      dynSimWires.add(`core-${mutex[0].id}`);
    } else if (simMode === "sim-heavy" && mutex[mutex.length - 1]) {
      dynSimNodes.add(mutex[mutex.length - 1].id);
      dynSimWires.add(`core-${mutex[mutex.length - 1].id}`);
    } else if (simMode === "sim-voice" && prot[0]) {
      dynSimNodes.add(prot[0].id);
    }

    const wires = [];
    const push = (id, d, kind, flow = false) => {
      if (d) wires.push({ id, d, kind, flow });
    };

    const orcaB = nodePin(canvasEl, "orca", "bottom");
    const t3B = nodePin(canvasEl, "t3", "bottom");
    const piT = nodePin(canvasEl, "pi", "top");
    const ocT = nodePin(canvasEl, "opencode", "top");
    const mgT = nodePin(canvasEl, "magpie", "top");

    const piOn = getConnector("pi")?.status === "connected";
    const ocOn = getConnector("opencode")?.status === "connected";
    const mgOn = getConnector("magpie")?.status === "connected";

    if (orcaB && piT) push("orca-pi", bezierV(orcaB, piT), piOn ? "emerald" : "slate", piOn);
    if (orcaB && ocT) push("orca-oc", bezierV(orcaB, ocT), ocOn ? "emerald" : "muted", ocOn);
    if (t3B && piT) push("t3-pi", bezierV(t3B, nodePin(canvasEl, "pi", "top", 0.65)), "slate", false);
    if (t3B && ocT) push("t3-oc", bezierV(t3B, ocT), ocOn ? "emerald" : "muted", ocOn);
    if (t3B && mgT) push("t3-mg", bezierV(t3B, mgT), mgOn ? "emerald" : "dashed", mgOn);

    const coreEl = canvasEl.querySelector('[data-sw-node="core"]');
    const coreRect = coreEl ? coreEl.getBoundingClientRect() : null;
    if (coreRect) {
      const topY = coreRect.top - cr.top;
      const clampX = (x) => Math.max(coreRect.left - cr.left + 24, Math.min(coreRect.right - cr.left - 24, x));
      for (const [cid, on, fallbackKind] of [
        ["pi", piOn, "slate"],
        ["opencode", ocOn, "slate"],
        ["magpie", mgOn, "dashed"],
      ]) {
        const bp = nodePin(canvasEl, cid, "bottom");
        if (bp) push(`${cid}-core`, bezierV(bp, { x: clampX(bp.x), y: topY }), on ? "emerald" : fallbackKind, on);
      }

      const botY = coreRect.bottom - cr.top;
      const left = coreRect.left - cr.left;
      const width = coreRect.width;
      const allTargets = [...mutex.map((l) => ({ id: l.id, prot: false, tight: l.mem_tight })), ...prot.map((p) => ({ id: p.id, prot: true, tight: false }))];
      allTargets.forEach((tObj, i) => {
        const pin = nodePin(canvasEl, tObj.id, "top");
        if (!pin) return;
        const frac = allTargets.length === 1 ? 0.5 : 0.1 + (0.8 * i) / (allTargets.length - 1);
        const startX = left + width * frac;
        let kind = "dashed";
        let flow = false;
        if (tObj.id === activeLane) {
          kind = tObj.tight ? "vermilion" : transitioning ? "amber" : "emerald";
          flow = true;
        } else if (transitioning && tObj.id === pendingLane) {
          kind = "amber";
          flow = true;
        } else if (tObj.prot) {
          kind = i === allTargets.length - prot.length ? "amber-soft" : "slate";
        }
        push(`core-${tObj.id}`, bezierV({ x: startX, y: botY }, pin), kind, flow);
      });
    }

    // Dedicated amber P0 bypass wire down the clean right gutter to the rightmost protected lane (Voice)
    const voiceR = nodePin(canvasEl, "voice", "right");
    const targetProt = prot.find((p) => /voice|lms/i.test(`${p.id} ${p.label} ${p.engine}`)) || (prot.length ? prot[prot.length - 1] : null);
    const protR = targetProt ? nodePin(canvasEl, targetProt.id, "right") : null;
    if (voiceR && protR) {
      const gutterX = Math.min(cr.width - 18, Math.max(voiceR.x, protR.x) + 28);
      const r = 10;
      const d = [
        `M ${voiceR.x.toFixed(1)} ${voiceR.y.toFixed(1)}`,
        `L ${(gutterX - r).toFixed(1)} ${voiceR.y.toFixed(1)}`,
        `Q ${gutterX.toFixed(1)} ${voiceR.y.toFixed(1)}, ${gutterX.toFixed(1)} ${(voiceR.y + r).toFixed(1)}`,
        `L ${gutterX.toFixed(1)} ${(protR.y - r).toFixed(1)}`,
        `Q ${gutterX.toFixed(1)} ${protR.y.toFixed(1)}, ${(gutterX - r).toFixed(1)} ${protR.y.toFixed(1)}`,
        `L ${protR.x.toFixed(1)} ${protR.y.toFixed(1)}`,
      ].join(" ");
      push("voice-bypass", d, "amber", true);
    }

    for (const w of wires) {
      let cls = `sw-wire ${w.kind}`;
      if (dynSimWires) {
        if (dynSimWires.has(w.id)) {
          cls =
            simMode === "sim-heavy" && w.id.startsWith("core-")
              ? "sw-wire vermilion sim-hot flow"
              : simMode === "sim-voice"
              ? "sw-wire amber sim-hot flow"
              : `${cls} sim-hot flow`;
        } else {
          cls += " sim-dim";
        }
      } else if (w.flow) {
        cls += " flow";
      }
      svg.appendChild(svgEl("path", { d: w.d, class: cls }));
    }

    if (voiceR && protR) {
      const pinCls = dynSimWires && !dynSimWires.has("voice-bypass") ? "sw-pin amber sim-dim" : "sw-pin amber";
      svg.appendChild(svgEl("circle", { cx: voiceR.x.toFixed(1), cy: voiceR.y.toFixed(1), r: 3.5, class: pinCls }));
      svg.appendChild(svgEl("circle", { cx: protR.x.toFixed(1), cy: protR.y.toFixed(1), r: 3.5, class: pinCls }));
    }

    canvasEl.querySelectorAll("[data-sw-node]").forEach((node) => {
      const nid = node.getAttribute("data-sw-node");
      node.classList.toggle("is-selected", nid === state.selectedNode);
      if (dynSimNodes) {
        node.classList.toggle("sim-hot", dynSimNodes.has(nid));
        node.classList.toggle("sim-dim", !dynSimNodes.has(nid));
      } else {
        node.classList.remove("sim-hot", "sim-dim");
      }
    });
  }

  function resolveNodeMeta(nid) {
    const mutex = getMutexLanes();
    const prot = getProtectedLanes();
    const m = mutex.find((x) => x.id === nid);
    if (m) {
      return {
        kind: "mutex",
        lane: m,
        icon: ICONS.cpu,
        title: m.label,
        role: t("node_mutex_role"),
        desc: m.bench_summary || m.subtitle,
      };
    }
    const p = prot.find((x) => x.id === nid);
    if (p) {
      return {
        kind: "protected",
        prot: p,
        icon: ICONS.shield,
        title: `${p.label} (${p.engine})`,
        role: t("node_prot_role"),
        desc: p.note,
      };
    }
    if (["pi", "opencode", "magpie"].includes(nid)) {
      return {
        kind: "connector",
        connectorId: nid,
        icon: ICONS.plug,
        title: t(`node_${nid}_title`),
        role: t(`node_${nid}_role`),
        desc: t(`node_${nid}_desc`),
      };
    }
    if (nid === "core") {
      return { kind: "core", icon: ICONS.dial, title: t("node_core_title"), role: t("node_core_role"), desc: t("node_core_desc") };
    }
    if (nid === "voice") {
      return { kind: "voice", icon: ICONS.mic, title: t("node_voice_title"), role: t("node_voice_role"), desc: t("node_voice_desc") };
    }
    if (nid === "t3") {
      return { kind: "shell", icon: ICONS.shell, title: t("node_t3_title"), role: t("node_t3_role"), desc: t("node_t3_desc") };
    }
    return { kind: "shell", icon: ICONS.shell, title: t("node_orca_title"), role: t("node_orca_role"), desc: t("node_orca_desc") };
  }

  function renderInspector() {
    const host = document.getElementById("sw-inspector");
    if (!host) return;
    const lanesSnap = state.data.lanes || {};
    const mutex = getMutexLanes();
    if (!state.selectedNode) {
      state.selectedNode = lanesSnap.active_lane || mutex[0]?.id || "core";
    }
    const meta = resolveNodeMeta(state.selectedNode);
    const activeLane = lanesSnap.active_lane || "";

    let chipsHtml = "";
    let actionsHtml = "";
    let extraHtml = "";

    if (meta.kind === "mutex") {
      const l = meta.lane;
      const isAct = l.id === activeLane;
      chipsHtml = `
        <span class="sw-insp-chip mono">${esc(l.engine)}</span>
        <span class="sw-insp-chip mono">${esc(l.context_label)}</span>
        <span class="sw-insp-chip mono">:${esc(l.port)}</span>
        <span class="sw-insp-chip mono">${esc(l.active_model_name || l.model_id)}${l.is_overridden ? ` (${esc(t("weight_custom_tag"))})` : ""}</span>
        <span class="sw-insp-chip mono">~${esc(Math.round(l.mem_estimate_gb || 0))} GB</span>
        ${isAct ? `<span class="sw-insp-chip ok">${esc(t("state_active"))}</span>` : `<span class="sw-insp-chip">${esc(t("state_standby"))}</span>`}
      `;
      if (!isAct) {
        actionsHtml += `<button class="btn btn-sm btn-vermilion" type="button" id="sw-btn-switch" data-lane="${esc(l.id)}">${esc(l.mem_tight ? t("btn_switch_tight") : t("btn_switch"))}</button>`;
      } else {
        actionsHtml += `<span class="mini-tag ok">${esc(t("btn_active"))}</span>`;
      }
      actionsHtml += `<button class="btn btn-sm" type="button" id="sw-btn-picker">${esc(state.pickerOpen ? t("btn_hide_weights") : t("btn_swap_weight"))}</button>`;
      if (l.mem_tight) {
        extraHtml += `<div class="sw-insp-note warn">${esc(t("tight_warning"))}</div>`;
      }
      if (state.pickerOpen) {
        const expected = (l.format || "mlx").toLowerCase();
        const allW = state.data.weights?.weights || [];
        const matched = allW.filter((w) => (w.format || "").toLowerCase() === expected);
        const rows = !matched.length
          ? `<div class="sw-weight-row"><span class="sw-weight-sub">${esc(t("picker_empty"))}</span></div>`
          : matched
              .map((w) => {
                const isCur = w.path === l.active_model_path;
                const badge = w.protected
                  ? `<span class="mini-tag lock">${esc(t("weight_protected_tag"))}</span>`
                  : isCur
                  ? `<span class="mini-tag ok">${esc(l.is_overridden ? t("weight_custom_tag") : t("weight_default_tag"))}</span>`
                  : "";
                const btn = w.protected
                  ? `<button class="btn btn-sm" type="button" disabled>${esc(t("btn_blocked"))}</button>`
                  : isCur
                  ? `<span class="sw-weight-sub">${esc(t("btn_in_use"))}</span>`
                  : `<button class="btn btn-sm btn-primary" type="button" data-mount-lane="${esc(l.id)}" data-mount-path="${esc(w.path)}">${esc(t("btn_mount"))}</button>`;
                return `
                  <div class="sw-weight-row ${w.protected ? "is-protected" : ""}">
                    <div class="sw-weight-main">
                      <div class="sw-weight-title">
                        <strong>${esc(w.display_name)}</strong>
                        <span class="sw-insp-chip mono">${esc((w.format || "").toUpperCase())}</span>
                        <span class="sw-insp-chip mono">${esc(w.size_gb)} GB</span>
                        ${badge}
                      </div>
                      <span class="sw-weight-sub mono">${esc(w.path)}${w.protected_reason ? ` · ${esc(w.protected_reason)}` : ""}</span>
                    </div>
                    <div>${btn}</div>
                  </div>`;
              })
              .join("");

        extraHtml += `
          <div class="sw-weight-picker" id="sw-model-picker">
            <div class="sw-picker-head">
              <strong>${esc(t("picker_title"))} ${esc(expected.toUpperCase())} (${esc(l.label)})</strong>
              <div class="row-actions">
                ${l.is_overridden ? `<button class="btn btn-sm" type="button" id="sw-btn-reset" data-lane="${esc(l.id)}">${esc(t("btn_reset_weight"))}</button>` : ""}
                <button class="btn btn-sm" type="button" id="sw-btn-close-picker">${esc(t("btn_close"))}</button>
              </div>
            </div>
            <div class="sw-weight-list">${rows}</div>
          </div>`;
      }
    } else if (meta.kind === "protected") {
      const p = meta.prot;
      chipsHtml = `
        <span class="sw-insp-chip mono">:${esc(p.port)}</span>
        <span class="sw-insp-chip mono">${esc(p.model_id)}</span>
        <span class="sw-insp-chip mono">${esc(p.context_label || "P0")}</span>
        <span class="sw-insp-chip warn">${esc(t("state_locked"))}</span>
      `;
      actionsHtml = `<span class="mini-tag lock">${esc(t("lock_badge"))}</span>`;
    } else if (meta.kind === "connector") {
      const c = getConnector(meta.connectorId);
      const connected = c?.status === "connected";
      chipsHtml = `
        <span class="sw-insp-chip ${connected ? "ok" : ""}">${esc(connected ? t("state_connected") : t("state_available"))}</span>
        <span class="sw-insp-chip mono">${esc(c?.config_path || "")}</span>
      `;
      if (meta.connectorId === "magpie") {
        extraHtml += `<div class="sw-insp-note ok">${esc(t("magpie_note"))}</div>`;
      }
      if (!connected && c?.supports_apply) {
        actionsHtml += `<button class="btn btn-sm btn-vermilion" type="button" id="sw-btn-conn-apply" data-target="${esc(meta.connectorId)}">${esc(t("btn_connect_test"))}</button>`;
      } else if (connected) {
        actionsHtml += `<button class="btn btn-sm btn-primary" type="button" id="sw-btn-conn-test" data-target="${esc(meta.connectorId)}">${esc(t("btn_test"))}</button>`;
        if (c?.supports_rollback) {
          actionsHtml += `<button class="btn btn-sm" type="button" id="sw-btn-conn-rollback" data-target="${esc(meta.connectorId)}">${esc(t("btn_rollback"))}</button>`;
        }
      }
      actionsHtml += `<button class="btn btn-sm" type="button" id="sw-btn-copy-snippet">${esc(t("btn_copy_snippet"))}</button>`;
      if (c?.preview_snippet) {
        extraHtml += `
          <div class="sw-insp-snippet-wrap">
            <div class="sw-insp-snippet-head">
              <span>${esc(c.name)}</span>
              <span class="mono">${esc(state.data.connectors?.gateway_url || "http://127.0.0.1:4375/v1")}</span>
            </div>
            <pre class="sw-insp-code mono">${esc(c.preview_snippet)}</pre>
          </div>`;
      }
    } else if (meta.kind === "core") {
      const gw = state.data.connectors?.gateway_url || `http://127.0.0.1:${window.swapbayApp?.port || 4375}/v1`;
      chipsHtml = `
        <span class="sw-insp-chip mono">${esc(gw)}</span>
        <span class="sw-insp-chip mono">Wait-to-Drain</span>
        <span class="sw-insp-chip mono">${esc(lanesSnap.cooldown_s || 60)}s cooldown</span>
        <span class="sw-insp-chip ok">Sampling passthrough</span>
      `;
      actionsHtml = `<button class="btn btn-sm" type="button" id="sw-btn-copy-url">${esc(t("btn_copy_url"))}</button>`;
    } else {
      chipsHtml = `<span class="sw-insp-chip mono">${esc(meta.kind === "voice" ? "P0 Bypass" : `Shared :${window.swapbayApp?.port || 4375}/v1`)}</span>`;
    }

    const fb =
      state.feedback && state.feedback.node === state.selectedNode
        ? `<div class="sw-insp-note ${state.feedback.ok ? "ok" : "warn"}">${esc(state.feedback.text)}</div>`
        : "";

    host.innerHTML = `
      <div class="sw-insp-main">
        <div class="sw-insp-emblem" aria-hidden="true">${meta.icon}</div>
        <div class="sw-insp-copy">
          <div class="sw-insp-title-row">
            <strong>${esc(meta.title)}</strong>
            <span class="sw-insp-role">${esc(meta.role)}</span>
          </div>
          <p class="sw-insp-desc">${esc(meta.desc)}</p>
          <div class="sw-insp-chips">${chipsHtml}</div>
        </div>
        <div class="sw-insp-actions">${actionsHtml}</div>
      </div>
      ${fb}
      ${extraHtml}
    `;

    bindInspectorActions(meta);
  }

  function bindInspectorActions(meta) {
    const swBtn = document.getElementById("sw-btn-switch");
    if (swBtn) {
      swBtn.onclick = () => window.swapbayApp?.requestSwitch(swBtn.dataset.lane, false);
    }

    const pickerBtn = document.getElementById("sw-btn-picker");
    if (pickerBtn) {
      pickerBtn.onclick = async () => {
        state.pickerOpen = !state.pickerOpen;
        if (state.pickerOpen && !state.data.weights) {
          await window.swapbayApp?.refreshWeights(false);
        }
        renderInspector();
      };
    }

    const closeBtn = document.getElementById("sw-btn-close-picker");
    if (closeBtn) {
      closeBtn.onclick = () => {
        state.pickerOpen = false;
        renderInspector();
      };
    }

    const resetBtn = document.getElementById("sw-btn-reset");
    if (resetBtn) {
      resetBtn.onclick = async () => {
        const res = await fetch("/api/lanes/assign-model", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ lane: resetBtn.dataset.lane, reset: true }),
        });
        const data = await res.json().catch(() => ({}));
        if (data.state) state.data.lanes = data.state;
        state.feedback = { node: state.selectedNode, ok: res.ok, text: data.message || data.error || "Reset" };
        window.swapbayApp?.toast(state.feedback.text, res.ok ? "ok" : "warn");
        renderAll();
      };
    }

    document.querySelectorAll("[data-mount-path]").forEach((btn) => {
      btn.onclick = async () => {
        btn.disabled = true;
        const res = await fetch("/api/lanes/assign-model", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ lane: btn.dataset.mountLane, model_path: btn.dataset.mountPath }),
        });
        const data = await res.json().catch(() => ({}));
        if (data.state) state.data.lanes = data.state;
        state.feedback = { node: state.selectedNode, ok: res.ok, text: data.message || data.error || "Updated" };
        window.swapbayApp?.toast(state.feedback.text, res.ok ? "ok" : "warn");
        renderAll();
      };
    });

    const applyBtn = document.getElementById("sw-btn-conn-apply");
    if (applyBtn) {
      applyBtn.onclick = async () => {
        const target = applyBtn.dataset.target;
        applyBtn.disabled = true;
        try {
          const ar = await fetch("/api/connectors/apply", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ target, dry_run: false }),
          });
          const ad = await ar.json().catch(() => ({}));
          if (!ar.ok || !ad.ok) {
            state.feedback = { node: target, ok: false, text: ad.error || "Apply failed" };
            renderInspector();
            return;
          }
          const tr = await fetch("/api/connectors/test", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ target }),
          });
          const td = await tr.json().catch(() => ({}));
          state.feedback = { node: target, ok: Boolean(td.ok), text: `${ad.message || ""} ${td.message || ""}`.trim() };
          window.swapbayApp?.toast(state.feedback.text, td.ok ? "ok" : "warn");
          await window.swapbayApp?.refreshConnectors();
        } finally {
          applyBtn.disabled = false;
        }
      };
    }

    const testBtn = document.getElementById("sw-btn-conn-test");
    if (testBtn) {
      testBtn.onclick = async () => {
        const target = testBtn.dataset.target;
        testBtn.disabled = true;
        try {
          const tr = await fetch("/api/connectors/test", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ target }),
          });
          const td = await tr.json().catch(() => ({}));
          state.feedback = { node: target, ok: Boolean(td.ok), text: td.message || td.error || "Done" };
          window.swapbayApp?.toast(state.feedback.text, td.ok ? "ok" : "warn");
          renderInspector();
        } finally {
          testBtn.disabled = false;
        }
      };
    }

    const rbBtn = document.getElementById("sw-btn-conn-rollback");
    if (rbBtn) {
      rbBtn.onclick = async () => {
        const target = rbBtn.dataset.target;
        rbBtn.disabled = true;
        const rr = await fetch("/api/connectors/rollback", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ target }),
        });
        const rd = await rr.json().catch(() => ({}));
        state.feedback = { node: target, ok: Boolean(rd.ok), text: rd.message || rd.error || "Rolled back" };
        window.swapbayApp?.toast(state.feedback.text, rd.ok ? "ok" : "warn");
        await window.swapbayApp?.refreshConnectors();
      };
    }

    const copySnip = document.getElementById("sw-btn-copy-snippet");
    if (copySnip && meta.connectorId) {
      copySnip.onclick = () => {
        const c = getConnector(meta.connectorId);
        if (c?.preview_snippet) {
          navigator.clipboard?.writeText(c.preview_snippet);
          window.swapbayApp?.toast(t("toast_copied"), "ok");
        }
      };
    }

    const copyUrl = document.getElementById("sw-btn-copy-url");
    if (copyUrl) {
      copyUrl.onclick = () => {
        const url = state.data.connectors?.gateway_url || `http://127.0.0.1:${window.swapbayApp?.port || 4375}/v1`;
        navigator.clipboard?.writeText(url);
        window.swapbayApp?.toast(`${t("toast_copied")}: ${url}`, "ok");
      };
    }
  }

  function selectNode(nid) {
    if (state.selectedNode !== nid) {
      state.pickerOpen = false;
    }
    state.selectedNode = nid;
    renderInspector();
    requestAnimationFrame(drawWires);
  }

  function setSimMode(mode) {
    state.simMode = SIM_WIRES[mode] ? mode : "live";
    document.querySelectorAll("#sw-sim-bar .sw-sim-btn").forEach((b) => {
      const act = b.dataset.sim === state.simMode;
      b.classList.toggle("active", act);
      b.setAttribute("aria-pressed", String(act));
    });
    const mutex = getMutexLanes();
    if (mode === "sim-fast" && mutex[0]) selectNode(mutex[0].id);
    else if (mode === "sim-heavy" && mutex[mutex.length - 1]) selectNode(mutex[mutex.length - 1].id);
    else if (mode === "sim-voice") selectNode("voice");
    else requestAnimationFrame(drawWires);
  }

  function bindNodeClicks() {
    document.querySelectorAll("#sw-canvas [data-sw-node]").forEach((el) => {
      if (el.dataset.bound === "1") return;
      el.dataset.bound = "1";
      el.addEventListener("click", (ev) => {
        if (window.swapbayApp?.isXrayMode()) {
          ev.preventDefault();
          ev.stopPropagation();
          window.swapbayApp.showXray(el.getAttribute("data-xray") || "");
          return;
        }
        const nid = el.getAttribute("data-sw-node");
        if (nid) selectNode(nid);
      });
      if (el.tagName !== "BUTTON") {
        el.addEventListener("keydown", (ev) => {
          if (ev.key === "Enter" || ev.key === " ") {
            ev.preventDefault();
            const nid = el.getAttribute("data-sw-node");
            if (nid) selectNode(nid);
          }
        });
      }
    });
  }

  function renderAll() {
    renderEngineRows();
    updateStaticLabels();
    renderInspector();
    requestAnimationFrame(drawWires);
  }

  function init() {
    if (state.initialized) return;
    const canvasEl = document.getElementById("sw-canvas");
    if (!canvasEl) return;
    state.initialized = true;
    bindNodeClicks();
    document.querySelectorAll("#sw-sim-bar .sw-sim-btn").forEach((btn) => {
      btn.addEventListener("click", () => setSimMode(btn.dataset.sim || "live"));
    });
    const forceBtn = document.getElementById("sw-core-force-btn");
    if (forceBtn) {
      forceBtn.addEventListener("click", (ev) => {
        ev.stopPropagation();
        if (forceBtn.dataset.forceLane) {
          window.swapbayApp?.requestSwitch(forceBtn.dataset.forceLane, true);
        }
      });
    }
    if (typeof window.ResizeObserver === "function") {
      state.resizeObserver = new ResizeObserver(() => requestAnimationFrame(drawWires));
      state.resizeObserver.observe(canvasEl);
    }
    window.addEventListener("resize", () => requestAnimationFrame(drawWires));
    document.addEventListener("swapbay:lang", renderAll);
  }

  window.swapbaySwitchboard = {
    init,
    update: (partial) => {
      Object.assign(state.data, partial || {});
      if (!state.initialized) init();
      renderAll();
    },
    selectNode,
    openWeightPicker: async (laneId) => {
      state.selectedNode = laneId;
      state.pickerOpen = true;
      if (!state.data.weights) {
        await window.swapbayApp?.refreshWeights(false);
      }
      renderAll();
    },
    redraw: () => requestAnimationFrame(drawWires),
  };
})();
