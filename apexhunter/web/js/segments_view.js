/**
 * Sections panel. It holds the section times, the optimal lap, the inspector,
 * the heat playbook, Run A's advice and the braking zones.
 */
import {
  bus,
  esc,
  fmtDist,
  fmtMph,
  fmtNum,
  fmtRoom,
  fmtSigned,
  fmtSignedDist,
  getActiveSegment,
  getRunA,
  getRunB,
  getRunSummary,
  getSegments,
  inDoubt,
  localizeText,
  OPTIMAL_ID,
  runLabel,
  setCursorDist,
  setRuns,
  setSegment,
  speedUnit,
  splitIssue,
  state,
} from "./store.js";
import { ghostRace, replaySegment } from "./video_deck.js";

function subtypeIcon(sub) {
  const s = String(sub || "").toLowerCase();
  if (s.includes("slalom") || s.includes("weave")) return "∿";
  if (s.includes("hairpin") || s.includes("turnaround")) return "↺";
  if (s.includes("launch") || s.includes("straight") || s.includes("chute")) return "→";
  if (s.includes("brake")) return "◆";
  return "↱";
}

function renderOptimalBanner() {
  const el = document.getElementById("optimalBanner");
  if (!el) return;
  const opt = state.bundle?.theoretical_optimal;
  if (!opt || !Number.isFinite(opt.purple_time_s ?? opt.time_s)) {
    el.hidden = true;
    return;
  }
  const purple = opt.purple_time_s ?? opt.time_s;
  const best = opt.best_clean_time_s;
  const bestName = inDoubt(getRunSummary(opt.best_clean_run_id)) ? "Fastest run" : "Best clean run";
  const gain = Number.isFinite(opt.potential_gain_s) ? opt.potential_gain_s : (Number.isFinite(best) ? best - purple : null);
  const sources = new Set(opt.by_segment.map((s) => s.run_id)).size;
  const mismatched = opt.by_segment.filter((s) => s.boundary_tradeoff_flag).length;
  el.hidden = false;
  el.innerHTML = `
    <span><b class="val-opt">Optimal ${purple.toFixed(3)} s</b>${Number.isFinite(best) ? ` · ${bestName} ${best.toFixed(3)} s` : ""}${Number.isFinite(gain) && gain > 0.005 ? ` · ${gain.toFixed(3)} s apart` : ""}</span>
    <span>It joins the best segments of ${sources} ${sources === 1 ? "run" : "runs"}. In ${mismatched} of ${opt.by_segment.length} segments the exit speed does not fit the next segment.</span>
  `;
}

