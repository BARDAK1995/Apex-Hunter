/**
 * Apex Hunter Main Bootstrap: Command Bar, KPI Strip, Job Progress Banner,
 * Keyboard Shortcuts, Portable Offline Export & Module Wiring.
 */
import {
  apiFetch,
  bus,
  fmtMph,
  fmtNum,
  fmtRoom,
  fmtSigned,
  getCourseLength,
  getRunA,
  getRunB,
  getRunSummary,
  getSegments,
  loadEvents,
  localizeText,
  OPTIMAL_ID,
  runAdjustedTime,
  runIdOf,
  runTimeOf,
  selectEvent,
  setCursorDist,
  setRuns,
  setSegment,
  setSyncOption,
  setView,
  showToast,
  speedUnit,
  state,
  toggleTheme,
  toggleUnits,
} from "./store.js";
import { initMapView } from "./map_view.js";
import { initTelemetryView } from "./telemetry_view.js";
import { initGGView } from "./gg_view.js";
import { initVideoDeck, pausePlayback, stepFrame, toggleBlinkRun, togglePlayback } from "./video_deck.js";
import { initSegmentsView } from "./segments_view.js";
import { initPaddockView } from "./paddock_view.js";
import { closeVideoExportModal, initVideoExportModal } from "./export_video.js";

// Polyfill CanvasRenderingContext2D.roundRect for older macOS Safari versions
if (typeof CanvasRenderingContext2D !== "undefined" && !CanvasRenderingContext2D.prototype.roundRect) {
  CanvasRenderingContext2D.prototype.roundRect = function (x, y, w, h, r = 0) {
    const rad = Math.min(typeof r === "number" ? r : 0, Math.abs(w) / 2, Math.abs(h) / 2);
    this.moveTo(x + rad, y);
    this.arcTo(x + w, y, x + w, y + h, rad);
    this.arcTo(x + w, y + h, x, y + h, rad);
    this.arcTo(x, y + h, x, y, rad);
    this.arcTo(x, y, x + w, y, rad);
    this.closePath();
    return this;
  };
}

function syncThemeUnitButtons() {
  document.body.className = `theme-${state.theme} view-${state.view}`;
  const tBtn = document.getElementById("btnTheme");
  if (tBtn) tBtn.textContent = state.theme === "dark" ? "☀ Sun" : "☾ Pit";
  const uBtn = document.getElementById("btnUnits");
  if (uBtn) uBtn.textContent = state.units === "imperial" ? "MPH·ft" : "KM/H·m";
}

function renderEventSelect() {
  const sel = document.getElementById("eventSelect");
  if (!sel) return;
  sel.replaceChildren();
  if (!state.events.length) {
    sel.add(new Option("No events found", ""));
    return;
  }
  for (const ev of state.events) {
    const tag = ev.has_bundle ? ` (${ev.run_count} runs)` : ev.raw_clip_count ? ` (${ev.raw_clip_count} clips · unprocessed)` : " (empty)";
    sel.add(new Option(`${ev.name}${tag}`, ev.id));
  }
  if (state.eventId) sel.value = state.eventId;
}

function renderSyncSelectors() {
  const segs = getSegments();
  const currentVal = state.compareSync === "distance" ? "distance" : (state.syncGateMode || "start");

  for (const id of ["compareSyncSelect", "compareSyncMode"]) {
    const sel = document.getElementById(id);
    if (!sel) continue;
    sel.replaceChildren();
    sel.add(new Option("Ghost · Start (0 m)", "start"));
    sel.add(new Option("Ghost · Active Segment", "segment"));
    if (state.syncGateMode === "custom") {
      sel.add(new Option(`Ghost · Custom (${Math.round(state.syncGateDist)} m)`, "custom"));
    }
    if (segs.length) {
      const grp = document.createElement("optgroup");
      grp.label = "Ghost · Segment Entry Gates";
      segs.forEach((seg, idx) => {
        if (idx === 0 && (seg.start_m ?? 0) <= 0.5) return; // S1 at 0m already covered by Start
        const opt = new Option(`Ghost · S${idx + 1} · ${seg.name} (${Math.round(seg.start_m)} m)`, `seg:${seg.id}`);
        grp.appendChild(opt);
      });
      if (grp.children.length) sel.appendChild(grp);
    }
    sel.add(new Option("Same Meter (Line)", "distance"));
    sel.value = currentVal;
  }
}

