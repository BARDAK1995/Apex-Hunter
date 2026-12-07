/**
 * Export Race Video (HD MP4) Modal — 1-Click Shareable Video Compositor UI
 * Supports 3-View, 4-View (+ Rectified Rear), 1-View Front+HUD, and A-vs-B Ghost Split-Screen
 * with live SSE render progress, inline HTTP 206 playback preview, download & event clip history.
 */
import {
  apiFetch,
  getActiveSegment,
  getSegments,
  getSyncAnchor,
  OPTIMAL_ID,
  runIdOf,
  runTimeOf,
  showToast,
  state,
} from "./store.js";

let modalEl;
let selectedLayout = "three_views";
let activeEs = null;

function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function syncQualityDefaults({ updateFps = true } = {}) {
  const selQual = document.getElementById("vidExpQuality");
  const selFps = document.getElementById("vidExpFps");
  const btn = document.getElementById("btnStartVidExport");
  const q = selQual?.value || "master";

  if (updateFps && selFps) {
    selFps.value = q === "fast_720p" ? "30" : "36";
  }
  if (btn) {
    const labelMap = {
      master: "Render 2.9K MP4",
      high_1080p: "Render 1080p MP4",
      fast_720p: "Render 720p MP4",
    };
    btn.textContent = labelMap[q] || "Render MP4";
  }
}

function updateLayoutVisibility() {
  const isCompare = selectedLayout === "compare_ab";
  const usesSides = selectedLayout === "three_views" || selectedLayout === "four_views";

  document.querySelectorAll("#vidExpLayouts .layout-card").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.layout === selectedLayout);
  });

  const cmpWrap = document.getElementById("vidExpCompareWrap");
  const syncWrap = document.getElementById("vidExpSyncWrap");
  const sideWrap = document.getElementById("vidExpSideWrap");
  const syncHint = document.getElementById("vidExpSyncHint");

  if (cmpWrap) cmpWrap.hidden = !isCompare;
  if (syncWrap) syncWrap.hidden = !isCompare;
  if (sideWrap) sideWrap.hidden = !usesSides;
  if (syncHint) {
    const anchor = getSyncAnchor();
    syncHint.hidden = !isCompare;
    if (isCompare) {
      syncHint.textContent = `Sync Gate: ${anchor.label}`;
    }
  }
}

function populateExportOptions() {
  const runs = (state.bundle?.runs || []).filter((r) => runIdOf(r) && runIdOf(r) !== OPTIMAL_ID);
  const segs = getSegments();

  const badge = document.getElementById("vidExpEventBadge");
  if (badge) badge.textContent = state.bundle?.name || state.eventId || "—";

  const selA = document.getElementById("vidExpRunA");
  const selB = document.getElementById("vidExpRunB");
  if (selA && selB) {
    selA.replaceChildren();
    selB.replaceChildren();
    for (const r of runs) {
      const id = runIdOf(r);
      const t = runTimeOf(r);
      const lbl = `${r.label || id}${Number.isFinite(t) ? ` · ${t.toFixed(2)}s` : ""}`;
      selA.add(new Option(lbl, id));
      selB.add(new Option(lbl, id));
    }
    if (state.runAId && runs.some((r) => runIdOf(r) === state.runAId)) {
      selA.value = state.runAId;
    }
    // Pre-fill Compare Run B (if current Run B is _optimal, pick best clean real run or another real run)
    let defB = state.runBId && state.runBId !== OPTIMAL_ID ? state.runBId : null;
    if (!defB || defB === selA.value) {
      const bestId = state.bundle?.theoretical_optimal?.best_clean_run_id;
      defB = bestId && bestId !== selA.value
        ? bestId
        : runIdOf(runs.find((r) => runIdOf(r) !== selA.value) || runs[0]);
    }
    if (defB) selB.value = defB;
  }

  // Scope dropdown: Full Run + Active Segment + All Segments
  const selScope = document.getElementById("vidExpScope");
  if (selScope) {
    selScope.replaceChildren();
    selScope.add(new Option("Full Run (Start → Finish)", ""));
    const activeSeg = getActiveSegment();
    segs.forEach((s, idx) => {
      const tag = activeSeg && String(activeSeg.id) === String(s.id) ? " ★ Active" : "";
      selScope.add(new Option(`S${idx + 1} · ${s.name} (${Math.round(s.start_m)}–${Math.round(s.end_m)}m)${tag}`, String(s.id)));
    });
    if (activeSeg) selScope.value = String(activeSeg.id);
  }

  // Pre-fill Units & Sync mode from current app state
  const selUnits = document.getElementById("vidExpUnits");
  if (selUnits) selUnits.value = state.units || "imperial";

  const selSync = document.getElementById("vidExpSync");
  if (selSync) selSync.value = state.compareSync === "distance" ? "distance" : "ghost";

  syncQualityDefaults({ updateFps: false });
  updateLayoutVisibility();
}