function renderWaterfall() {
  const container = document.getElementById("segmentWaterfall");
  const countEl = document.getElementById("segCountBadge");
  if (!container) return;

  const segs = getSegments();
  if (countEl) countEl.textContent = String(segs.length);
  if (!segs.length) {
    container.innerHTML = `<div class="muted-placeholder">No segments detected yet.</div>`;
    return;
  }

  const runA = getRunA();
  const runB = getRunB();
  const activeId = state.segmentId;

  // Compute deltas for bar scaling
  const rows = segs.map((seg, idx) => {
    const mA = runA?.segmentMap?.get(String(seg.id));
    const mB = runB?.segmentMap?.get(String(seg.id));
    const issueA = runA && splitIssue(runA, seg.id);
    const issueB = runB && splitIssue(runB, seg.id);
    const issue = issueA || (issueB && `Run B: ${issueB}`);
    const delta = runA && runB && !issue ? mA.split_s - mB.split_s : null;
    const isPurple = seg.purple_run_id && String(seg.purple_run_id) === String(state.runAId);
    return { seg, idx, tA: issueA ? null : mA?.split_s, delta, issue, isPurple };
  });

  const maxAbs = Math.max(0.08, ...rows.map((r) => (Number.isFinite(r.delta) ? Math.abs(r.delta) : 0)));

  container.innerHTML = rows
    .map(({ seg, idx, tA, delta, issue, isPurple }) => {
      const selected = String(activeId) === String(seg.id);
      const pct = Number.isFinite(delta) ? Math.min(48, (Math.abs(delta) / maxAbs) * 48) : 0;
      const barLeft = Number.isFinite(delta) ? (delta < 0 ? 50 - pct : 50) : 50;
      const barCol = delta < 0 ? "var(--gain)" : "var(--loss)";
      const deltaCls = !Number.isFinite(delta) ? "" : delta < -0.005 ? "val-gain" : delta > 0.005 ? "val-loss" : "";
      const subLabel = (seg.subtype || seg.type || "corner").replace(/_/g, " ");
      return `
        <button class="wf-row ${selected ? "selected" : ""}" data-seg-id="${esc(seg.id)}">
          <div>
            <div class="wf-name">${subtypeIcon(subLabel)} S${idx + 1} · ${esc(seg.name)} ${isPurple ? '<span class="purple-dot" title="Purple best split"></span>' : ""}</div>
            <div class="wf-meta mono"><span>${fmtDist(seg.start_m)}–${fmtDist(seg.end_m)}</span><span>${esc(subLabel)}</span></div>
          </div>
          <div class="wf-split mono">${Number.isFinite(tA) ? `${tA.toFixed(2)}s` : "—"}</div>
          ${issue
            ? `<div class="wf-issue"><b>Not comparable</b><br>${esc(issue)}</div>`
            : `<div class="wf-track">${Number.isFinite(delta) ? `<span class="wf-bar" style="left:${barLeft.toFixed(1)}%;width:${Math.max(1.5, pct).toFixed(1)}%;background:${barCol}"></span>` : ""}</div>
          <div class="wf-delta mono ${deltaCls}">${fmtSigned(delta, 2, "s")}</div>`}
        </button>
      `;
    })
    .join("");

  container.querySelectorAll(".wf-row").forEach((btn) => {
    btn.addEventListener("click", () => {
      const sid = btn.dataset.segId;
      setSegment(String(state.segmentId) === sid ? null : sid, { jumpToEntry: true });
    });
  });
}

