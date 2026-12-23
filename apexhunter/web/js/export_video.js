/**
 * Video export dialog. It sends a render request, shows the progress of the job,
 * plays the finished MP4 and lists the exports of the event.
 */
import {
  apiFetch,
  bus,
  esc,
  fmtDist,
  followJob,
  getActiveSegment,
  getSegments,
  getSyncAnchor,
  OPTIMAL_ID,
  runIdOf,
  timingSource,
  showToast,
  state,
} from "./store.js";

let modalEl;
let selectedLayout = "three_views";

function updateRenderLabel() {
  const quality = document.getElementById("vidExpQuality").value;
  const size = { master: "2.9K", high_1080p: "1080p", fast_720p: "720p" }[quality];
  document.getElementById("btnStartVidExport").textContent = `Render ${size} MP4`;
}

/** The station where both cars start together. A section film starts them at its entry when the gate lies before it. */
function syncPoint() {
  const gate = getSyncAnchor();
  const sections = getSegments();
  const index = sections.findIndex((s) => String(s.id) === document.getElementById("vidExpScope").value);
  if (index < 0 || gate.dist >= sections[index].start_m) return gate;
  const { name, start_m } = sections[index];
  return { dist: start_m, label: `S${index + 1} · ${name} (${fmtDist(start_m)})` };
}

function updateLayoutVisibility() {
  const isCompare = selectedLayout === "compare_ab";

  document.querySelectorAll("#vidExpLayouts .layout-card").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.layout === selectedLayout);
  });

  const cmpWrap = document.getElementById("vidExpCompareWrap");
  const syncWrap = document.getElementById("vidExpSyncWrap");
  const sideWrap = document.getElementById("vidExpSideWrap");
  const syncHint = document.getElementById("vidExpSyncHint");

  if (cmpWrap) cmpWrap.hidden = !isCompare;
  if (syncWrap) syncWrap.hidden = !isCompare;
  if (sideWrap) sideWrap.hidden = !["three_views", "four_views"].includes(selectedLayout);
  if (syncHint) {
    syncHint.hidden = !isCompare;
    syncHint.textContent = `Sync Gate: ${syncPoint().label}`;
  }
}