function renderRunSelectors() {
  const selA = document.getElementById("runASelect");
  const selB = document.getElementById("runBSelect");
  if (!selA || !selB) return;

  const runs = state.bundle?.runs || [];
  selA.replaceChildren();
  selB.replaceChildren();

  if (state.bundle?.theoretical_optimal) {
    const optT = state.bundle.theoretical_optimal.purple_time_s ?? state.bundle.theoretical_optimal.time_s;
    selB.add(new Option(`★ Theoretical Optimal (${fmtNum(optT, 3)}s)`, OPTIMAL_ID));
  }

  for (const r of runs) {
    const id = runIdOf(r);
    const t = runTimeOf(r);
    const flags = [
      r.dnf ? "DNF" : null,
      r.cone_penalties > 0 ? `+${r.cone_penalties}c` : null,
      r.is_best ? "BEST" : null,
      r.is_partial ? "partial" : null,
      r.activity_type === "warmup_slalom" ? "warm-up" : null,
    ]
      .filter(Boolean)
      .join(" ");
    const txt = `${r.label || id}${Number.isFinite(t) ? ` · ${t.toFixed(2)}s` : ""}${flags ? ` [${flags}]` : ""}`;
    selA.add(new Option(txt, id));
    selB.add(new Option(txt, id));
  }

  if (state.runAId) selA.value = state.runAId;
  if (state.runBId) selB.value = state.runBId;
}