function renderInspector() {
  const el = document.getElementById("segmentInspector");
  if (!el) return;

  const segs = getSegments();
  const runA = getRunA();
  const runB = getRunB();
  const sumA = getRunSummary(state.runAId);
  const sumB = getRunSummary(state.runBId);

  // If no segment chosen, pick biggest time loss segment automatically for display preview
  let seg = getActiveSegment();
  if (!seg && segs.length && runA) {
    let worst = segs[0];
    let worstD = -Infinity;
    for (const s of runB ? segs : []) {
      const lost = runA.segmentMap.get(String(s.id)).split_s - runB.segmentMap.get(String(s.id)).split_s;
      if (!splitIssue(runA, s.id) && !splitIssue(runB, s.id) && lost > worstD) {
        worstD = lost;
        worst = s;
      }
    }
    seg = worst;
  }

  if (!seg || !runA) {
    el.innerHTML = `<div class="muted-placeholder">Select a segment to inspect speeds, braking points, grip, line tradeoffs &amp; cone room.</div>`;
    return;
  }

  const mA = runA.segmentMap?.get(String(seg.id)) || {};
  const mB = runB?.segmentMap?.get(String(seg.id)) || {};
  const u = speedUnit();

  const issueA = splitIssue(runA, seg.id);
  const issueB = runB && splitIssue(runB, seg.id);
  const dt = runB && !issueA && !issueB ? mA.split_s - mB.split_s : null;
  const splitText = (m, issue) => (issue ? `Not comparable. ${issue}` : `${fmtNum(m.split_s, 3)}s`);
  const dtCls = !Number.isFinite(dt) ? "" : dt <= 0 ? "val-gain" : "val-loss";

  const brakeDiffM = Number.isFinite(mA.brake_start_m) && Number.isFinite(mB.brake_start_m)
    ? mA.brake_start_m - mB.brake_start_m
    : null;
  const brakeNote = Number.isFinite(brakeDiffM)
    ? (Math.abs(brakeDiffM) < 0.8 ? "Same brake pt" : brakeDiffM < 0 ? `${fmtDist(Math.abs(brakeDiffM), 1)} earlier` : `${fmtDist(brakeDiffM, 1)} later`)
    : (Number.isFinite(mA.brake_start_m) ? `@ ${fmtDist(mA.brake_start_m)}` : "No heavy brake");

  const susG = Math.max(mA.sustained_08s_left_g ?? 0, mA.sustained_08s_right_g ?? 0);
  const susGB = Math.max(mB.sustained_08s_left_g ?? 0, mB.sustained_08s_right_g ?? 0);

  const roomA = mA.apex_inside_room_m ?? mA.min_clearance_m;
  const roomB = mB.apex_inside_room_m ?? mB.min_clearance_m;
  const roomCls = Number.isFinite(roomA) && roomA < 0.30 ? "val-loss" : Number.isFinite(roomA) && roomA < 0.70 ? "val-warn" : "val-gain";

  // The analysis states both parts of the difference and the line summary against its own best run.
  const bestId = state.bundle.theoretical_optimal?.best_clean_run_id;
  const hasDecomp = Number.isFinite(dt) && state.runBId === bestId && Number.isFinite(mA.dt_from_speed_s);
  const lineNote = mA.line_summary && state.runAId !== bestId
    ? { label: `Line against ${runLabel(bestId)}`, text: mA.line_summary }
    : { label: "Line across the runs", text: seg.line_comparison?.summary };

  const bullets = mA.coaching || [];

  el.innerHTML = `
    <div class="seg-insp-header">
      <div>
        <h3 class="seg-insp-title">${esc(seg.name)} <span class="pill mono">${fmtDist(seg.start_m)}–${fmtDist(seg.end_m)}</span></h3>
        <div class="micro-mono mono">${esc(sumA?.label || "Run A")} (${esc(splitText(mA, issueA))})${runB ? ` vs ${esc(sumB.label)} (${esc(splitText(mB, issueB))})` : ""}${Number.isFinite(dt) ? ` · <b class="${dtCls}">${fmtSigned(dt, 3, "s")}</b>` : ""}</div>
      </div>
      <div class="panel-tools">
        <button class="btn btn-xs btn-primary" id="btnReplaySegment">▶ Replay</button>
        <button class="btn btn-xs btn-secondary" data-jump-m="${seg.apex_m ?? (seg.start_m + seg.end_m) / 2}">Apex</button>
        <button class="btn btn-xs btn-ghost" data-jump-m="${seg.end_m}">Exit</button>
      </div>
    </div>

    <div class="seg-insp-grid">
      <div class="metric-box">
        <div class="metric-box-label">Entry / Apex / Exit (${u})</div>
        <div class="metric-box-val val-a">${fmtMph(mA.entry_mph, 1)} / ${fmtMph(mA.apex_mph ?? mA.min_mph, 1)} / ${fmtMph(mA.exit_mph, 1)}</div>
        <div class="metric-box-sub">B: ${fmtMph(mB.entry_mph, 1)} / ${fmtMph(mB.apex_mph ?? mB.min_mph, 1)} / ${fmtMph(mB.exit_mph, 1)}</div>
      </div>

      <div class="metric-box">
        <div class="metric-box-label">Braking &amp; EV Regen</div>
        <div class="metric-box-val">${esc(brakeNote)}</div>
        <div class="metric-box-sub">Peak ${fmtNum(mA.peak_brake_g, 2)}g · Regen ${fmtNum(mA.regen_peak_g, 2)}g · Trail ${fmtDist(mA.trail_brake_dist_m, 1)}</div>
      </div>

      <div class="metric-box">
        <div class="metric-box-label">Grip &amp; Sustained 0.8s G</div>
        <div class="metric-box-val">${susG > 0 ? fmtNum(susG, 2) + "g" : fmtNum(mA.peak_lat_g, 2) + "g"} <span class="val-b">${susGB > 0 ? "/ " + fmtNum(susGB, 2) + "g" : ""}</span></div>
        <div class="metric-box-sub">Util ${fmtNum(mA.traction_util_pct, 0)}% · Peak ${fmtNum(mA.peak_combined_g, 2)}g · Steering excess ${fmtSigned(mA.understeer_p90_deg, 0, "°")}</div>
      </div>

      <div class="metric-box">
        <div class="metric-box-label">Cone Room &amp; Line</div>
        <div class="metric-box-val ${roomCls}">${fmtRoom(roomA)}${mA.near_hit ? " ⚠" : ""}</div>
        <div class="metric-box-sub">B: ${fmtRoom(roomB)} · Apex offset ${fmtSignedDist(mA.apex_offset_m)}</div>
      </div>
    </div>

    <div class="decomp-bar mono">
      <strong>Throttle &amp; Unwind:</strong> Full pedal ${fmtNum(mA.full_throttle_pct, 0)}% (B: ${fmtNum(mB.full_throttle_pct, 0)}%) · Coast ${fmtNum(mA.coast_s, 2)}s · Steer-exit ${fmtMph(mA.steering_exit_mph, 1)} ${u} (${fmtNum(mA.steering_unwind_delay_s, 2)}s unwind)
      ${Number.isFinite(dt) ? `<br><strong>Time difference:</strong> <span class="${dtCls}">${fmtSigned(dt, 3, "s")}</span>${hasDecomp ? ` = <b>${fmtSigned(mA.dt_from_speed_s, 3, "s")}</b> from speed + <b>${fmtSigned(mA.dt_from_distance_s, 3, "s")}</b> from distance (${fmtDist(mA.path_length_m, 1)} vs ${fmtDist(mB.path_length_m, 1)})` : ""}` : ""}
      ${lineNote.text ? `<br><strong>${esc(lineNote.label)}:</strong> ${esc(localizeText(lineNote.text))}` : ""}
    </div>

    ${
      Array.isArray(mA.sub_turns) && mA.sub_turns.length > 1
        ? `<div class="decomp-bar mono">
            <strong>Slalom Sub-Turns (${mA.sub_turns.length}):</strong>
            <div style="display:flex;flex-wrap:wrap;gap:5px;margin-top:5px">
              ${mA.sub_turns
                .map(
                  (st) =>
                    `<button class="btn btn-xs btn-ghost" data-jump-m="${st.start_m}" title="Jump to turn ${st.index}">
                      T${st.index} ${(st.direction || "").slice(0, 1).toUpperCase()} · ${fmtMph(st.apex_mph, 0)} ${u} · ${fmtNum(st.sustained_08s_g ?? st.peak_lat_g, 2)}g
                    </button>`
                )
                .join("")}
            </div>
          </div>`
        : ""
    }

    ${bullets.length ? bullets.map(coachItem).join("") : `<div class="micro-mono">No advice for this segment.</div>`}
  `;

  el.querySelector("#btnReplaySegment").addEventListener("click", () => replaySegment(seg.id));
  bindCoachItems(el);
  el.querySelectorAll("[data-jump-m]").forEach((btn) => {
    btn.addEventListener("click", () => {
      setSegment(seg.id, { jumpToEntry: false });
      setCursorDist(Number(btn.dataset.jumpM), "segment");
    });
  });
}

