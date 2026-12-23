/**
 * Apex Hunter start-up. It wires the top bar, the summary strip, the job banner,
 * the keyboard shortcuts and the offline report to the views.
 */
import {
  apiFetch,
  bus,
  currentJob,
  fmtDist,
  fmtMph,
  fmtNum,
  fmtRoom,
  fmtSigned,
  getRunA,
  getRunSummary,
  getSegments,
  inDoubt,
  noRunReason,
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
  start,
  state,
  toggleTheme,
  toggleUnits,
  VIEWS,
} from "./store.js";
import { lapDelta } from "./measure.js";
import { initMapView } from "./map_view.js";
import { initTelemetryView } from "./telemetry_view.js";
import { initGGView } from "./gg_view.js";
import { initVideoDeck, pausePlayback, stepFrame, toggleBlinkRun, togglePlayback } from "./video_deck.js";
import { initSegmentsView } from "./segments_view.js";
import { initPaddockView } from "./paddock_view.js";
import { initNextRunView } from "./next_run_view.js";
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
  sel.value = state.eventId ?? ""; // Without an open event nothing is selected, so every choice opens one.
}

function renderSyncSelectors() {
  const segs = getSegments();
  const currentVal = state.compareSync === "distance" ? "distance" : (state.syncGateMode || "start");

  for (const id of ["compareSyncSelect", "compareSyncMode"]) {
    const sel = document.getElementById(id);
    if (!sel) continue;
    sel.replaceChildren();
    sel.add(new Option("Ghost · Start", "start"));
    sel.add(new Option("Ghost · Active Segment", "segment"));
    if (state.syncGateMode === "custom") {
      sel.add(new Option(`Ghost · Custom (${fmtDist(state.syncGateDist)})`, "custom"));
    }
    if (segs.length) {
      const grp = document.createElement("optgroup");
      grp.label = "Ghost · Segment Entry Gates";
      segs.forEach((seg, idx) => {
        if (idx === 0 && (seg.start_m ?? 0) <= 0.5) return; // S1 at 0m already covered by Start
        const opt = new Option(`Ghost · S${idx + 1} · ${seg.name} (${fmtDist(seg.start_m)})`, `seg:${seg.id}`);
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
      r.open_cones.length ? "review" : null,
      r.is_partial ? "partial" : null,
      r.suspected_off_course ? "Check line" : null,
      r.excluded ? "excluded" : null,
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
  const btnClr = document.getElementById("kpiClearanceCard");

  if (!sumA) {
    for (const el of [elTime, elTimeSub, elDelta, elOptSub, elGrip, elGripSub, elClr, elClrSub]) el.textContent = "—";
    elBadges.replaceChildren();
    elDelta.className = elClr.className = "kpi-value mono";
    btnClr.disabled = true;
    return;
  }

  // Run A Time
  const adjA = runAdjustedTime(sumA);
  if (elTime) elTime.textContent = sumA.dnf ? "DNF" : Number.isFinite(adjA) ? `${adjA.toFixed(3)} s` : "—";
  if (elTimeSub) {
    const parts = [];
    if (Number.isFinite(sumA.official_time_s)) parts.push(`Official ${sumA.official_time_s.toFixed(3)}s`);
    const tel = sumA.telemetry_time_s ?? sumA.elapsed_s;
    if (Number.isFinite(tel)) parts.push(`Recorded ${tel.toFixed(3)}s`);
    elTimeSub.textContent = parts.join(" · ") || sumA.label;
  }
  if (elBadges) {
    const pills = [];
    if (sumA.is_best) {
      pills.push(inDoubt(sumA)
        ? `<span class="pill pill-warn">Best · Review</span>`
        : `<span class="pill pill-gain">BEST</span>`);
    }
    if (sumA.cone_penalties > 0) pills.push(`<span class="pill pill-warn">+${sumA.cone_penalties * 2}s</span>`);
    if (sumA.dnf) pills.push(`<span class="pill pill-loss">DNF</span>`);
    elBadges.innerHTML = pills.join("");
  }

  // Delta vs B & Optimal
  const lap = lapDelta(sumA, sumB);
  if (elDelta) {
    elDelta.textContent = fmtSigned(lap?.delta_s, 3, " s");
    elDelta.className = `kpi-value mono ${!lap ? "" : lap.delta_s <= 0 ? "val-gain" : "val-loss"}`;
  }
  if (elOptSub) {
    const optimal = getRunSummary(OPTIMAL_ID);
    const toOptimal = lapDelta(optimal, sumA);
    elOptSub.textContent = [
      lap ? lap.clock : "No common lap time",
      toOptimal ? `Optimal ${optimal.telemetry_time_s.toFixed(3)} s (${fmtSigned(toOptimal.delta_s, 2, " s")})` : null,
    ].filter(Boolean).join(" · ");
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

  // Tightest cone pass. It is a warning only while a rear-camera flag is open.
  const review = sumA.open_cones;
  const passes = (runA?.tightest_passes || []).filter((p) => !review.length || review.includes(p.cone_id));
  const tight = passes.reduce((min, p) => (min && min.clearance_m <= p.clearance_m ? min : p), null);
  const where = tight ? `${tight.side} side · ${tight.cone_id} · at ${fmtDist(tight.s_m)}` : "No cone pass measured";
  elClr.textContent = review.length ? `Check ${review.join(", ")}` : fmtRoom(tight?.clearance_m);
  elClr.className = `kpi-value mono ${review.length ? "val-warn" : ""}`;
  elClrSub.textContent = review.length && tight ? `${fmtRoom(tight.clearance_m)} · ${where}` : where;
  btnClr.disabled = !tight;
  btnClr.onclick = () => setCursorDist(tight.s_m, "clearance");
}

/** Mark the open tab, and show the empty state when the event has no runs. */
function renderView() {
  document.querySelectorAll(".view-tabs .tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.view === state.view));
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
    if (currentJob()?.running) {
      if (title) title.textContent = "Processing this event";
      if (desc) desc.textContent = "Its runs appear here at the end.";
      if (procBtn) procBtn.hidden = true;
    } else if (ev && ev.raw_clip_count > 0) {
      if (title) title.textContent = ev.has_bundle ? "No recorded run found" : "This event is not processed yet";
      if (desc) desc.textContent = noRunReason() || "Process its TeslaCam files to see which run to beat and what to fix.";
      if (procBtn) procBtn.hidden = false;
    } else if (!ev && state.events.length) {
      if (title) title.textContent = "No event is open";
      if (desc) desc.textContent = "Choose an event in the list above.";
      if (procBtn) procBtn.hidden = true;
    } else {
      if (title) title.textContent = "No recorded run yet";
      if (desc) desc.textContent = ev ? "Upload the TeslaCam files of your run here or in the Paddock." : "Create an event, then upload the TeslaCam files of your run.";
      if (procBtn) procBtn.hidden = true;
    }
  } else {
    if (emptyEl) emptyEl.hidden = true;
    if (wsEl) wsEl.hidden = false;
  }
}

/** The progress of the open event. A job of another event reports its end in a toast. */
function renderJobBanner() {
  const job = currentJob();
  document.getElementById("jobBanner").hidden = !job?.running;
  if (!job?.running) return;
  const { stage = "queued", progress = 0, message = "" } = job.events.at(-1) || {};
  document.getElementById("jobStage").textContent = job.lost ? "waiting" : stage;
  document.getElementById("jobMessage").textContent = job.lost ? "The app does not answer. This page tries again." : message;
  document.getElementById("jobBarFill").style.width = `${progress}%`;
  document.getElementById("jobPct").textContent = `${Math.round(progress)}%`;
}

function setupGlobalEvents() {
  // Event switcher
  document.getElementById("eventSelect")?.addEventListener("change", async (e) => {
    await selectEvent(e.target.value);
    renderEventSelect(); // An event that did not load leaves the open one selected.
  });

  // Run A / B selectors & swap
  document.getElementById("runASelect")?.addEventListener("change", (e) => setRuns(e.target.value, state.runBId));
  document.getElementById("runBSelect")?.addEventListener("change", (e) => setRuns(state.runAId, e.target.value));
  document.getElementById("btnSwapRuns")?.addEventListener("click", () => setRuns(state.runBId, state.runAId));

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

  bus.on("view:changed", renderView);

  // Theme & units
  document.getElementById("btnTheme")?.addEventListener("click", toggleTheme);
  document.getElementById("btnUnits")?.addEventListener("click", toggleUnits);
  bus.on("theme:changed", syncThemeUnitButtons);
  bus.on("units:changed", () => { syncThemeUnitButtons(); renderSyncSelectors(); renderKpiStrip(); });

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
      showToast(`The report is ready (${mb} MB). Downloading ${res.filename}.`, "ok");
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

  // Global keyboard shortcuts. Combinations with Cmd, Ctrl or Alt belong to the browser.
  // The scrubber belongs to the player, so the shortcuts act there too.
  const dialogOpen = () => Boolean(document.querySelector(".modal-backdrop:not([hidden])"));
  const inField = () => document.activeElement?.matches("input:not([type=range]), select, textarea");
  // Without the player on the screen, Space presses the focused button as usual.
  const spacePlays = () => !dialogOpen() && !inField() && document.getElementById("panelVideo").offsetParent !== null;
  // Firefox presses a focused button on keyup, also when keydown was cancelled.
  document.addEventListener("keyup", (e) => { if (e.code === "Space" && spacePlays()) e.preventDefault(); });
  document.addEventListener("keydown", (e) => {
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    if (dialogOpen()) {
      if (e.key !== "Escape") return;
      closeVideoExportModal();
      helpModal.hidden = true;
      return;
    }
    if (inField()) return;
    if (e.code === "Space") {
      if (!spacePlays()) return;
      togglePlayback();
    } else if (e.key === "ArrowLeft") {
      if (e.shiftKey) { pausePlayback(); setCursorDist(state.cursorDist - 10, "key"); }
      else stepFrame(-1);
    } else if (e.key === "ArrowRight") {
      if (e.shiftKey) { pausePlayback(); setCursorDist(state.cursorDist + 10, "key"); }
      else stepFrame(1);
    } else if (e.key.toLowerCase() === "c") {
      toggleBlinkRun();
    } else if (e.key === "Escape") {
      setSegment(null);
    } else if (e.key.toLowerCase() === "t") {
      toggleTheme();
    } else if (e.key.toLowerCase() === "u") {
      toggleUnits();
    } else if (VIEWS[Number(e.key) - 1]) {
      setView(VIEWS[Number(e.key) - 1]);
    } else {
      return;
    }
    e.preventDefault();
  });

  bus.on("events:loaded", () => {
    renderEventSelect();
    if (state.bundle) renderView();
  });
  bus.on("job:update", () => {
    renderJobBanner();
    if (state.bundle) renderView();
  });
  bus.on("bundle:loaded", () => {
    renderEventSelect();
    renderJobBanner();
    renderRunSelectors();
    renderSyncSelectors();
    renderKpiStrip();
    renderView();
  });
  bus.on("runs:changed", () => {
    renderRunSelectors();
    renderKpiStrip();
  });
}

async function boot() {
  syncThemeUnitButtons();
  setupGlobalEvents();

  initMapView();
  initTelemetryView();
  initGGView();
  initVideoDeck();
  initSegmentsView();
  initPaddockView();
  initNextRunView();
  initVideoExportModal();

  try {
    await start();
  } catch (err) {
    showToast(err.message, "err", 6000);
  }
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", boot);
} else {
  boot();
}