function showPreview(url, downloadUrl, filename, metaText = "") {
  const wrap = document.getElementById("vidExpPreviewWrap");
  const title = document.getElementById("vidExpPreviewTitle");
  const meta = document.getElementById("vidExpPreviewMeta");
  const dlBtn = document.getElementById("btnVidExpDownload");
  const player = document.getElementById("vidExpPreviewPlayer");
  if (!wrap || !player) return;

  wrap.hidden = false;
  if (title) title.textContent = filename;
  if (meta) {
    meta.textContent = metaText || "MP4";
    meta.hidden = !metaText;
  }
  if (dlBtn) {
    dlBtn.href = downloadUrl || `${url}?download=1`;
    dlBtn.download = filename;
  }
  player.src = url;
  player.load();
}

async function refreshExportsList() {
  const listEl = document.getElementById("vidExpHistory");
  if (!listEl || !state.eventId || state.offline) {
    if (listEl) listEl.textContent = state.offline ? "Video export requires the local Apex Hunter server." : "—";
    return;
  }
  try {
    const data = await apiFetch(`/api/events/${encodeURIComponent(state.eventId)}/exports`);
    const items = data.exports || [];
    if (!items.length) {
      listEl.innerHTML = `<div style="color:var(--ink-muted)">No rendered MP4s yet for this event.</div>`;
      return;
    }
    listEl.innerHTML = items
      .map((it) => {
        const mb = (it.size_bytes / (1024 * 1024)).toFixed(1);
        const dt = it.mtime_iso ? new Date(it.mtime_iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "";
        return `
          <div class="vid-exp-row">
            <span class="vid-exp-name" title="${esc(it.filename)}">${esc(it.filename)}</span>
            <span class="pill">${mb} MB${dt ? ` · ${dt}` : ""}</span>
            <button type="button" class="btn btn-xs btn-accent-soft" data-play-url="${esc(it.url)}" data-dl-url="${esc(it.download_url)}" data-fn="${esc(it.filename)}" data-mb="${mb}">▶ Play</button>
            <a class="btn btn-xs btn-ghost" href="${esc(it.download_url)}" download="${esc(it.filename)}">⬇</a>
          </div>
        `;
      })
      .join("");

    listEl.querySelectorAll("[data-play-url]").forEach((btn) => {
      btn.addEventListener("click", () => {
        showPreview(btn.dataset.playUrl, btn.dataset.dlUrl, btn.dataset.fn, `${btn.dataset.mb} MB`);
      });
    });
  } catch (err) {
    listEl.textContent = `Could not load exports: ${err.message}`;
  }
}

async function startRender() {
  if (state.offline) {
    showToast("MP4 export requires the local Apex Hunter Python server.", "warn");
    return;
  }
  if (!state.eventId) return;

  const runId = document.getElementById("vidExpRunA")?.value;
  if (!runId) {
    showToast("No recorded run available to export.", "warn");
    return;
  }

  const compareRunId = selectedLayout === "compare_ab" ? document.getElementById("vidExpRunB")?.value || null : null;
  if (selectedLayout === "compare_ab" && (!compareRunId || compareRunId === runId)) {
    showToast("Choose a different recorded Run B for A vs B Split-Screen.", "warn");
    return;
  }

  const segId = document.getElementById("vidExpScope")?.value || null;
  const compareSync = document.getElementById("vidExpSync")?.value || "ghost";
  const sideCameras = document.getElementById("vidExpSides")?.value || "auto";
  const units = document.getElementById("vidExpUnits")?.value || "imperial";
  const quality = document.getElementById("vidExpQuality")?.value || "master";
  const defaultFps = quality === "fast_720p" ? 30 : 36;
  const fps = Number(document.getElementById("vidExpFps")?.value || defaultFps);
  const includeMaps = Boolean(document.getElementById("vidExpMaps")?.checked);

  // Sync gate: if exporting a single segment in compare_ab, default sync gate to segment entry (or active sync gate)
  let syncGateM = getSyncAnchor().dist || 0;
  if (segId) {
    const seg = getSegments().find((s) => String(s.id) === String(segId));
    if (seg && Number.isFinite(seg.start_m) && syncGateM < seg.start_m) {
      syncGateM = seg.start_m;
    }
  }

  const btn = document.getElementById("btnStartVidExport");
  const progWrap = document.getElementById("vidExpProgressWrap");
  const progMsg = document.getElementById("vidExpProgMsg");
  const progPct = document.getElementById("vidExpProgPct");
  const progFill = document.getElementById("vidExpProgFill");

  if (activeEs) {
    activeEs.close();
    activeEs = null;
  }
  if (btn) btn.disabled = true;
  if (progWrap) progWrap.hidden = false;
  if (progMsg) progMsg.textContent = "Starting MP4 render…";
  if (progPct) progPct.textContent = "0%";
  if (progFill) progFill.style.width = "0%";

  try {
    const resp = await apiFetch(`/api/events/${encodeURIComponent(state.eventId)}/export-video`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        run_id: runId,
        layout: selectedLayout,
        compare_run_id: compareRunId,
        sync_gate_m: syncGateM,
        compare_sync: compareSync,
        side_cameras: sideCameras,
        units,
        segment_id: segId,
        include_maps: includeMaps,
        quality,
        fps,
      }),
    });
    const jobId = resp.job_id;

    const es = new EventSource(`/api/jobs/${encodeURIComponent(jobId)}/events`);
    activeEs = es;

    es.addEventListener("progress", (ev) => {
      try {
        const d = JSON.parse(ev.data);
        const pct = Math.max(0, Math.min(100, Number(d.progress || 0)));
        if (progMsg) progMsg.textContent = d.message || "Rendering frames…";
        if (progPct) progPct.textContent = `${Math.round(pct)}%`;
        if (progFill) progFill.style.width = `${pct}%`;
      } catch {}
    });

    es.addEventListener("done", (ev) => {
      es.close();
      activeEs = null;
      if (btn) btn.disabled = false;
      let d = {};
      try { d = JSON.parse(ev.data); } catch {}
      const info = d.result || d;
      if (progMsg) progMsg.textContent = d.message || "Render complete!";
      if (progPct) progPct.textContent = "100%";
      if (progFill) progFill.style.width = "100%";
      if (info.output_url && info.filename) {
        const mb = ((info.size_bytes || 0) / (1024 * 1024)).toFixed(1);
        const dim = info.width && info.height ? `${info.width}×${info.height}` : "MP4";
        const fpsLbl = info.fps ? ` · ${info.fps}fps` : "";
        const meta = `${dim}${fpsLbl} · ${(info.duration_s || 0).toFixed(1)}s · ${mb} MB`;
        showPreview(info.output_url, info.download_url, info.filename, meta);
        showToast(`MP4 exported: ${info.filename} (${mb} MB)`, "ok", 4500);
      }
      refreshExportsList();
    });

    es.addEventListener("error", (ev) => {
      es.close();
      activeEs = null;
      if (btn) btn.disabled = false;
      let msg = "MP4 render failed";
      if (ev.data) {
        try {
          const d = JSON.parse(ev.data);
          msg = d.error || d.message || msg;
        } catch {}
      }
      if (progMsg) progMsg.textContent = `Error: ${msg}`;
      showToast(msg, "err", 6000);
    });
  } catch (err) {
    if (btn) btn.disabled = false;
    if (progMsg) progMsg.textContent = `Error: ${err.message}`;
    showToast(`Export MP4 failed: ${err.message}`, "err", 6000);
  }
}