function coachItem(c) {
  const gapStr = c.split_gap_s > 0.005 ? `<span class="pill">Split +${c.split_gap_s.toFixed(2)}s</span>` : "";
  const against = c.compare_run_id ? `vs ${runLabel(c.compare_run_id)}` : "This run only";
  return `
    <div class="coach-callout cat-${esc(c.category)}">
      <div>
        <div class="coach-title">#${c.rank} · ${esc(localizeText(c.headline))} ${gapStr} <span class="pill">${esc(against)}</span></div>
        <div class="coach-body">${esc(localizeText(c.detail))}</div>
      </div>
      <button class="btn btn-xs btn-accent-soft" data-coach-seg="${esc(c.segment_id)}" data-coach-m="${c.focus_m}">Inspect →</button>
    </div>
  `;
}

function bindCoachItems(el) {
  el.querySelectorAll("[data-coach-m]").forEach((btn) => {
    btn.addEventListener("click", () => {
      setSegment(btn.dataset.coachSeg, { jumpToEntry: false });
      setCursorDist(Number(btn.dataset.coachM), "coaching");
    });
  });
}

function renderCoachingList() {
  const el = document.getElementById("coachingList");
  const badge = document.getElementById("coachCountBadge");
  if (!el) return;

  const list = getRunA()?.coaching || [];
  if (badge) badge.textContent = String(list.length);
  el.innerHTML = list.length
    ? list.map(coachItem).join("")
    : `<div class="muted-placeholder">${state.runAId ? `No advice for ${esc(runLabel(state.runAId))}.` : "No run selected."}</div>`;
  bindCoachItems(el);
}

