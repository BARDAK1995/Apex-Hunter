/**
 * Paddock View: Event Creation, Streaming MP4/ZIP/Folder Upload,
 * Live SSE Processing Controls, Run Matrix with Inline Official Time / Cones / DNF Editor,
 * CSV Export & Event Diagnostics (Camera Sync, Lens Calibration, Intake Alerts).
 */
import {
  apiFetch,
  bus,
  clamp,
  currentJob,
  esc,
  fmtDist,
  fmtMph,
  fmtNum,
  fmtRoom,
  fmtSigned,
  followProcessing,
  hasLocalClip,
  inDoubt,
  localizeText,
  noRunReason,
  refreshEvents,
  reloadEvent,
  runAdjustedTime,
  runIdOf,
  timingSource,
  selectEvent,
  setRuns,
  setView,
  showToast,
  speedUnit,
  startProcessing,
  state,
} from "./store.js";
import { playSighting } from "./video_deck.js";

/** The log of the event's processing job. While a job runs or waits, the buttons cannot start another one. */
function renderJob() {
  const job = currentJob();
  for (const id of ["btnProcessFull", "btnProcessFast", "btnProcessAnalytics", "btnEmptyProcess"]) {
    document.getElementById(id).disabled = Boolean(job?.running);
  }
  const log = document.getElementById("paddockJobLog");
  log.hidden = !job;
  if (!job) return;
  const lines = job.events.map((e) => `[${e.stage.toUpperCase()} ${Math.round(e.progress)}%] ${e.message}`);
  if (job.error) lines.push(job.error);
  log.replaceChildren(...lines.map((line) => {
    const div = document.createElement("div");
    div.textContent = line;
    return div;
  }));
  log.scrollTop = log.scrollHeight;
}

function formatStageTimingsLine(timings) {
  if (!timings || typeof timings !== "object") return "";
  const parts = [];
  for (const [label, key] of [
    ["Telemetry", "telemetry"],
    ["Vision", "vision"],
    ["Cone-SLAM", "cone_slam"],
    ["Analytics", "analytics"],
  ]) {
    const v = timings[key];
    if (typeof v === "number" && Number.isFinite(v)) {
      parts.push(`${label} <b>${v.toFixed(1)}s</b>`);
    }
  }
  if (typeof timings.total === "number" && Number.isFinite(timings.total)) {
    parts.push(`Total <b>${timings.total.toFixed(1)}s</b>`);
  }
  return parts.join(" · ");
}

/** Upload files one by one into the event that was open when the driver chose them, then process that event. */
async function uploadFiles(eventId, fileList) {
  if (state.offline) {
    showToast("Uploads need the app. This page is a saved report.", "warn");
    return;
  }
  if (!eventId) {
    showToast("Create an event first.", "warn");
    return;
  }
  const files = Array.from(fileList).filter((f) => {
    // A drive that a Mac has used holds hidden copies, such as ._name.mp4 and __MACOSX.
    const parts = (f.webkitRelativePath || f.name).split("/");
    return /\.(mp4|zip)$/i.test(f.name) && !parts.some((p) => p.startsWith(".") || p === "__MACOSX");
  });
  if (!files.length) {
    showToast("There is no MP4 or ZIP file in the selection.", "warn");
    return;
  }

  const queueEl = document.getElementById("uploadQueue");
  queueEl.hidden = false;
  const title = document.createElement("b"); // The list stays when the driver opens another event.
  title.textContent = `Files for ${eventId}`;
  queueEl.replaceChildren(title);
  let saved = 0;
  let encrypted = 0;

  for (const file of files) {
    const row = document.createElement("div");
    row.className = "upload-item mono";
    const sizeMb = (file.size / (1024 * 1024)).toFixed(1);
    row.innerHTML = `<span>${esc(file.name)} (${sizeMb} MB)</span><span class="up-status">Uploading…</span>`;
    queueEl.appendChild(row);
    const stEl = row.querySelector(".up-status");
    try {
      const url = `/api/events/${encodeURIComponent(eventId)}/upload?filename=${encodeURIComponent(file.name)}`;
      const { files: [info] } = await apiFetch(url, { method: "POST", body: file });
      if (info.warning === "encrypted_ttv") {
        encrypted++;
        row.classList.add("warn");
        stEl.textContent = "⚠ Encrypted by Tesla";
      } else {
        saved++;
        stEl.textContent = "✓ Saved";
      }
    } catch (err) {
      row.classList.add("warn");
      stEl.textContent = `✗ ${err.message}`;
    }
  }

  const count = (n) => `${n} ${n === 1 ? "file" : "files"}`;
  if (encrypted) {
    showToast(`${count(encrypted)} in ${eventId} ${encrypted === 1 ? "is" : "are"} encrypted by Tesla, so processing did not start. Decrypt the files first.`, "err", 7000);
  } else if (saved) {
    showToast(`Uploaded ${count(saved)} to ${eventId}.`, "ok");
    if (document.getElementById("chkAutoProcess").checked) await startProcessing(eventId, "full");
  }
  await refreshEvents();
}

function process(mode) {
  if (state.offline) showToast("Processing needs the app. This page is a saved report.", "warn");
  else startProcessing(state.eventId, mode);
}

/**
 * Save an entry of the driver. `run` is a row of the analysis that the driver saw, because a newer one can have other
 * numbers. It resolves when the event shows the entry. The recalculation goes on in the background.
 */
export async function saveEntry(eventId, run, patch) {
  let job;
  try {
    job = await apiFetch(`/api/events/${encodeURIComponent(eventId)}/runs/${encodeURIComponent(run.run_id)}/meta`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...patch, recording_key: run.recording_key }),
    });
  } catch (err) {
    showToast(`${run.label} was not saved. ${err.message}`, "err", 6000);
    return;
  }
  showToast(`Saved. ${run.label}`, "ok", 2200);
  await reloadEvent(eventId);
  followProcessing(eventId, job.job_id, { quiet: true });
}

let tableIsOld = false; // The driver was in the run table when newer data came.

/** Show the runs. A browser saves a changed field when its row goes, so the fields and buttons stay while the driver is in the table. */
function renderRunsMatrix() {
  const tbody = document.getElementById("runsMatrixBody");
  const showAll = document.getElementById("chkShowWarmups").checked;
  const runs = (state.bundle?.runs || []).filter((r) => showAll || (r.activity_type || "race") === "race");
  const fresh = document.createElement("tbody");
  const none = state.bundle?.runs.length
    ? "This event has only warm-ups or partial runs. Tick Show warm-ups / partials to see them."
    : noRunReason() || "No runs detected yet. Upload TeslaCam footage and click Process Event.";
  fresh.innerHTML = runs.map(runRow).join("")
    || `<tr><td colspan="14" style="text-align:center;color:var(--ink-muted);padding:18px">${esc(none)}</td></tr>`;

  tableIsOld = tbody.contains(document.activeElement);
  if (tableIsOld) {
    for (const row of tbody.rows) {
      const update = [...fresh.rows].find((tr) => tr.dataset.recording === row.dataset.recording);
      if (!update) continue;
      row.className = update.className;
      const cells = [...update.cells];
      [...row.cells].forEach((cell, i) => {
        if (!cell.querySelector("input, button")) cell.replaceWith(cells[i]);
      });
    }
    return;
  }

  const { eventId } = state;
  tbody.replaceChildren(...fresh.rows);
  runs.forEach((run, i) => {
    const row = tbody.rows[i];
    row.querySelectorAll("[data-field]").forEach((inp) => {
      inp.addEventListener("change", () => {
        if (!inp.checkValidity()) {
          showToast(`${run.label} was not saved. ${inp.validationMessage}`, "err", 6000);
          return;
        }
        let val = inp.value;
        if (inp.type === "checkbox") val = inp.checked;
        else if (inp.type === "number") val = inp.value === "" ? null : Number(inp.value);
        saveEntry(eventId, run, { [inp.dataset.field]: val });
      });
    });
    row.querySelector("[data-load-a]").addEventListener("click", async () => {
      if (await setRuns(run.id, state.runBId)) setView("cockpit");
    });
    row.querySelector("[data-load-b]").addEventListener("click", async () => {
      if (await setRuns(state.runAId, run.id)) setView("cockpit");
    });
  });
}