export function openVideoExportModal() {
  if (!modalEl) return;
  if (state.offline) {
    showToast("MP4 rendering requires the local Apex Hunter server.", "warn");
    return;
  }
  if (!state.bundle || !(state.bundle.runs || []).length) {
    showToast("Process an event with runs before exporting MP4 video.", "warn");
    return;
  }
  populateExportOptions();
  modalEl.hidden = false;
  refreshExportsList();
}

export function closeVideoExportModal() {
  if (!modalEl) return;
  modalEl.hidden = true;
  const player = document.getElementById("vidExpPreviewPlayer");
  if (player) {
    try { player.pause(); } catch {}
  }
}

export function initVideoExportModal() {
  modalEl = document.getElementById("videoExportModal");
  if (!modalEl) return;

  document.getElementById("btnExportVideo")?.addEventListener("click", openVideoExportModal);
  document.getElementById("btnCloseVidExp")?.addEventListener("click", closeVideoExportModal);
  modalEl.addEventListener("click", (e) => {
    if (e.target === modalEl) closeVideoExportModal();
  });

  document.querySelectorAll("#vidExpLayouts .layout-card").forEach((btn) => {
    btn.addEventListener("click", () => {
      selectedLayout = btn.dataset.layout || "three_views";
      updateLayoutVisibility();
    });
  });

  document.getElementById("vidExpQuality")?.addEventListener("change", () => {
    syncQualityDefaults({ updateFps: true });
  });

  document.getElementById("btnStartVidExport")?.addEventListener("click", startRender);
  document.getElementById("btnRefreshExports")?.addEventListener("click", refreshExportsList);
}