function renderBrakingZones() {
  const el = document.getElementById("brakingZonesTable");
  if (!el) return;
  const runA = getRunA();
  const runB = getRunB();
  const zonesA = runA?.braking_zones || [];
  const zonesB = runB?.braking_zones || [];
  if (!zonesA.length) {
    el.innerHTML = `<div class="muted-placeholder">No distinct braking/regen zones detected on Run A.</div>`;
    return;
  }
  const u = speedUnit();
  el.innerHTML = `
    <table class="data-table">
      <thead>
        <tr>
          <th>Zone</th>
          <th>Start</th>
          <th>vs B Start</th>
          <th>Dist</th>
          <th>Entry → Min (${u})</th>
          <th>Peak Decel</th>
          <th>Type</th>
          <th>Trail</th>
        </tr>
      </thead>
      <tbody>
        ${zonesA
          .map((z, i) => {
            const matchB = zonesB.find((b) => Math.abs((b.start_m ?? 0) - (z.start_m ?? 0)) < 25);
            const diffM = matchB ? z.start_m - matchB.start_m : null;
            return `
              <tr data-bz-m="${z.start_m ?? 0}" style="cursor:pointer">
                <td><b>B${i + 1}</b> ${esc(z.segment_name || "")}</td>
                <td class="mono">${fmtDist(z.start_m, 1)}</td>
                <td class="mono">${fmtSignedDist(diffM)}</td>
                <td class="mono">${fmtDist(z.braking_dist_m ?? (z.end_m - z.start_m), 1)}</td>
                <td class="mono">${fmtMph(z.entry_mph, 1)} → ${fmtMph(z.min_mph ?? z.release_mph, 1)}</td>
                <td class="mono val-loss">${fmtNum(z.peak_brake_g ?? z.peak_decel_g, 2)}g</td>
                <td><span class="pill ${z.type === "regen" ? "pill-warn" : "pill-loss"}">${esc(z.type || "brake")}</span></td>
                <td class="mono">${fmtDist(z.trail_brake_dist_m, 1)}</td>
              </tr>
            `;
          })
          .join("")}
      </tbody>
    </table>
  `;
  el.querySelectorAll("tr[data-bz-m]").forEach((tr) => {
    tr.addEventListener("click", () => setCursorDist(Number(tr.dataset.bzM), "braking"));
  });
}

function activateSubtab(target) {
  document.querySelectorAll(".seg-detail-tabs .subtab-btn").forEach((b) => b.classList.toggle("active", b.dataset.subtab === target));
  const map = {
    playbook: "subtabPlaybook",
    inspector: "subtabInspector",
    coaching: "subtabCoaching",
    braking: "subtabBraking",
  };
  for (const [k, id] of Object.entries(map)) {
    const el = document.getElementById(id);
    if (el) el.hidden = k !== target;
  }
}