function renderKpiStrip() {
  const b = state.bundle;
  const sumA = getRunSummary(state.runAId);
  const sumB = getRunSummary(state.runBId);
  const runA = getRunA();
  const u = speedUnit();

  const elTime = document.getElementById("kpiRunATime");
  const elTimeSub = document.getElementById("kpiRunASub");
  const elBadges = document.getElementById("kpiRunABadges");
  const elDelta = document.getElementById("kpiDelta");
  const elOptSub = document.getElementById("kpiOptimalSub");
  const elGrip = document.getElementById("kpiGrip");
  const elGripSub = document.getElementById("kpiGripSub");
  const elClr = document.getElementById("kpiClearance");
  const elClrSub = document.getElementById("kpiClearanceSub");
  const elTopHead = document.getElementById("kpiTopFixHeadline");
  const elTopDet = document.getElementById("kpiTopFixDetail");
  const btnJumpTop = document.getElementById("btnJumpTopFix");

  if (!b || !sumA) return;

  // Run A Time
  const tA = runTimeOf(sumA);
  const adjA = runAdjustedTime(sumA);
  if (elTime) elTime.textContent = sumA.dnf ? "DNF" : Number.isFinite(adjA) ? `${adjA.toFixed(3)} s` : "—";
  if (elTimeSub) {
    const parts = [];
    if (Number.isFinite(sumA.official_time_s)) parts.push(`Official ${sumA.official_time_s.toFixed(3)}s`);
    const tel = sumA.telemetry_time_s ?? sumA.elapsed_s;
    if (Number.isFinite(tel)) parts.push(`Tel ${tel.toFixed(3)}s`);
    elTimeSub.textContent = parts.join(" · ") || sumA.label;
  }
  if (elBadges) {
    const pills = [];
    if (sumA.is_best) pills.push(`<span class="pill pill-gain">BEST</span>`);
    if (sumA.cone_penalties > 0) pills.push(`<span class="pill pill-warn">+${sumA.cone_penalties * 2}s</span>`);
    if (sumA.dnf) pills.push(`<span class="pill pill-loss">DNF</span>`);
    elBadges.innerHTML = pills.join("");
  }

  // Delta vs B & Optimal
  const tB = runTimeOf(sumB);
  const diff = Number.isFinite(tA) && Number.isFinite(tB) ? tA - tB : null;
  if (elDelta) {
    elDelta.textContent = fmtSigned(diff, 3, " s");
    elDelta.className = `kpi-value mono ${!Number.isFinite(diff) ? "" : diff <= 0 ? "val-gain" : "val-loss"}`;
  }
  const opt = b.theoretical_optimal;
  if (elOptSub) {
    const pTime = opt?.purple_time_s ?? opt?.time_s;
    elOptSub.textContent = Number.isFinite(pTime)
      ? `Optimal: ${pTime.toFixed(3)}s (${Number.isFinite(tA) ? fmtSigned(pTime - tA, 2, "s") : "—"})`
      : `vs ${sumB?.label || "—"}`;
  }

  // Peak Pace & Grip
  if (elGrip) {
    elGrip.textContent = `${fmtMph(sumA.peak_mph, 1)} ${u} · ${fmtNum(sumA.peak_lat_g, 2)}g`;
  }
  if (elGripSub) {
    const brkG = sumA.peak_brake_g ?? runA?.gg_stats?.peak_brake_g;
    const util = runA?.gg_stats?.traction_util_pct;
    elGripSub.textContent = `Peak brake ${fmtNum(brkG, 2)}g · Traction util ${fmtNum(util, 0)}%`;
  }

  // Tightest Cone Room
  const minClr = sumA.min_clearance_m;
  if (elClr) {
    elClr.textContent = fmtRoom(minClr);
    elClr.className = `kpi-value mono ${!Number.isFinite(minClr) ? "" : minClr < 0.30 ? "val-loss" : minClr < 0.70 ? "val-warn" : "val-gain"}`;
  }
  if (elClrSub) {
    const coneCnt = (b.cones || []).length;
    elClrSub.textContent = Number.isFinite(minClr)
      ? `${minClr < 0.30 ? "⚠ Near-hit risk!" : "Clean margin"} · ${coneCnt} cones mapped`
      : coneCnt
      ? `${coneCnt} cones mapped`
      : "Run full vision to measure cone room";
  }

  // Top Coaching Fix
  const coaches = b.coaching_summary || [];
  const topFix =
    coaches.find((c) => c.run_id && String(c.run_id) === String(state.runAId)) ||
    coaches[0] ||
    null;

  if (topFix && elTopHead && elTopDet && btnJumpTop) {
    const headLocal = localizeText(topFix.headline || "");
    const alreadyHasDelta = /[+-]\d+\.\d+\s*s\b/i.test(headLocal);
    const gainTag = !alreadyHasDelta && Number.isFinite(topFix.potential_gain_s) && topFix.potential_gain_s > 0.005
      ? ` (−${topFix.potential_gain_s.toFixed(2)}s)`
      : "";
    elTopHead.textContent = `${headLocal}${gainTag}`;
    elTopDet.textContent = localizeText(topFix.detail || "");
    btnJumpTop.hidden = false;
    btnJumpTop.onclick = () => {
      if (topFix.segment_id != null) setSegment(topFix.segment_id, { jumpToEntry: false });
      if (Number.isFinite(topFix.focus_m)) setCursorDist(topFix.focus_m, "coaching");
      if (state.view === "paddock") setView("cockpit");
    };
  } else if (elTopHead && elTopDet && btnJumpTop) {
    elTopHead.textContent = "Clean baseline run — compare against another run or Optimal";
    elTopDet.textContent = "Click any segment below for detailed braking, grip & line breakdown.";
    btnJumpTop.hidden = true;
  }
}