function showRunEvidence() {
  const panel = document.getElementById("vidExpReview");
  const id = document.getElementById("vidExpRunA")?.value;
  const row = state.bundle?.runs?.find(r => runIdOf(r) === id);
  const q = row?.review;
  panel.hidden = !row;
  if (!row) return;
  const parts = [row.label || id];
  if (row.raw_rank) parts.push(`Recorded #${row.raw_rank}`);
  if (Number.isFinite(row.official_time_s)) parts.push(`Official ${row.official_time_s.toFixed(3)} s`);
  if (row.dnf) parts.push("DNF");
  if (row.excluded) parts.push("Excluded");
  if (row.is_partial) parts.push("Partial");
  if (row.cone_penalties) parts.push(`${row.cone_penalties} cones scored`);
  if (q) {
    parts.push(`${timingSource(q.start_source)} → ${timingSource(q.finish_source)}`);
    parts.push(`${q.observed_pct.toFixed(2)}% observed`);
    if (q.gaps.length) parts.push(`Longest gap ${Math.max(...q.gaps.map(g=>g.duration_s)).toFixed(3)} s`);
    if (row.open_cones.length) parts.push(`Check ${row.open_cones.join(", ")} in Next run`);
    if (!state.bundle.review.has_cone_map) parts.push("No verified cone map");
  } else {
    parts.push("Reprocess for camera and timing checks");
  }
  panel.textContent = parts.join("   ·   ");
  panel.classList.toggle("needs-review", !q || row.open_cones.length > 0 || !state.bundle.review.has_cone_map);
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
      const t = r.telemetry_time_s;
      const status = [
        r.raw_rank ? `Recorded #${r.raw_rank}` : r.dnf ? "DNF" : r.excluded ? "Excluded" : r.is_partial ? "Partial" : "Not ranked",
        r.suspected_off_course ? "Check line" : null,
      ].filter(Boolean).join(" · ");
      const lbl = `${r.label || id} · ${status}${Number.isFinite(t) ? ` · ${t.toFixed(3)} s` : ""}`;
      selA.add(new Option(lbl, id));
      selB.add(new Option(lbl, id));
    }
    if (state.runAId && runs.some((r) => runIdOf(r) === state.runAId)) {
      selA.value = state.runAId;
    }
    // Pre-fill Compare Run B (if current Run B is _optimal, pick best clean real run or another real run)
    let defB = state.runBId && state.runBId !== OPTIMAL_ID ? state.runBId : null;
    if (!defB || defB === selA.value) {
      const bestId = state.bundle?.best_clean_run_id;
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
      selScope.add(new Option(`S${idx + 1} · ${s.name} (${fmtDist(s.start_m)}–${fmtDist(s.end_m)})${tag}`, String(s.id)));
    });
    if (activeSeg) selScope.value = String(activeSeg.id);
  }

  // Pre-fill Units & Sync mode from current app state
  const selUnits = document.getElementById("vidExpUnits");
  if (selUnits) selUnits.value = state.units || "imperial";

  const selSync = document.getElementById("vidExpSync");
  if (selSync) selSync.value = state.compareSync === "distance" ? "distance" : "ghost";

  showRunEvidence();
  updateRenderLabel();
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
  const library = document.getElementById("btnOpenLibrary");
  library.hidden = true;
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
    library.href = `/api/events/${encodeURIComponent(state.eventId)}/exports?library=1`;
    library.hidden = false;
    listEl.innerHTML = items
      .map((it) => {
        const mb = (it.size_bytes / (1024 * 1024)).toFixed(1);
        const dt = it.mtime_iso ? new Date(it.mtime_iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "";
        return `
          <div class="vid-exp-row">
            <span class="vid-exp-name" title="${esc(it.filename)}">${esc(it.title)}${it.height ? ` · ${it.height}p${it.fps}` : ""}</span>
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

/** Show the progress of a film while its event is open. The driver can open another event meanwhile. */
function showProgress(event, pct, message, busy) {
  if (state.eventId !== event) return false;
  document.getElementById("btnStartVidExport").disabled = busy;
  document.getElementById("vidExpProgressWrap").hidden = false;
  document.getElementById("vidExpProgMsg").textContent = message;
  document.getElementById("vidExpProgPct").textContent = `${Math.round(pct)}%`;
  document.getElementById("vidExpProgFill").style.width = `${pct}%`;
  return true;
}

function showFailure(event, message) {
  showProgress(event, 0, message, false);
  showToast(`The film was not rendered. ${message}`, "err", 6000);
}

const followed = new Set(); // Job IDs. The driver can come back to an event while its film renders.

function followFilm(event, jobId) {
  if (followed.has(jobId)) return;
  followed.add(jobId);
  followJob(jobId, {
    progress: (d) => showProgress(event, d.progress, d.message, true),
    done: ({ message, result }) => {
      const mb = (result.size_bytes / (1024 * 1024)).toFixed(1);
      showToast(`MP4 exported: ${result.filename} (${mb} MB)`, "ok", 4500);
      if (!showProgress(event, 100, message, false)) return;
      showPreview(result.output_url, result.download_url, result.filename,
        `${result.width}×${result.height} · ${result.fps}fps · ${result.duration_s.toFixed(1)}s · ${mb} MB`);
      refreshExportsList();
    },
    error: (message) => showFailure(event, message),
  });
}

async function startRender() {
  if (state.offline) {
    showToast("MP4 export requires the local Apex Hunter server.", "warn");
    return;
  }
  if (!state.eventId) return;

  const runId = document.getElementById("vidExpRunA")?.value;
  if (!runId) {
    showToast("No recorded run available to export.", "warn");
    return;
  }

  const needsB = selectedLayout === "compare_ab";
  const compareRunId = needsB ? document.getElementById("vidExpRunB")?.value || null : null;
  if (needsB && (!compareRunId || compareRunId === runId)) {
    showToast("Choose a different recorded run for car B.", "warn");
    return;
  }

  const segId = document.getElementById("vidExpScope")?.value || null;
  const compareSync = document.getElementById("vidExpSync")?.value || "ghost";
  const sideCameras = document.getElementById("vidExpSides")?.value || "auto";
  const units = document.getElementById("vidExpUnits")?.value || "imperial";
  const quality = document.getElementById("vidExpQuality")?.value || "master";
  // Without a choice the field stays out of the request and the server picks the rate.
  const fps = Number(document.getElementById("vidExpFps").value) || undefined;
  const includeMaps = Boolean(document.getElementById("vidExpMaps")?.checked);

  const event = state.eventId;
  showProgress(event, 0, "Starting MP4 render…", true);
  let job;
  try {
    job = await apiFetch(`/api/events/${encodeURIComponent(event)}/export-video`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        run_id: runId,
        layout: selectedLayout,
        compare_run_id: compareRunId,
        sync_gate_m: syncPoint().dist,
        compare_sync: compareSync,
        side_cameras: sideCameras,
        units,
        segment_id: segId,
        include_maps: includeMaps,
        quality,
        fps,
      }),
    });
  } catch (err) {
    showFailure(event, err.message);
    return;
  }
  followFilm(event, job.job_id);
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
      selectedLayout = btn.dataset.layout;
      updateLayoutVisibility();
    });
  });

  document.getElementById("vidExpRunA")?.addEventListener("change", showRunEvidence);
  document.getElementById("vidExpScope")?.addEventListener("change", updateLayoutVisibility);
  document.getElementById("vidExpQuality")?.addEventListener("change", updateRenderLabel);

  document.getElementById("btnStartVidExport")?.addEventListener("click", startRender);
  document.getElementById("btnRefreshExports")?.addEventListener("click", refreshExportsList);

  bus.on("event:changed", ({ films }) => {
    closeVideoExportModal(); // Its lists belong to the event before.
    document.getElementById("vidExpProgressWrap").hidden = true;
    document.getElementById("vidExpPreviewWrap").hidden = true;
    document.getElementById("btnStartVidExport").disabled = false;
    for (const { job_id, progress, message } of films) {
      showProgress(state.eventId, progress, message, true);
      followFilm(state.eventId, job_id);
    }
  });
}