function tagClass(tag) {
  const s = String(tag || "").toUpperCase();
  if (s.includes("BRAKE") || s.includes("TRAIL")) return "tag-brake";
  if (s.includes("INSIDE") || s.includes("ARC") || s.includes("SLALOM") || s.includes("TIGHT")) return "tag-line";
  if (s.includes("EXIT") || s.includes("THROTTLE") || s.includes("LAUNCH")) return "tag-exit";
  return "";
}

function renderHeatPlaybook() {
  const el = document.getElementById("heatPlaybookList");
  const badge = document.getElementById("playbookCountBadge");
  if (!el) return;

  const list = state.bundle?.heat_playbook || [];
  if (badge) badge.textContent = String(list.length);

  if (!list.length) {
    el.innerHTML = `<div class="muted-placeholder">Process an event with 1+ runs to generate the ranked Heat Playbook (corners ordered by highest time consequence).</div>`;
    return;
  }

  const u = speedUnit();
  const runA = getRunA();
  const sumA = getRunSummary(state.runAId);
  const runALabel = sumA?.label || "Run A";
  const pd = sumA?.playbook_delta || null;

  let summaryBanner = "";
  if (pd && (Number.isFinite(pd.total_vs_prev_s) || pd.biggest_opportunity_vs_best)) {
    const parts = [];
    if (Number.isFinite(pd.total_vs_prev_s) && pd.prev_run_label) {
      const cls = pd.total_vs_prev_s <= 0 ? "val-gain" : "val-loss";
      parts.push(`vs ${esc(pd.prev_run_label)}: <b class="${cls}">${fmtSigned(pd.total_vs_prev_s, 2, "s")}</b>`);
    }
    if (pd.biggest_gain_vs_prev?.segment_name) {
      parts.push(`Biggest gain: <b class="val-gain">${esc(pd.biggest_gain_vs_prev.segment_name)} (${fmtSigned(pd.biggest_gain_vs_prev.delta_s, 2, "s")})</b>`);
    }
    if (pd.biggest_loss_vs_prev?.segment_name) {
      parts.push(`Biggest loss: <b class="val-loss">${esc(pd.biggest_loss_vs_prev.segment_name)} (${fmtSigned(pd.biggest_loss_vs_prev.delta_s, 2, "s")})</b>`);
    }
    if (pd.biggest_opportunity_vs_best?.segment_name) {
      parts.push(`Next target: <b class="val-opt">${esc(pd.biggest_opportunity_vs_best.segment_name)} (${fmtSigned(pd.biggest_opportunity_vs_best.delta_s, 2, "s")} vs best)</b>`);
    }
    if (parts.length) {
      summaryBanner = `<div class="decomp-bar mono" style="margin-bottom:4px"><strong>${esc(runALabel)} Heat Debrief:</strong> ${parts.join(" · ")}</div>`;
    }
  }

  el.innerHTML = summaryBanner + list
    .map((item) => {
      const rank = item.rank ?? 1;
      const rankLabel = rank === 1 ? "#1 HIGHEST STAKES" : `#${rank}`;
      const swing = item.consequence_s > 0 ? `${item.consequence_s.toFixed(2)}s observed spread` : "Baseline";
      const pr = item.per_run?.[state.runAId] || null;
      const issue = runA && splitIssue(runA, item.segment_id);
      const note = issue ? `Not comparable. ${issue}` : localizeText(pr?.status_note);
      const tr = item.target_recipe;

      const vsBest = Number.isFinite(pr?.delta_vs_best_s)
        ? `<span class="${pr.delta_vs_best_s <= 0.01 ? "val-gain" : "val-loss"}">vs Best: <b>${fmtSigned(pr.delta_vs_best_s, 2, "s")}</b></span>`
        : "";
      const vsPrev = Number.isFinite(pr?.delta_vs_prev_s)
        ? `<span class="${pr.delta_vs_prev_s <= 0 ? "val-gain" : "val-loss"}">vs Prev: <b>${fmtSigned(pr.delta_vs_prev_s, 2, "s")}</b></span>`
        : "";
      const targetSpd = Number.isFinite(tr.entry_mph) && Number.isFinite(tr.apex_mph) && Number.isFinite(tr.exit_mph)
        ? `Trace (${esc(tr.source_run_label || tr.best_run_label || "Best")}) · <b>${fmtMph(tr.entry_mph, 0)}→${fmtMph(tr.apex_mph, 0)}→${fmtMph(tr.exit_mph, 0)} ${u}</b>`
        : "";
      const mySpd = pr && Number.isFinite(pr.entry_mph) && Number.isFinite(pr.apex_mph) && Number.isFinite(pr.exit_mph)
        ? `${esc(runALabel)}: <b class="val-a">${fmtMph(pr.entry_mph, 0)}→${fmtMph(pr.apex_mph, 0)}→${fmtMph(pr.exit_mph, 0)} ${u}</b>`
        : "";
      const roomPart = Number.isFinite(tr.apex_room_m) ? ` · Room ${fmtRoom(tr.apex_room_m)}` : "";

      return `
        <article class="pb-card pb-rank-${rank <= 3 ? rank : "n"}">
          <div class="pb-head">
            <div class="pb-title-row">
              <span class="pb-rank">${rankLabel}</span>
              <span class="pb-seg-name">${esc(item.segment_name)}</span>
              <span class="pill mono">${fmtDist(item.start_m)}–${fmtDist(item.end_m)}</span>
              ${item.strategy_tag ? `<span class="pb-tag ${tagClass(item.strategy_tag)}">${esc(item.strategy_tag)}</span>` : ""}
            </div>
            <div class="panel-tools">
              ${swing ? `<span class="pill pill-warn mono">${swing}</span>` : ""}
              <button class="btn btn-xs btn-primary" data-pb-ghost="${esc(item.segment_id)}" data-pb-run="${esc(tr.source_run_id)}" title="Start Run A and ${esc(tr.source_run_label)} together at this corner entry">Ghost Race Corner →</button>
            </div>
          </div>
          <div class="pb-prescription">${esc(localizeText(item.prescription || ""))}</div>
          ${item.why ? `<div class="pb-why">${esc(localizeText(item.why))}</div>` : ""}
          <div class="pb-footer mono">
            <div class="pb-run-stats">
              ${pr && Number.isFinite(pr.split_s) ? `<span>${esc(runALabel)}: <b>${pr.split_s.toFixed(2)}s</b></span>` : ""}
              ${vsPrev}
              ${vsBest}
              ${note ? `<span class="pill">${esc(note)}</span>` : ""}
            </div>
            <div>${mySpd}${mySpd && targetSpd ? " · " : ""}${targetSpd}${roomPart}</div>
          </div>
        </article>
      `;
    })
    .join("");

  el.querySelectorAll("[data-pb-ghost]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      if (await ghostRace(btn.dataset.pbRun, btn.dataset.pbGhost)) activateSubtab("inspector");
    });
  });
}

function renderAll() {
  renderOptimalBanner();
  renderWaterfall();
  renderHeatPlaybook();
  renderInspector();
  renderCoachingList();
  renderBrakingZones();
}

export function initSegmentsView() {
  // Sub-tabs
  document.querySelectorAll(".seg-detail-tabs .subtab-btn").forEach((btn) => {
    btn.addEventListener("click", () => activateSubtab(btn.dataset.subtab));
  });

  document.getElementById("btnAllSegments")?.addEventListener("click", () => setSegment(null));
  document.getElementById("btnCompareOptimal")?.addEventListener("click", () => {
    if (state.runAId) setRuns(state.runAId, OPTIMAL_ID);
  });

  bus.on("bundle:loaded", renderAll);
  bus.on("runs:changed", renderAll);
  bus.on("segment:changed", (seg) => {
    renderWaterfall();
    renderInspector();
    if (seg) activateSubtab("inspector");
  });
  bus.on("units:changed", renderAll);
}