function updateEmptyVsWorkspace() {
  const emptyEl = document.getElementById("emptyState");
  const wsEl = document.getElementById("workspace");
  const hasRuns = Boolean(state.bundle && (state.bundle.runs || []).length > 0);
  const inPaddock = state.view === "paddock";

  if (!hasRuns && !inPaddock) {
    if (emptyEl) emptyEl.hidden = false;
    if (wsEl) wsEl.hidden = true;
    const title = document.getElementById("emptyTitle");
    const desc = document.getElementById("emptyDesc");
    const procBtn = document.getElementById("btnEmptyProcess");
    const ev = state.events.find((e) => e.id === state.eventId);
    if (ev && ev.raw_clip_count > 0) {
      if (title) title.textContent = `${ev.name} · Ready to Process`;
      if (desc) desc.textContent = `Found ${ev.raw_clip_count} TeslaCam clip(s) in raw/. Click Process Event to auto-extract SEI telemetry, fix GPS jumps, detect runs, map cones & generate race coaching.`;
      if (procBtn) procBtn.hidden = false;
    } else {
      if (title) title.textContent = ev ? `${ev.name} · Drop Heat 1 Clips` : "Welcome to Apex Hunter";
      if (desc) desc.textContent = "Drop decrypted TeslaCam MP4s or ZIPs below to automatically analyze runs, cone clearance, braking points, G-G traction & multi-camera replays.";
      if (procBtn) procBtn.hidden = true;
    }
  } else {
    if (emptyEl) emptyEl.hidden = true;
    if (wsEl) wsEl.hidden = false;
  }
}

function setupJobBanner() {
  const banner = document.getElementById("jobBanner");
  const stageEl = document.getElementById("jobStage");
  const msgEl = document.getElementById("jobMessage");
  const fillEl = document.getElementById("jobBarFill");
  const pctEl = document.getElementById("jobPct");
  let hideTimer = 0;

  bus.on("job:update", (ev) => {
    if (!banner) return;
    clearTimeout(hideTimer);
    banner.hidden = false;
    if (stageEl) stageEl.textContent = (ev.stage || "working").toUpperCase();
    if (msgEl) msgEl.textContent = ev.message || "";
    const pct = Math.max(0, Math.min(100, Number(ev.progress || 0)));
    if (fillEl) fillEl.style.width = `${pct}%`;
    if (pctEl) pctEl.textContent = `${Math.round(pct)}%`;

    if (ev.type === "done" || ev.type === "error") {
      hideTimer = setTimeout(() => { banner.hidden = true; }, ev.type === "done" ? 2600 : 6000);
    }
  });
}