function runRow(r) {
  const id = runIdOf(r);
  const isBest = id === state.bundle.best_clean_run_id;
  const adj = runAdjustedTime(r);
  const tel = r.telemetry_time_s ?? r.elapsed_s ?? r.nose_corrected_s;
  const off = r.official_time_s;
  const cones = Number(r.cone_penalties || 0);
  const dnf = Boolean(r.dnf);
  const statusPill = r.excluded
    ? `<span class="pill">Excluded</span>`
    : r.dnf
    ? `<span class="pill pill-loss">DNF</span>`
    : cones > 0
    ? `<span class="pill pill-warn">+${cones * 2}s (${cones}c)</span>`
    : r.is_partial || (r.status && r.status !== "complete")
    ? `<span class="pill">${esc(r.status || "partial")}</span>`
    : inDoubt(r)
    ? `<span class="pill pill-warn">${isBest ? "Best · " : ""}Review</span>`
    : isBest
    ? `<span class="pill pill-gain">BEST</span>`
    : `<span class="pill">Recorded</span>`;

  const rowCls = dnf ? "row-dnf" : isBest && !inDoubt(r) ? "row-best" : "";
  const disabledAttr = state.offline ? "disabled" : "";

  return `
    <tr class="${rowCls}" data-run-id="${esc(id)}" data-recording="${esc(r.recording_key)}">
      <td><b>${esc(r.label || id)}</b></td>
      <td>${statusPill}${r.suspected_off_course ? ` <span class="pill pill-warn">Check line</span>` : ""}</td>
      <td class="mono">${esc((r.clock_str || r.clock || "").slice(-8) || "—")}</td>
      <td class="mono">${fmtNum(tel, 3)} ${r.raw_rank ? `<span class="pill">#${Number(r.raw_rank)}</span>` : ""}</td>
      <td><input class="cell-input" type="number" step="0.001" placeholder="—" value="${Number.isFinite(off) ? off : ""}" data-field="official_time_s" ${disabledAttr}></td>
      <td><input class="cell-input cell-cones" type="number" min="0" max="20" step="1" placeholder="?" value="${r.open_cones.length ? "" : cones}" data-field="cone_penalties" ${disabledAttr}></td>
      <td style="text-align:center"><input type="checkbox" ${dnf ? "checked" : ""} data-field="dnf" ${disabledAttr}></td>
      <td style="text-align:center"><input type="checkbox" ${r.excluded ? "checked" : ""} data-field="excluded" title="Leave this run out of the comparisons" ${disabledAttr}></td>
      <td class="mono"><b>${dnf ? "DNF" : fmtNum(adj, 3)}</b></td>
      <td class="mono">${fmtMph(r.peak_mph, 1)} ${speedUnit()}</td>
      <td class="mono">${fmtNum(r.peak_lat_g, 2)}g</td>
      <td class="mono">${fmtRoom(r.min_clearance_m)}</td>
      <td><input class="cell-input cell-notes" type="text" placeholder="Tire PSI / note…" value="${esc(r.notes || "")}" data-field="notes" ${disabledAttr}></td>
      <td>
        <button class="btn btn-xs btn-accent-soft" data-load-a="${esc(id)}" title="Load as Run A">A</button>
        <button class="btn btn-xs btn-ghost" data-load-b="${esc(id)}" title="Compare as Run B">B</button>
      </td>
    </tr>`;
}

function closePassReview() {
  const player = document.getElementById("passPlayer");
  player.pause();
  player.onloadedmetadata = player.ontimeupdate = player.onerror = null;
  player.removeAttribute("src");
  player.load();
  document.getElementById("passReview").hidden = true;
}

function showPassReview(label, cue) {
  const player = document.getElementById("passPlayer");
  const caption = document.getElementById("passCaption");
  document.getElementById("passReview").hidden = false;
  caption.textContent = `${label} · ${cue.cone_id} · Rear camera at ${cue.pts_s.toFixed(3)} s · ½ speed`;
  playSighting(player, cue, () => { caption.textContent = `Original clip unavailable. ${cue.relpath}`; });
}

function renderEvidence() {
  const b = state.bundle;
  const card = document.getElementById("evidenceCard");
  const rev = b?.review;
  card.hidden = !rev;
  if (!rev) return;

  const summary = [];
  const official = rev.official_check;
  if (Number.isFinite(official.loo_median_abs_s)) {
    summary.push(`${official.count} official times · Median error ${(1000 * official.loo_median_abs_s).toFixed(0)} ms after estimating each offset from the other runs.`);
  } else {
    summary.push(official.count ? `${official.count} official comparisons. Need three to check the offset.` : "No official timing comparison available.");
  }
  if (!rev.clean_finishes) summary.push("No clean run.");
  if (rev.has_cone_map) {
    summary.push(`${rev.slalom_checks} slalom checks, ${rev.unverified_slaloms.length} unverified, ${rev.review_slaloms.length} flagged.`);
    summary.push(`${rev.rear_checks} of ${rev.rear_candidates} close passes reviewed by camera. ${rev.review_passes} flagged. Scoring is manual.`);
  } else {
    summary.push("No verified cone map. Run full processing for clearance checks.");
  }
  document.getElementById("evidenceSummary").textContent = summary.join(" ");
  const links = document.getElementById("passLinks");
  links.replaceChildren();
  const checks = b.calibration?.qa?.rear_review?.runs || {};
  const tbody = document.getElementById("evidenceRows");
  tbody.replaceChildren();
  for (const r of b.runs) {
    const q = r.review;
    const label = r.label || r.id;
    for (const cue of checks[r.id] || []) {
      if (!cue.review) continue;
      const button = document.createElement("button");
      button.className = "btn btn-xs btn-accent-soft";
      button.type = "button";
      const available = hasLocalClip(cue.relpath);
      button.textContent = `${available ? "▶ " : ""}${label} · ${cue.cone_id}`;
      button.disabled = !available;
      button.title = available ? "Review original rear camera at half speed" : "Open the event with its original rear camera clip";
      button.addEventListener("click", () => showPassReview(label, cue));
      links.append(button);
    }
    if (!q) continue;
    const longest = q.gaps.reduce((a, g) => !a || g.duration_s > a.duration_s ? g : a, null);
    const values = [
      label, timingSource(q.start_source), timingSource(q.finish_source),
      `${fmtNum(q.observed_pct, 2)}%`,
      longest ? `${fmtNum(longest.duration_s, 3)} s at ${fmtNum(longest.start_s, 2)} s` : "—",
      q.paired_frames ? `${fmtNum(q.camera_disagreement_median_deg, 2)}° · ${q.paired_frames} pairs` : "—",
      `${q.rear_checks}` + (q.review_cones.length ? ` · ${q.review_cones.join(", ")}` : ""),
      q.unusable_splits.map(s => s.replace("seg_", "S")).join(", ") || "—",
    ];
    const tr = tbody.insertRow();
    for (const v of values) tr.insertCell().textContent = v;
  }
}

function renderDiagnostics() {
  const content = document.getElementById("diagContent");
  const badge = document.getElementById("diagIssuesBadge");
  if (!content) return;
  const b = state.bundle;
  if (!b) {
    content.innerHTML = "";
    return;
  }

  const issues = [...(b.issues || []), ...(b.last_run_timings?.warnings || [])];
  if (badge) {
    badge.textContent = `${issues.length} alert${issues.length === 1 ? "" : "s"}`;
    badge.className = `pill mono ${issues.length ? "pill-warn" : "pill-gain"}`;
  }

  const sync = b.camera_sync || {};
  const syncHtml = Object.keys(sync).length
    ? Object.entries(sync)
        .map(([cam, s]) => `${cam}: seqΔ=${s.seq_offset ?? 0}, ptsΔ=${fmtNum(s.pts_offset_s, 3)}s (conf ${fmtNum(s.confidence, 2)})`)
        .join("<br>")
    : "No multi-cam sync table reported.";

  const cal = b.calibration || {};
  const calQa = cal.qa || {};
  const calHtml = Object.keys(cal).length
    ? `Cones mapped: ${(b.cones || []).length}<br>` +
      Object.entries(calQa)
        .filter(([, v]) => typeof v === "number" || typeof v === "string")
        .map(([k, v]) => {
          if (k.endsWith("_m")) return `${esc(k.slice(0, -2).replaceAll("_", " "))} · ${fmtDist(v, 3)}`;
          return `${esc(k.replaceAll("_", " "))} · ${typeof v === "number" ? fmtNum(v, Number.isInteger(v) ? 0 : 3) : esc(v)}`;
        })
        .join("<br>")
    : "Vision cone calibration not run yet.";

  const slam = b.cone_slam_qa || b.cone_slam || null;
  const slamActive = Boolean(
    slam &&
    typeof slam === "object" &&
    slam.applied !== false &&
    slam.enabled !== false &&
    slam.skipped !== true &&
    (!slam.status || ["locked", "ok", "applied"].includes(String(slam.status).toLowerCase()))
  );
  let slamHtml = `<span style="color:var(--ink-muted)">GPS and IMU only. Process the full event to align the runs with the cones.</span>`;
  if (slamActive) {
    const pick = (keys) => {
      for (const k of keys) {
        if (typeof slam[k] === "number" && Number.isFinite(slam[k])) return slam[k];
      }
      return null;
    };
    const sc0 = pick(["cone_scatter_before_m", "scatter_before_m", "median_scatter_before_m"]);
    const sc1 = pick(["cone_scatter_after_m", "scatter_after_m", "median_scatter_after_m"]);
    const ho0 = pick(["heldout_reproj_before_m", "heldout_residual_before_m", "held_out_residual_before_m"]);
    const ho1 = pick(["heldout_reproj_after_m", "heldout_residual_after_m", "held_out_residual_after_m"]);
    const side0 = pick(["heldout_side_lat_before_m"]);
    const side1 = pick(["heldout_side_lat_after_m"]);
    const rms = pick(["pose_shift_rms_m", "rms_pose_shift_m", "rms_shift_m"]);
    const maxS = pick(["pose_shift_max_m", "max_pose_shift_m", "max_shift_m"]);
    const step = pick(["max_kinematic_step_err_m", "max_step_err_m", "kinematic_step_max_m"]);
    const runsN = pick(["runs_optimized", "runs_refined", "n_runs_refined", "num_runs"]);
    const conesN = pick(["cones_active", "multi_run_cones", "cones_total"]);
    const obsN = pick(["observations_total", "observations_used", "n_observations"]);

    const lines = [`<span class="pill pill-gain mono" style="margin-bottom:4px;display:inline-block">Cone-SLAM Locked</span>`];
    const movement = (label, a, b) => {
      if (a == null || b == null) return;
      lines.push(`${label} <b>${fmtDist(a, 3)} → ${fmtDist(b, 3)}</b>`);
    };
    movement("Cone scatter", sc0, sc1);
    movement("Held-out median", ho0, ho1);
    movement("Held-out 90th percentile", slam.heldout_reproj_p90_before_m, slam.heldout_reproj_p90_after_m);
    movement("Held-out side median", side0, side1);
    if (ho1 != null) lines.push("Checks use held-out observations with shared camera calibration and cone IDs.");
    if (rms != null || maxS != null) {
      lines.push(`Drift corrected: ${rms != null ? `${fmtDist(rms, 2)} RMS` : ""}${rms != null && maxS != null ? " / " : ""}${maxS != null ? `${fmtDist(maxS, 2)} max` : ""}`);
    }
    if (step != null) lines.push(`Max kinematic step err: ${fmtDist(step, 4)}`);
    if (runsN != null || obsN != null || conesN != null) {
      const bits = [];
      if (runsN != null) bits.push(`${Math.round(runsN)} runs`);
      if (conesN != null) bits.push(`${Math.round(conesN)} cones`);
      if (obsN != null) bits.push(`${Math.round(obsN)} obs`);
      lines.push(`Locked: ${bits.join(" · ")}`);
    }
    if (slam.finish_gate_snapped && Array.isArray(slam.finish_gate_cones) && slam.finish_gate_cones.length) {
      lines.push(`Finish gate snapped: <b>${esc(slam.finish_gate_cones.join(" / "))}</b>`);
    }
    if (lines.length === 1) {
      for (const [k, v] of Object.entries(slam)) {
        if (typeof v === "number" || typeof v === "string" || typeof v === "boolean") {
          lines.push(`${esc(k)}: ${typeof v === "number" ? v.toFixed(3) : esc(v)}`);
        }
      }
    }
    slamHtml = lines.join("<br>");
  }

  const issuesHtml = issues.length
    ? issues
        .map((it) => {
          const msg = typeof it === "string" ? it : `${it.code ? `[${it.code}] ` : ""}${it.relpath ? it.relpath + ": " : ""}${localizeText(it.message)}`;
          return `<div class="val-warn">• ${esc(msg)}</div>`;
        })
        .join("")
    : `<span class="val-gain">All intake &amp; telemetry checks clean.</span>`;

  const lastTimings = b.last_run_timings || null;
  const timingsLine = formatStageTimingsLine(lastTimings?.stage_timings_s);
  const timingsHtml = timingsLine
    ? `${timingsLine}${lastTimings?.mode ? `<br><span style="color:var(--ink-muted)">Mode: ${esc(lastTimings.mode)}</span>` : ""}`
    : `<span style="color:var(--ink-muted)">No recorded pipeline timing run yet.</span>`;

  content.innerHTML = `
    <div class="diag-box"><h4>Cross-Camera Sync</h4>${syncHtml}</div>
    <div class="diag-box"><h4>Vision &amp; Cone Calibration</h4>${calHtml}</div>
    <div class="diag-box"><h4>Cone-SLAM Pose Lock</h4>${slamHtml}</div>
    <div class="diag-box"><h4>Last Run Stage Timings</h4>${timingsHtml}</div>
    <div class="diag-box"><h4>Intake &amp; Pipeline Alerts</h4>${issuesHtml}</div>
  `;
}

function exportRunsCsv() {
  const runs = state.bundle?.runs || [];
  if (!runs.length) return;
  const cols = ["run_id", "label", "activity_type", "status", "raw_rank", "telemetry_time_s", "official_time_s", "official_source", "recording_key", "eligible", "excluded", "start_source", "finish_source", "observed_pct", "max_gap_s", "paired_frames", "camera_disagreement_median_deg", "review_cones", "unusable_splits", "cone_penalties", "dnf", "peak_mph", "peak_lat_g", "peak_brake_g", "min_clearance_m", "notes"];
  const lines = [cols.join(",")];
  for (const r of runs) {
    lines.push(
      cols
        .map((k) => {
          const v = k === "run_id" ? runIdOf(r)
            : k === "max_gap_s" && r.review ? Math.max(0, ...r.review.gaps.map(g => g.duration_s))
            : r[k] ?? r.review?.[k];
          const s = v == null ? "" : String(v);
          return /[,"\r\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
        })
        .join(",")
    );
  }
  const url = URL.createObjectURL(new Blob([lines.join("\n")], { type: "text/csv" }));
  const a = document.createElement("a");
  a.href = url;
  a.download = `${state.eventId || "event"}-runs.csv`;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/** All files under a dropped entry. readEntries returns a folder in batches of at most 100. */
async function filesUnder(entry) {
  if (entry.isFile) return [await new Promise((resolve, reject) => entry.file(resolve, reject))];
  const reader = entry.createReader();
  const files = [];
  for (;;) {
    const batch = await new Promise((resolve, reject) => reader.readEntries(resolve, reject));
    if (!batch.length) return files;
    for (const child of batch) files.push(...(await filesUnder(child)));
  }
}

function bindDropZone(zoneEl) {
  if (!zoneEl) return;
  zoneEl.addEventListener("dragover", (e) => {
    e.preventDefault();
    zoneEl.classList.add("dragover");
  });
  zoneEl.addEventListener("dragleave", () => zoneEl.classList.remove("dragover"));
  zoneEl.addEventListener("drop", async (e) => {
    e.preventDefault();
    zoneEl.classList.remove("dragover");
    // The browser clears the item list as soon as this handler waits. The driver can also open another event by then.
    const { eventId } = state;
    const entries = Array.from(e.dataTransfer.items, (item) => item.webkitGetAsEntry()).filter(Boolean);
    try {
      uploadFiles(eventId, (await Promise.all(entries.map(filesUnder))).flat());
    } catch (err) {
      showToast(`Could not read the dropped files. ${err.message}`, "err");
    }
  });
}

// ---------- Session Health · Tire Grip, Response & EV Power Trends ----------
const KW_TO_HP = 1.34102209;
const trendSeries = { grip: true, bite: true, power: true, lap: false };
let trendCanvas = null;
let trendCtx = null;
let trendRaf = 0;
let trendHoverIdx = -1;
let trendHitPts = []; // [{ idx, run, x, yGrip, yBite, yPower, yLap }]

function cssToken(name) {
  return getComputedStyle(document.body).getPropertyValue(name).trim() || "#94a3b8";
}

function fmtCooldown(minVal) {
  if (!Number.isFinite(minVal) || minVal < 0.5) return "";
  if (minVal >= 90) {
    const h = Math.floor(minVal / 60);
    const m = Math.round(minVal % 60);
    return m > 0 ? `${h}h ${String(m).padStart(2, "0")}m` : `${h}h`;
  }
  return `${Math.round(minVal)}m`;
}

function fmtPowerVal(kw, wkg) {
  if (!Number.isFinite(kw)) return "—";
  if (state.units === "metric") {
    return `${kw.toFixed(0)} kW${Number.isFinite(wkg) ? ` (${wkg.toFixed(0)} W/kg)` : ""}`;
  }
  return `${(kw * KW_TO_HP).toFixed(0)} hp (${kw.toFixed(0)} kW)`;
}

function loadStateMeta(st) {
  const map = {
    peak: { label: "PEAK LOAD", cls: "pill-gain" },
    above: { label: "AT OR ABOVE 100", cls: "" },
    below: { label: "BELOW 100", cls: "" },
    drop: { label: "LOAD DROP", cls: "pill-loss" },
    baseline: { label: "BASELINE", cls: "" },
    slow: { label: "SLOWER PACE", cls: "" },
    incomplete: { label: "CHECK COVERAGE", cls: "pill-warn" },
  };
  return map[st] || { label: "UNRATED", cls: "" };
}

function outsideBaseline(r) {
  return r.is_sight_lap || r.off_course || r.load_state === "unrated";
}

async function selectTrendRunAsA(runId) {
  if (!runId || !await setRuns(runId, state.runBId)) return;
  const stRuns = state.bundle?.session_trends?.runs || [];
  const rec = stRuns.find((r) => r.run_id === runId);
  showToast(`Loaded ${rec?.label || runId} as Run A`, "ok", 2200);
}

function renderSessionTrendsHeaderAndAlerts() {
  const st = state.bundle?.session_trends || null;
  const peakBadge = document.getElementById("trendsPeakBadge");
  const summaryEl = document.getElementById("trendsHeatSummary");
  const alertsEl = document.getElementById("sessionTrendsAlerts");
  const pwrBtn = document.getElementById("btnTrendPower");

  if (pwrBtn) {
    pwrBtn.textContent = state.units === "metric" ? "Est. power (72–95 km/h)" : "Est. power (45–59 mph)";
  }

  if (!st || !Array.isArray(st.runs) || !st.runs.length) {
    if (peakBadge) peakBadge.hidden = true;
    if (summaryEl) {
      summaryEl.textContent = "Compare observed loads, steering response and estimated wheel power across heats.";
    }
    if (alertsEl) alertsEl.innerHTML = "";
    return;
  }

  if (peakBadge) {
    if (st.peak_grip_label && Number.isFinite(st.peak_grip_index) && st.baseline?.run_ids?.length > 1) {
      peakBadge.hidden = false;
      peakBadge.textContent = `Highest load · ${st.peak_grip_label} (${st.peak_grip_index.toFixed(1)})`;
    } else {
      peakBadge.hidden = true;
    }
  }

  if (summaryEl) {
    const hc = st.heat_comparison;
    if (hc && Number.isFinite(hc.early_heat) && Number.isFinite(hc.late_heat)) {
      const pwrLbl = state.units === "metric" ? "Est. power 72–95 km/h" : "Est. power 45–59 mph";
      const parts = [];
      if (Number.isFinite(hc.grip_delta_pct)) parts.push(`Load ${fmtSigned(hc.grip_delta_pct, 1, "%")}`);
      if (Number.isFinite(hc.bite_delta_pct)) parts.push(`Response ${fmtSigned(hc.bite_delta_pct, 1, "%")}`);
      if (Number.isFinite(hc.push_delta_deg)) parts.push(`Steering excess ${fmtSigned(hc.push_delta_deg, 1, "°")}`);
      if (Number.isFinite(hc.hi_power_delta_pct)) parts.push(`${pwrLbl} ${fmtSigned(hc.hi_power_delta_pct, 1, "%")}`);
      summaryEl.textContent = `Heat ${hc.late_heat} vs Heat ${hc.early_heat} · ${parts.join(" · ")}`;
    } else {
      summaryEl.textContent = `${st.runs.length} run${st.runs.length === 1 ? "" : "s"} tracked · ${st.baseline ? `${st.baseline.run_ids.length} in baseline · 100 uses component medians` : 'Select a run to inspect it'}`;
    }
  }

  if (alertsEl) {
    const iconMap = { peak: "★", bite: "↗", fade: "⚠", power: "⚡", info: "●" };
    const alerts = Array.isArray(st.alerts) ? st.alerts : [];
    alertsEl.innerHTML = alerts
      .map((a) => {
        const typ = String(a.type || "info").toLowerCase();
        const icon = iconMap[typ] || "●";
        const ridAttr = a.run_id ? ` data-trend-run="${esc(a.run_id)}"` : "";
        const clickCls = a.run_id ? " clickable" : "";
        const titleTxt = localizeText(a.title || "");
        const detailTxt = localizeText(a.detail || "");
        return `
          <div class="trend-alert type-${esc(typ)}${clickCls}"${ridAttr} title="${a.run_id ? "Click to load this run as Run A" : ""}">
            <span class="ta-icon">${icon}</span>
            <span><span class="ta-title">${esc(titleTxt)}</span>${detailTxt ? ` <span class="ta-detail">${esc(detailTxt)}</span>` : ""}</span>
          </div>
        `;
      })
      .join("");
    alertsEl.querySelectorAll("[data-trend-run]").forEach((chip) => {
      chip.addEventListener("click", () => selectTrendRunAsA(chip.dataset.trendRun));
    });
  }
}

function drawStar(ctx, cx, cy, outerR, innerR, color) {
  ctx.save();
  ctx.fillStyle = color;
  ctx.beginPath();
  for (let i = 0; i < 10; i++) {
    const r = i % 2 === 0 ? outerR : innerR;
    const a = -Math.PI / 2 + (i * Math.PI) / 5;
    const x = cx + Math.cos(a) * r;
    const y = cy + Math.sin(a) * r;
    if (i === 0) ctx.moveTo(x, y);
    else ctx.lineTo(x, y);
  }
  ctx.closePath();
  ctx.fill();
  ctx.restore();
}

function computeSeriesDomain(values, { includeVal = null, minSpan = 1, padFrac = 0.2 } = {}) {
  const finite = values.filter((v) => typeof v === "number" && Number.isFinite(v));
  if (!finite.length) return [0, 1];
  let lo = Math.min(...finite);
  let hi = Math.max(...finite);
  if (includeVal != null && Number.isFinite(includeVal)) {
    lo = Math.min(lo, includeVal);
    hi = Math.max(hi, includeVal);
  }
  let span = hi - lo;
  if (span < minSpan) {
    const mid = (lo + hi) / 2;
    lo = mid - minSpan / 2;
    hi = mid + minSpan / 2;
    span = minSpan;
  }
  return [lo - span * padFrac, hi + span * padFrac];
}

function drawSessionTrends() {
  trendRaf = 0;
  if (!trendCanvas || !trendCtx) return;
  const W = trendCanvas.clientWidth;
  const H = trendCanvas.clientHeight;
  if (W < 30 || H < 30) return;

  const dpr = window.devicePixelRatio || 1;
  if (trendCanvas.width !== Math.round(W * dpr) || trendCanvas.height !== Math.round(H * dpr)) {
    trendCanvas.width = Math.round(W * dpr);
    trendCanvas.height = Math.round(H * dpr);
  }
  const ctx = trendCtx;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

  const bg = cssToken("--canvas-bg");
  const gridCol = cssToken("--grid-line");
  const gridStrong = cssToken("--grid-strong");
  const ink = cssToken("--ink");
  const inkDim = cssToken("--ink-dim");
  const inkMuted = cssToken("--ink-muted");
  const colGrip = cssToken("--gain");
  const colBite = cssToken("--run-b");
  const colPower = cssToken("--run-a");
  const colLap = cssToken("--optimal");
  const colLoss = cssToken("--loss");
  const isDark = state.theme !== "light";

  ctx.fillStyle = bg;
  ctx.fillRect(0, 0, W, H);
  trendHitPts = [];

  const st = state.bundle?.session_trends || null;
  const runs = Array.isArray(st?.runs) ? st.runs : [];

  if (!runs.length) {
    ctx.fillStyle = inkMuted;
    ctx.font = "600 12px Consolas, monospace";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText("Process a run to see its load and power.", W / 2, H / 2);
    return;
  }

  // Graceful single-run Heat 1 baseline summary on canvas
  if (runs.length === 1) {
    const r = runs[0];
    const cards = [
      { label: "LOAD INDEX", val: Number.isFinite(r.grip_index) ? r.grip_index.toFixed(1) : "—", sub: `Comb P98 ${fmtNum(r.comb_p98_g, 2)}g`, col: colGrip },
      { label: "RESPONSE", val: Number.isFinite(r.front_bite) ? r.front_bite.toFixed(2) : "—", sub: `Excess P90 ${fmtNum(r.push_p90_deg, 1)}°`, col: colBite },
      { label: "0.8 s LAT / BRAKE", val: `${fmtNum(r.lat_08s_top3_g, 2)}g`, sub: `Brake 0.5s ${fmtNum(r.brake_05s_g, 2)}g`, col: colLap },
      { label: state.units === "metric" ? "EST. 72–95 KM/H" : "EST. 45–59 MPH", val: fmtPowerVal(r.wot_power_hi_kw, r.wot_power_hi_wkg), sub: `Exit WOT ${fmtNum(r.exit_wot_g, 2)}g`, col: colPower },
    ];
    const gap = 12;
    const padX = 18;
    const cols = W < 640 ? 2 : 4;
    const rows = cards.length / cols;
    const cardW = (W - padX * 2 - gap * (cols - 1)) / cols;
    const cardH = Math.min(126, (H - 96 - gap * (rows - 1)) / rows);

    ctx.fillStyle = ink;
    ctx.font = "700 12px Consolas, monospace";
    ctx.textAlign = "left";
    ctx.textBaseline = "middle";
    ctx.fillText(`${r.label || r.run_id} · Heat 1 Baseline (${r.clock || "—"})`, padX, 24);

    cards.forEach((c, idx) => {
      const x = padX + (idx % cols) * (cardW + gap);
      const cardY = 46 + Math.floor(idx / cols) * (cardH + gap);
      ctx.fillStyle = isDark ? "rgba(24, 35, 48, 0.85)" : "rgba(255, 255, 255, 0.92)";
      ctx.strokeStyle = gridStrong;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.roundRect(x, cardY, cardW, cardH, 7);
      ctx.fill();
      ctx.stroke();

      ctx.fillStyle = c.col;
      ctx.fillRect(x, cardY + 6, 3, cardH - 12);

      ctx.fillStyle = inkMuted;
      ctx.font = "700 12px Consolas, monospace";
      ctx.fillText(c.label, x + 12, cardY + 16);

      ctx.fillStyle = ink;
      ctx.font = "700 20px Consolas, monospace";
      ctx.fillText(c.val, x + 12, cardY + cardH * 0.54);

      ctx.fillStyle = inkDim;
      ctx.font = "600 12px Consolas, monospace";
      ctx.fillText(c.sub, x + 12, cardY + cardH - 14);
    });

    ctx.fillStyle = inkMuted;
    ctx.font = "600 12px Consolas, monospace";
    ctx.textAlign = "center";
    ctx.fillText("Add a second run to compare.", W / 2, H - 20);
    trendHitPts.push({ idx: 0, run: r, x: W / 2, yGrip: H / 2 });
    return;
  }

  // Multi-run Interactive Trend Chart
  const padL = 50;
  const padR = 54;
  const padT = 34;
  const padB = 46;
  const plotW = Math.max(80, W - padL - padR);
  const plotH = Math.max(60, H - padT - padB);
  const n = runs.length;

  const edgePad = Math.min(44, plotW / (n * 2.2));
  const xAt = (i) => (n === 1 ? padL + plotW / 2 : padL + edgePad + (i / (n - 1)) * Math.max(10, plotW - 2 * edgePad));

  const cleanRuns = runs.filter((r) => !outsideBaseline(r));
  const domainSrc = cleanRuns.length >= 2 ? cleanRuns : runs;

  // Domains for each series (anchor scale to clean non-sight-lap runs so a slow sight lap never flattens the chart)
  const gripDom = computeSeriesDomain(
    runs.map((r) => r.grip_index),
    { includeVal: 100, minSpan: 6, padFrac: 0.22 }
  );
  const biteCleanVals = domainSrc.map((r) => r.front_bite).filter(Number.isFinite);
  const biteDom = computeSeriesDomain(
    biteCleanVals.length >= 2 ? biteCleanVals : runs.map((r) => r.front_bite),
    { minSpan: 0.14, padFrac: 0.24 }
  );
  const pwrRaw = (r) => r.wot_power_hi_kw;
  const pwrCleanVals = domainSrc.map(pwrRaw).filter(Number.isFinite);
  const powerDom = computeSeriesDomain(
    pwrCleanVals.length >= 2 ? pwrCleanVals : runs.map(pwrRaw),
    { minSpan: 16, padFrac: 0.24 }
  );
  const lapRaw = (r) => r.telemetry_time_s;
  const lapCleanVals = domainSrc.map(lapRaw).filter(Number.isFinite);
  const lapDom = computeSeriesDomain(
    lapCleanVals.length >= 2 ? lapCleanVals : runs.map(lapRaw),
    { minSpan: 1.5, padFrac: 0.22 }
  );

  const yMap = (val, dom, invert = false) => {
    if (!Number.isFinite(val)) return null;
    const f = clamp((val - dom[0]) / Math.max(1e-6, dom[1] - dom[0]), -0.05, 1.05);
    return invert ? padT + f * plotH : padT + (1 - f) * plotH;
  };

  // 1. Subtle horizontal gridlines + Left Y-axis ticks (Load Index)
  const y100 = trendSeries.grip ? yMap(100, gripDom) : null;
  const show100 = y100 != null && y100 >= padT && y100 <= padT + plotH;
  ctx.save();
  ctx.font = "600 12px Consolas, monospace";
  ctx.textBaseline = "middle";
  const tickCount = 4;
  for (let t = 0; t <= tickCount; t++) {
    const frac = t / tickCount;
    const y = padT + frac * plotH;
    ctx.strokeStyle = gridCol;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(padL, y);
    ctx.lineTo(W - padR, y);
    ctx.stroke();

    if (trendSeries.grip && (!show100 || Math.abs(y - y100) >= 14)) {
      const val = gripDom[1] - frac * (gripDom[1] - gripDom[0]);
      ctx.fillStyle = inkMuted;
      ctx.textAlign = "right";
      ctx.fillText(val.toFixed(0), padL - 7, y);
    }
    // Right axis: Response when active, else EV Power
    ctx.textAlign = "left";
    if (trendSeries.bite) {
      const bVal = biteDom[1] - frac * (biteDom[1] - biteDom[0]);
      ctx.fillStyle = colBite;
      ctx.globalAlpha = 0.85;
      ctx.fillText(bVal.toFixed(2), W - padR + 7, y);
      ctx.globalAlpha = 1;
    } else if (trendSeries.power) {
      const pKw = powerDom[1] - frac * (powerDom[1] - powerDom[0]);
      const pTxt = state.units === "metric" ? `${Math.round(pKw)}kW` : `${Math.round(pKw * KW_TO_HP)}hp`;
      ctx.fillStyle = colPower;
      ctx.globalAlpha = 0.85;
      ctx.fillText(pTxt, W - padR + 7, y);
      ctx.globalAlpha = 1;
    }
  }

  // Axis captions
  ctx.fillStyle = trendSeries.grip ? colGrip : inkMuted;
  ctx.font = "700 12px Consolas, monospace";
  ctx.textAlign = "left";
  ctx.fillText("LOAD", 6, padT - 12);
  ctx.textAlign = "right";
  if (trendSeries.bite) {
    ctx.fillStyle = colBite;
    ctx.fillText("RESPONSE", W - 6, padT - 12);
  } else if (trendSeries.power) {
    ctx.fillStyle = colPower;
    ctx.fillText(state.units === "metric" ? "kW" : "HP", W - 6, padT - 12);
  }

  // Dashed 100 Load Index median baseline
  if (show100) {
    ctx.strokeStyle = isDark ? "rgba(16, 185, 129, 0.42)" : "rgba(4, 120, 87, 0.36)";
    ctx.lineWidth = 1.2;
    ctx.setLineDash([5, 4]);
    ctx.beginPath();
    ctx.moveTo(padL, y100);
    ctx.lineTo(W - padR, y100);
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.fillStyle = colGrip;
    ctx.font = "700 12px Consolas, monospace";
    ctx.textAlign = "right";
    ctx.fillText("100", padL - 7, y100);
  }
  ctx.restore();

  // 2. Heat-Break Vertical Dividers & Heat Labels
  const heatBreakMin = Number.isFinite(st.heat_break_min) ? st.heat_break_min : 40;
  const heatRanges = [];
  let curHeat = runs[0].heat ?? 1;
  let curStart = 0;
  for (let i = 1; i < n; i++) {
    const r = runs[i];
    const isBreak = (r.heat != null && r.heat !== curHeat) || (Number.isFinite(r.cooldown_min) && r.cooldown_min >= heatBreakMin);
    if (isBreak) {
      heatRanges.push({ heat: curHeat, start: curStart, end: i - 1 });
      const midX = (xAt(i - 1) + xAt(i)) / 2;
      ctx.save();
      ctx.fillStyle = isDark ? "rgba(148, 178, 204, 0.06)" : "rgba(15, 23, 42, 0.05)";
      ctx.fillRect(midX - 9, padT, 18, plotH);
      ctx.strokeStyle = gridStrong;
      ctx.lineWidth = 1.2;
      ctx.setLineDash([4, 4]);
      ctx.beginPath();
      ctx.moveTo(midX, padT);
      ctx.lineTo(midX, padT + plotH);
      ctx.stroke();
      ctx.setLineDash([]);

      const pause = fmtCooldown(r.cooldown_min);
      const brkTxt = W < 560 && pause ? pause : `${pause || "Heat"} break`;
      ctx.font = "700 12px Consolas, monospace";
      const bw = ctx.measureText(brkTxt).width + 10;
      const bx = clamp(midX - bw / 2, padL + 4, W - padR - bw - 4);
      ctx.fillStyle = isDark ? "rgba(19, 28, 38, 0.92)" : "rgba(255, 255, 255, 0.94)";
      ctx.strokeStyle = gridStrong;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.roundRect(bx, padT + 4, bw, 18, 4);
      ctx.fill();
      ctx.stroke();
      ctx.fillStyle = inkDim;
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(brkTxt, bx + bw / 2, padT + 13.5);
      ctx.restore();

      curHeat = r.heat ?? curHeat + 1;
      curStart = i;
    }
  }
  heatRanges.push({ heat: curHeat, start: curStart, end: n - 1 });

  if (heatRanges.length >= 2) {
    ctx.save();
    ctx.font = "700 12px Consolas, monospace";
    ctx.fillStyle = inkMuted;
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    for (const hr of heatRanges) {
      const cx = (xAt(hr.start) + xAt(hr.end)) / 2;
      ctx.fillText(`HEAT ${hr.heat}`, cx, padT + 12);
    }
    ctx.restore();
  }

  // 3. Precompute all run coordinates
  for (let i = 0; i < n; i++) {
    const r = runs[i];
    trendHitPts.push({
      idx: i,
      run: r,
      x: xAt(i),
      yGrip: yMap(r.grip_index, gripDom),
      yBite: yMap(r.front_bite, biteDom),
      yPower: yMap(pwrRaw(r), powerDom),
      yLap: yMap(lapRaw(r), lapDom, true),
    });
  }

  // Hover vertical highlight
  if (trendHoverIdx >= 0 && trendHoverIdx < trendHitPts.length) {
    const hx = trendHitPts[trendHoverIdx].x;
    ctx.save();
    ctx.strokeStyle = isDark ? "rgba(238, 244, 248, 0.28)" : "rgba(12, 23, 34, 0.22)";
    ctx.lineWidth = 1.5;
    ctx.beginPath();
    ctx.moveTo(hx, padT);
    ctx.lineTo(hx, padT + plotH);
    ctx.stroke();
    ctx.restore();
  }

  // Helper to draw a polyline cleanly across runs (dashed bridge into sight_lap/off_course)
  const drawSeriesLine = (yKey, color, width, dash = []) => {
    const valid = trendHitPts.filter((p) => p[yKey] != null);
    if (valid.length < 2) return;
    ctx.save();
    ctx.strokeStyle = color;
    ctx.lineWidth = width;
    ctx.lineJoin = "round";
    ctx.lineCap = "round";
    for (let i = 1; i < valid.length; i++) {
      const p0 = valid[i - 1];
      const p1 = valid[i];
      const mutedSeg = outsideBaseline(p0.run) || outsideBaseline(p1.run);
      const acrossHeat = p1.run.heat != null && p0.run.heat != null && p1.run.heat !== p0.run.heat;
      ctx.setLineDash(mutedSeg || acrossHeat ? [4, 4] : dash);
      ctx.globalAlpha = mutedSeg ? 0.45 : acrossHeat ? 0.65 : 0.95;
      ctx.beginPath();
      ctx.moveTo(p0.x, p0[yKey]);
      ctx.lineTo(p1.x, p1[yKey]);
      ctx.stroke();
    }
    ctx.restore();
  };

  // 4. Draw Active Series
  // 4a. Subtle Grip area fill
  if (trendSeries.grip) {
    const gPts = trendHitPts.filter((p) => p.yGrip != null);
    if (gPts.length >= 2) {
      ctx.save();
      const grad = ctx.createLinearGradient(0, padT, 0, padT + plotH);
      grad.addColorStop(0, isDark ? "rgba(16, 185, 129, 0.16)" : "rgba(4, 120, 87, 0.14)");
      grad.addColorStop(1, "rgba(16, 185, 129, 0.0)");
      ctx.fillStyle = grad;
      ctx.beginPath();
      ctx.moveTo(gPts[0].x, padT + plotH);
      for (const p of gPts) ctx.lineTo(p.x, p.yGrip);
      ctx.lineTo(gPts[gPts.length - 1].x, padT + plotH);
      ctx.closePath();
      ctx.fill();
      ctx.restore();
    }
  }

  if (trendSeries.lap) drawSeriesLine("yLap", colLap, 1.8, [5, 3]);
  if (trendSeries.power) drawSeriesLine("yPower", colPower, 2.0);
  if (trendSeries.bite) drawSeriesLine("yBite", colBite, 2.0);
  if (trendSeries.grip) drawSeriesLine("yGrip", colGrip, 2.6);

  // 5. Markers for each run
  for (const p of trendHitPts) {
    const r = p.run;
    const isHov = p.idx === trendHoverIdx;
    const isA = r.run_id === state.runAId;
    const isB = r.run_id === state.runBId;
    const isPeak = r.run_id === st.peak_grip_run_id || r.load_state === "peak";
    const isFade = r.load_state === "drop";
    const isMuted = outsideBaseline(r);

    // Lap Time circle
    if (trendSeries.lap && p.yLap != null) {
      ctx.save();
      ctx.fillStyle = isMuted ? bg : colLap;
      ctx.strokeStyle = colLap;
      ctx.lineWidth = 1.6;
      ctx.beginPath();
      ctx.arc(p.x, p.yLap, isHov ? 4.8 : 3.4, 0, Math.PI * 2);
      ctx.fill();
      ctx.stroke();
      ctx.restore();
    }

    // EV Power square
    if (trendSeries.power && p.yPower != null) {
      const sz = isHov ? 8.5 : 6.4;
      ctx.save();
      ctx.fillStyle = isMuted ? bg : colPower;
      ctx.strokeStyle = colPower;
      ctx.lineWidth = 1.6;
      ctx.fillRect(p.x - sz / 2, p.yPower - sz / 2, sz, sz);
      ctx.strokeRect(p.x - sz / 2, p.yPower - sz / 2, sz, sz);
      ctx.restore();
    }

    // Response diamond
    if (trendSeries.bite && p.yBite != null) {
      const d = isHov ? 5.6 : 4.2;
      ctx.save();
      ctx.fillStyle = isMuted ? bg : colBite;
      ctx.strokeStyle = colBite;
      ctx.lineWidth = 1.6;
      ctx.beginPath();
      ctx.moveTo(p.x, p.yBite - d);
      ctx.lineTo(p.x + d, p.yBite);
      ctx.lineTo(p.x, p.yBite + d);
      ctx.lineTo(p.x - d, p.yBite);
      ctx.closePath();
      ctx.fill();
      ctx.stroke();
      ctx.restore();
    }

    // Load Index primary dot + Peak star / Fade halo
    if (trendSeries.grip && p.yGrip != null) {
      ctx.save();
      if (isFade) {
        ctx.fillStyle = isDark ? "rgba(244, 63, 94, 0.24)" : "rgba(190, 18, 60, 0.18)";
        ctx.beginPath();
        ctx.arc(p.x, p.yGrip, 11, 0, Math.PI * 2);
        ctx.fill();
        let topAnchor = p.yGrip;
        if (trendSeries.bite && p.yBite != null && p.yBite < topAnchor && topAnchor - p.yBite < 24) {
          topAnchor = p.yBite;
        }
        if (trendSeries.power && p.yPower != null && p.yPower < topAnchor && topAnchor - p.yPower < 24) {
          topAnchor = p.yPower;
        }
        const fadeY = Math.max(padT + 11, topAnchor - 12);
        ctx.fillStyle = colLoss;
        ctx.font = "700 12px Consolas, monospace";
        ctx.textAlign = "center";
        ctx.textBaseline = "bottom";
        ctx.fillText("FADE", p.x, fadeY);
      }
      ctx.fillStyle = isMuted ? bg : isFade ? colLoss : colGrip;
      ctx.strokeStyle = isFade ? colLoss : colGrip;
      ctx.lineWidth = isMuted ? 2 : 1.8;
      ctx.beginPath();
      ctx.arc(p.x, p.yGrip, isHov ? 6 : 4.5, 0, Math.PI * 2);
      ctx.fill();
      ctx.stroke();

      if (isPeak) {
        drawStar(ctx, p.x, Math.max(padT + 9, p.yGrip - 13), 6.2, 2.8, isDark ? "#facc15" : "#ca8a04");
      }
      ctx.restore();
    }

    // Active Run A / Run B halo on primary anchor dot
    const anchorY =
      (trendSeries.grip ? p.yGrip : null) ??
      (trendSeries.bite ? p.yBite : null) ??
      (trendSeries.power ? p.yPower : null) ??
      (trendSeries.lap ? p.yLap : null);
    if ((isA || isB) && anchorY != null) {
      ctx.save();
      ctx.strokeStyle = isA ? colPower : colBite;
      ctx.lineWidth = 2.2;
      ctx.beginPath();
      ctx.arc(p.x, anchorY, 8.8, 0, Math.PI * 2);
      ctx.stroke();
      ctx.restore();
    }
  }

  // 6. X-axis Run Labels, Clock & Same-Heat Cooldown Labels
  const stepX = n > 1 ? (xAt(n - 1) - xAt(0)) / (n - 1) : plotW;
  const compactLabels = stepX < 64;
  const every = Math.ceil(28 / stepX);
  ctx.save();
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  for (let i = 0; i < n; i++) {
    const p = trendHitPts[i];
    const r = p.run;
    const isA = r.run_id === state.runAId;
    const isB = r.run_id === state.runBId;
    const lbl = compactLabels ? (r.label || r.run_id).replace(/^Run\s+/i, "R") : (r.label || r.run_id);

    ctx.font = `${isA || isB ? 700 : 600} 12px Consolas, monospace`;
    ctx.fillStyle = isA ? colPower : isB ? colBite : ink;
    if (i % every === 0) ctx.fillText(lbl, p.x, H - 30);

    // Subtle active A/B bar underline
    if (isA || isB) {
      ctx.fillStyle = isA ? colPower : colBite;
      ctx.fillRect(p.x - 10, H - 22, 20, 2);
    }

    if (r.clock && stepX >= 40) {
      ctx.font = "600 12px Consolas, monospace";
      ctx.fillStyle = inkMuted;
      ctx.fillText(String(r.clock).slice(0, 5), p.x, H - 12);
    }

    // Same-heat cooldown minutes between runs
    if (i > 0 && !compactLabels && Number.isFinite(r.cooldown_min) && r.cooldown_min > 0.5 && r.cooldown_min < heatBreakMin) {
      const prev = trendHitPts[i - 1];
      if (prev.run.heat === r.heat) {
        ctx.font = "600 12px Consolas, monospace";
        ctx.fillStyle = inkMuted;
        ctx.fillText(`${Math.round(r.cooldown_min)}m`, (prev.x + p.x) / 2, H - 12);
      }
    }
  }
  ctx.restore();

  // 7. Compact top-left legend. The series buttons above show the same colors.
  if (W < 560) return;
  ctx.save();
  let lx = padL + 4;
  const ly = 14;
  ctx.font = "700 12px Consolas, monospace";
  ctx.textAlign = "left";
  ctx.textBaseline = "middle";
  const legendItems = [
    trendSeries.grip ? { lbl: "Load Index", col: colGrip } : null,
    trendSeries.bite ? { lbl: "Response", col: colBite } : null,
    trendSeries.power ? { lbl: state.units === "metric" ? "Est. kW (72–95)" : "Est. hp (45–59)", col: colPower } : null,
    trendSeries.lap ? { lbl: "Lap Time ↑fast", col: colLap } : null,
  ].filter(Boolean);
  for (const it of legendItems) {
    ctx.fillStyle = it.col;
    ctx.fillRect(lx, ly - 3, 10, 6);
    lx += 14;
    ctx.fillStyle = inkDim;
    ctx.fillText(it.lbl, lx, ly + 0.5);
    lx += ctx.measureText(it.lbl).width + 14;
  }
  ctx.restore();
}

function scheduleTrendsDraw() {
  if (!trendRaf) trendRaf = requestAnimationFrame(drawSessionTrends);
}

function updateTrendsTooltip(pt, clientX, clientY) {
  const tip = document.getElementById("trendsTooltip");
  const wrap = document.getElementById("sessionTrendsWrap");
  if (!tip || !wrap) return;
  if (!pt) {
    tip.hidden = true;
    return;
  }
  const r = pt.run;
  const tm = loadStateMeta(r.load_state);
  const lapT = Number.isFinite(r.official_time_s) ? `${r.official_time_s.toFixed(3)}s (off)` : Number.isFinite(r.telemetry_time_s) ? `${r.telemetry_time_s.toFixed(2)}s` : "—";
  const pwrLabel = state.units === "metric" ? "Est. 72–95 km/h" : "Est. 45–59 mph";
  const cdStr = Number.isFinite(r.cooldown_min) && r.cooldown_min > 0.5 ? ` · +${fmtCooldown(r.cooldown_min)}` : "";

  tip.innerHTML = `
    <div class="tt-head">
      <span>${esc(r.label || r.run_id)} · H${r.heat ?? 1} · ${esc(r.clock || "—")}${esc(cdStr)}</span>
      <span class="pill ${tm.cls}">${tm.label}</span>
    </div>
    <div class="tt-row"><span class="tt-k">Lap Time</span><b>${lapT}</b></div>
    <div class="tt-row"><span class="tt-k">Load Index</span><b style="color:var(--gain)">${fmtNum(r.grip_index, 1)}</b></div>
    <div class="tt-row"><span class="tt-k">Comb P98 / 0.8s Lat / 0.5s Brk</span><span>${fmtNum(r.comb_p98_g, 2)} / ${fmtNum(r.lat_08s_top3_g, 2)} / ${fmtNum(r.brake_05s_g, 2)}g</span></div>
    <div class="tt-row"><span class="tt-k">Response / Steering P90</span><b style="color:var(--run-b)">${fmtNum(r.front_bite, 2)} · ${fmtNum(r.push_p90_deg, 1)}°</b></div>
    <div class="tt-row"><span class="tt-k">${pwrLabel}</span><b style="color:var(--run-a)">${fmtPowerVal(r.wot_power_hi_kw, r.wot_power_hi_wkg)}</b></div>
    <div class="tt-row"><span class="tt-k">Est. WOT P90 / G</span><span>${fmtPowerVal(r.wot_power_p90_kw, r.wot_power_p90_wkg)} · ${fmtNum(r.exit_wot_g, 2)}g</span></div>
    <div class="tt-foot">Click dot to load ${esc(r.label || r.run_id)} as Run A</div>
  `;
  tip.hidden = false;

  const wRect = wrap.getBoundingClientRect();
  const tw = tip.offsetWidth || 240;
  const th = tip.offsetHeight || 160;
  const relX = clientX - wRect.left;
  const relY = clientY - wRect.top;
  const left = relX + 16 + tw > wRect.width ? Math.max(8, relX - tw - 14) : relX + 14;
  const top = clamp(relY - th / 2, 8, Math.max(8, wRect.height - th - 8));
  tip.style.left = `${Math.round(left)}px`;
  tip.style.top = `${Math.round(top)}px`;
}

function initSessionTrends() {
  trendCanvas = document.getElementById("sessionTrendsCanvas");
  if (!trendCanvas) return;
  trendCtx = trendCanvas.getContext("2d");

  document.querySelectorAll("#trendsSeriesToggles [data-series]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const k = btn.dataset.series;
      if (!(k in trendSeries)) return;
      trendSeries[k] = !trendSeries[k];
      btn.classList.toggle("active", trendSeries[k]);
      scheduleTrendsDraw();
    });
  });

  const findNearest = (clientX) => {
    if (!trendHitPts.length) return null;
    const rect = trendCanvas.getBoundingClientRect();
    const sx = clientX - rect.left;
    let best = null;
    let bestD = Infinity;
    for (const p of trendHitPts) {
      const d = Math.abs(p.x - sx);
      if (d < bestD) { bestD = d; best = p; }
    }
    const maxDist = Math.max(36, rect.width / Math.max(2, trendHitPts.length * 1.4));
    return best && bestD <= maxDist ? best : null;
  };

  trendCanvas.addEventListener("pointermove", (ev) => {
    const hit = findNearest(ev.clientX);
    const nextIdx = hit ? hit.idx : -1;
    if (nextIdx !== trendHoverIdx) {
      trendHoverIdx = nextIdx;
      scheduleTrendsDraw();
    }
    updateTrendsTooltip(hit, ev.clientX, ev.clientY);
  });

  trendCanvas.addEventListener("pointerleave", () => {
    if (trendHoverIdx !== -1) {
      trendHoverIdx = -1;
      scheduleTrendsDraw();
    }
    updateTrendsTooltip(null, 0, 0);
  });

  trendCanvas.addEventListener("click", (ev) => {
    const hit = findNearest(ev.clientX);
    if (hit?.run?.run_id) selectTrendRunAsA(hit.run.run_id);
  });

  const wrap = document.getElementById("sessionTrendsWrap");
  if (wrap && typeof ResizeObserver !== "undefined") {
    new ResizeObserver(() => scheduleTrendsDraw()).observe(wrap);
  }
}

export function initPaddockView() {
  bindDropZone(document.getElementById("paddockDropZone"));
  bindDropZone(document.getElementById("emptyDropZone"));

  for (const id of ["fileInputFiles", "fileInputFolder"]) {
    document.getElementById(id).addEventListener("change", (e) => {
      if (e.target.files.length) uploadFiles(state.eventId, e.target.files);
      e.target.value = "";
    });
  }

  // New event inline creator
  const newRow = document.getElementById("newEventRow");
  const newInput = document.getElementById("newEventName");
  const openCreator = () => {
    setView("paddock");
    if (newRow) newRow.hidden = false;
    newInput?.focus();
  };
  document.getElementById("btnNewEvent")?.addEventListener("click", openCreator);
  document.getElementById("btnEmptyNewEvent")?.addEventListener("click", openCreator);
  document.getElementById("btnCreateEventCancel")?.addEventListener("click", () => {
    if (newRow) newRow.hidden = true;
  });
  newRow?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const name = newInput?.value.trim();
    if (!name) return;
    try {
      const res = await apiFetch("/api/events", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name }),
      });
      if (newRow) newRow.hidden = true;
      if (newInput) newInput.value = "";
      showToast(`Created ${res.name}.`, "ok");
      await refreshEvents();
      await selectEvent(res.id);
    } catch (err) {
      showToast(err.message, "err", 6000);
    }
  });

  // Keep Paddock & Empty-State auto-process toggles synced
  const chkAuto = document.getElementById("chkAutoProcess");
  const chkEmptyAuto = document.getElementById("chkEmptyAutoProcess");
  const syncAuto = (val) => {
    if (chkAuto) chkAuto.checked = val;
    if (chkEmptyAuto) chkEmptyAuto.checked = val;
  };
  chkAuto?.addEventListener("change", () => syncAuto(chkAuto.checked));
  chkEmptyAuto?.addEventListener("change", () => syncAuto(chkEmptyAuto.checked));

  // Process controls
  document.getElementById("btnProcessFull").addEventListener("click", () => process("full"));
  document.getElementById("btnProcessFast").addEventListener("click", () => process("fast"));
  document.getElementById("btnProcessAnalytics").addEventListener("click", () => process("analytics_only"));
  document.getElementById("btnEmptyProcess").addEventListener("click", () => process("full"));
  document.getElementById("btnEmptyUpload")?.addEventListener("click", () => {
    setView("paddock");
    document.getElementById("fileInputFiles")?.click();
  });

  const tbody = document.getElementById("runsMatrixBody");
  // The next element gets the focus only after this event.
  tbody.addEventListener("focusout", () => setTimeout(() => { if (tableIsOld) renderRunsMatrix(); }));
  document.getElementById("chkShowWarmups")?.addEventListener("change", renderRunsMatrix);
  document.getElementById("btnExportCsv")?.addEventListener("click", exportRunsCsv);

  document.getElementById("passClose").addEventListener("click", closePassReview);
  initSessionTrends();

  // The Back button takes the driver away without an entry. The browser would save the text of the field when it goes.
  const dropText = () => {
    const field = document.activeElement;
    if (field.matches("#runsMatrixBody input")) field.value = field.defaultValue;
  };
  bus.on("view:changed", dropText);
  bus.on("job:update", renderJob);
  bus.on("event:changed", () => {
    renderJob();
    closePassReview();
    dropText();
    tbody.replaceChildren();
  });
  bus.on("bundle:loaded", () => {
    renderRunsMatrix();
    renderEvidence();
    renderDiagnostics();
    renderSessionTrendsHeaderAndAlerts();
    scheduleTrendsDraw();
  });
  bus.on("runs:changed", () => scheduleTrendsDraw());
  bus.on("theme:changed", () => scheduleTrendsDraw());
  bus.on("units:changed", () => {
    renderRunsMatrix();
    renderDiagnostics();
    renderSessionTrendsHeaderAndAlerts();
    scheduleTrendsDraw();
  });
  bus.on("view:changed", (v) => {
    if (v === "paddock") setTimeout(scheduleTrendsDraw, 25);
    else closePassReview();
  });
}