function setupGlobalEvents() {
  // Event switcher
  document.getElementById("eventSelect")?.addEventListener("change", (e) => {
    if (e.target.value) selectEvent(e.target.value);
  });

  // Run A / B selectors & swap
  document.getElementById("runASelect")?.addEventListener("change", (e) => setRuns(e.target.value, state.runBId));
  document.getElementById("runBSelect")?.addEventListener("change", (e) => setRuns(state.runAId, e.target.value));
  document.getElementById("btnSwapRuns")?.addEventListener("click", () => {
    if (!state.runBId || state.runBId === OPTIMAL_ID) {
      showToast("Cannot set Theoretical Optimal as primary Run A.", "warn");
      return;
    }
    setRuns(state.runBId, state.runAId);
  });

  // Ghost Race / Sync gate selectors (mirrored between Map & Video Deck)
  const onSyncSelect = (e) => {
    const val = e.target.value;
    const isMidGate = val === "segment" || val.startsWith("seg:");
    setSyncOption(val, { autoCompareVideo: isMidGate });
  };
  document.getElementById("compareSyncSelect")?.addEventListener("change", onSyncSelect);
  document.getElementById("compareSyncMode")?.addEventListener("change", onSyncSelect);
  bus.on("sync:changed", renderSyncSelectors);
  bus.on("segment:changed", () => {
    if (state.syncGateMode === "segment") bus.emit("sync:changed", { compareSync: state.compareSync, syncGateMode: state.syncGateMode });
    renderSyncSelectors();
  });

  // View tabs
  document.querySelectorAll(".view-tabs .tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => setView(btn.dataset.view));
  });
  document.getElementById("btnOpenPaddock")?.addEventListener("click", () => setView("paddock"));

  bus.on("view:changed", (v) => {
    document.querySelectorAll(".view-tabs .tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.view === v));
    updateEmptyVsWorkspace();
  });

  // Theme & units
  document.getElementById("btnTheme")?.addEventListener("click", toggleTheme);
  document.getElementById("btnUnits")?.addEventListener("click", toggleUnits);
  bus.on("theme:changed", syncThemeUnitButtons);
  bus.on("units:changed", () => { syncThemeUnitButtons(); renderKpiStrip(); });

  // Portable Offline Export
  document.getElementById("btnExport")?.addEventListener("click", async () => {
    if (state.offline) {
      showToast("Already viewing an offline exported report.", "info");
      return;
    }
    if (!state.eventId) return;
    try {
      showToast("Building portable offline HTML report…", "info");
      const res = await apiFetch(`/api/events/${encodeURIComponent(state.eventId)}/export`, { method: "POST" });
      const mb = (res.size_bytes / (1024 * 1024)).toFixed(2);
      showToast(`Export ready (${mb} MB) — downloading ${res.filename}`, "ok");
      const a = document.createElement("a");
      a.href = res.download_url;
      a.download = res.filename;
      a.click();
    } catch (err) {
      showToast(`Export failed: ${err.message}`, "err");
    }
  });

  // Help modal
  const helpModal = document.getElementById("helpModal");
  document.getElementById("btnHelp")?.addEventListener("click", () => { if (helpModal) helpModal.hidden = false; });
  document.getElementById("btnCloseHelp")?.addEventListener("click", () => { if (helpModal) helpModal.hidden = true; });
  helpModal?.addEventListener("click", (e) => { if (e.target === helpModal) helpModal.hidden = true; });

  // Global keyboard shortcuts (never hijack macOS Cmd+ / Ctrl+ / Alt+ browser shortcuts!)
  document.addEventListener("keydown", (e) => {
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    if (/INPUT|SELECT|TEXTAREA/.test(document.activeElement?.tagName || "")) return;
    if (e.code === "Space") {
      e.preventDefault();
      togglePlayback();
    } else if (e.key === "ArrowLeft") {
      e.preventDefault();
      if (e.shiftKey) { pausePlayback(); setCursorDist(state.cursorDist - 10, "key"); }
      else stepFrame(-1);
    } else if (e.key === "ArrowRight") {
      e.preventDefault();
      if (e.shiftKey) { pausePlayback(); setCursorDist(state.cursorDist + 10, "key"); }
      else stepFrame(1);
    } else if (e.key.toLowerCase() === "c") {
      toggleBlinkRun();
    } else if (e.key === "Escape") {
      const vidModal = document.getElementById("videoExportModal");
      if (vidModal && !vidModal.hidden) closeVideoExportModal();
      else if (helpModal && !helpModal.hidden) helpModal.hidden = true;
      else setSegment(null);
    } else if (e.key.toLowerCase() === "t") {
      toggleTheme();
    } else if (e.key.toLowerCase() === "u") {
      toggleUnits();
    } else if (["1", "2", "3", "4", "5"].includes(e.key)) {
      const views = ["cockpit", "map", "telemetry", "video", "paddock"];
      setView(views[Number(e.key) - 1]);
    }
  });

  bus.on("events:loaded", renderEventSelect);
  bus.on("bundle:loaded", () => {
    renderEventSelect();
    renderRunSelectors();
    renderSyncSelectors();
    renderKpiStrip();
    updateEmptyVsWorkspace();
  });
  bus.on("runs:changed", () => {
    renderRunSelectors();
    renderKpiStrip();
  });
}

async function boot() {
  syncThemeUnitButtons();
  setupJobBanner();
  setupGlobalEvents();

  initMapView();
  initTelemetryView();
  initGGView();
  initVideoDeck();
  initSegmentsView();
  initPaddockView();
  initVideoExportModal();

  try {
    await loadEvents();
  } catch (err) {
    showToast(`Failed to connect to Apex Hunter API: ${err.message}`, "err", 6000);
  }
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", boot);
} else {
  boot();
}
