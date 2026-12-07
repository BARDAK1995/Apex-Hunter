/**
 * Segments Waterfall, Theoretical Optimal Lap, Line-Choice & Cone-Room Deep-Dive,
 * Actionable Coaching Queue & Braking Zones Table.
 */
import {
  bus,
  fmtDist,
  fmtMph,
  fmtNum,
  fmtRoom,
  fmtSigned,
  getActiveSegment,
  getRunA,
  getRunB,
  getRunSummary,
  getSegments,
  localizeText,
  OPTIMAL_ID,
  setCursorDist,
  setRuns,
  setSegment,
  setSyncOption,
  speedUnit,
  state,
} from "./store.js";

function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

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
  const gain = Number.isFinite(opt.potential_gain_s) ? opt.potential_gain_s : (Number.isFinite(best) ? best - purple : null);
  el.hidden = false;
  el.innerHTML = `
    <span><b class="val-opt">Purple Optimal: ${purple.toFixed(3)} s</b>${Number.isFinite(best) ? ` · Best Clean: ${best.toFixed(3)} s` : ""}</span>
    ${Number.isFinite(gain) && gain > 0.005 ? `<span class="pill pill-opt">−${gain.toFixed(3)} s recoverable</span>` : ""}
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
    const tA = mA?.split_s;
    const tB = mB?.split_s;
    const delta = Number.isFinite(tA) && Number.isFinite(tB) ? tA - tB : null;
    const isPurple = seg.purple_run_id && String(seg.purple_run_id) === String(state.runAId);
    return { seg, idx, mA, mB, tA, tB, delta, isPurple };
  });

  const maxAbs = Math.max(0.08, ...rows.map((r) => (Number.isFinite(r.delta) ? Math.abs(r.delta) : 0)));

  container.innerHTML = rows
    .map(({ seg, idx, tA, delta, isPurple }) => {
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
          <div class="wf-split mono">${fmtNum(tA, 2)}s</div>
          <div class="wf-track">${Number.isFinite(delta) ? `<span class="wf-bar" style="left:${barLeft.toFixed(1)}%;width:${Math.max(1.5, pct).toFixed(1)}%;background:${barCol}"></span>` : ""}</div>
          <div class="wf-delta mono ${deltaCls}">${fmtSigned(delta, 2, "s")}</div>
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
    for (const s of segs) {
      const a = runA.segmentMap?.get(String(s.id))?.split_s;
      const b = runB?.segmentMap?.get(String(s.id))?.split_s;
      if (Number.isFinite(a) && Number.isFinite(b) && a - b > worstD) {
        worstD = a - b;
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

  const dt = Number.isFinite(mA.split_s) && Number.isFinite(mB.split_s) ? mA.split_s - mB.split_s : null;
  const dtCls = !Number.isFinite(dt) ? "" : dt <= 0 ? "val-gain" : "val-loss";

  const brakeDiffM = Number.isFinite(mA.brake_start_m) && Number.isFinite(mB.brake_start_m)
    ? mA.brake_start_m - mB.brake_start_m
    : null;
  const brakeNote = Number.isFinite(brakeDiffM)
    ? (Math.abs(brakeDiffM) < 0.8 ? "Same brake pt" : brakeDiffM < 0 ? `${Math.abs(brakeDiffM).toFixed(1)}m earlier` : `${brakeDiffM.toFixed(1)}m later`)
    : (Number.isFinite(mA.brake_start_m) ? `@ ${fmtDist(mA.brake_start_m)}` : "No heavy brake");

  const susG = Math.max(mA.sustained_08s_left_g ?? 0, mA.sustained_08s_right_g ?? 0);
  const susGB = Math.max(mB.sustained_08s_left_g ?? 0, mB.sustained_08s_right_g ?? 0);

  const roomA = mA.apex_inside_room_m ?? mA.min_clearance_m;
  const roomB = mB.apex_inside_room_m ?? mB.min_clearance_m;
  const roomCls = Number.isFinite(roomA) && roomA < 0.30 ? "val-loss" : Number.isFinite(roomA) && roomA < 0.70 ? "val-warn" : "val-gain";

  // Path vs Speed decomposition
  const hasDecomp = Number.isFinite(mA.dt_from_speed_s) && Number.isFinite(mA.dt_from_distance_s);
  const lineSummary = localizeText(mA.line_summary || seg.line_comparison?.summary || "");

  // Segment-level coaching bullets
  const segCoach = Array.isArray(mA.coaching) ? mA.coaching : [];
  const globalCoachForSeg = (state.bundle?.coaching_summary || []).filter(
    (c) => String(c.segment_id) === String(seg.id) && (!c.run_id || String(c.run_id) === String(state.runAId))
  );
  const bullets = segCoach.length ? segCoach : globalCoachForSeg;

  el.innerHTML = `
    <div class="seg-insp-header">
      <div>
        <h3 class="seg-insp-title">${esc(seg.name)} <span class="pill mono">${fmtDist(seg.start_m)}–${fmtDist(seg.end_m)}</span></h3>
        <div class="micro-mono mono">${esc(sumA?.label || "Run A")} (${fmtNum(mA.split_s, 3)}s) vs ${esc(sumB?.label || "Run B")} (${fmtNum(mB.split_s, 3)}s) · <b class="${dtCls}">${fmtSigned(dt, 3, "s")}</b></div>
      </div>
      <div class="panel-tools">
        <button class="btn btn-xs btn-primary" data-jump-m="${seg.start_m}">▶ Replay Entry</button>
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
        <div class="metric-box-sub">Util ${fmtNum(mA.traction_util_pct, 0)}% · Peak ${fmtNum(mA.peak_combined_g, 2)}g · Push ${fmtSigned(mA.understeer_p90_deg, 0, "°")}</div>
      </div>

      <div class="metric-box">
        <div class="metric-box-label">Cone Room &amp; Line</div>
        <div class="metric-box-val ${roomCls}">${fmtRoom(roomA)}${mA.near_hit ? " ⚠" : ""}</div>
        <div class="metric-box-sub">B: ${fmtRoom(roomB)} · Apex offset ${fmtSigned(mA.apex_offset_m, 2, "m")}</div>
      </div>
    </div>

    <div class="decomp-bar mono">
      <strong>Throttle &amp; Unwind:</strong> Full pedal ${fmtNum(mA.full_throttle_pct, 0)}% (B: ${fmtNum(mB.full_throttle_pct, 0)}%) · Coast ${fmtNum(mA.coast_s, 2)}s · Steer-exit ${fmtMph(mA.steering_exit_mph, 1)} ${u} (${fmtNum(mA.steering_unwind_delay_s, 2)}s unwind)
      ${hasDecomp ? `<br><strong>Time Δ Split:</strong> <span class="${dtCls}">${fmtSigned(dt, 3, "s")}</span> = <b>${fmtSigned(mA.dt_from_speed_s, 3, "s")}</b> from pace + <b>${fmtSigned(mA.dt_from_distance_s, 3, "s")}</b> from path length (${fmtNum(mA.path_length_m, 1)}m vs ${fmtNum(mB.path_length_m, 1)}m)` : ""}
      ${lineSummary ? `<br><strong>Line Tradeoff:</strong> ${esc(lineSummary)}` : ""}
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

    ${
      bullets.length
        ? bullets
            .map((b) => {
              const txt = typeof b === "string" ? { headline: b } : b;
              const cat = String(txt.category || "pace").toLowerCase();
              const gainStr = Number.isFinite(txt.potential_gain_s) ? `<span class="pill pill-gain">−${txt.potential_gain_s.toFixed(2)}s</span>` : "";
              const focus = Number.isFinite(txt.focus_m) ? txt.focus_m : seg.start_m;
              return `
                <div class="coach-callout cat-${esc(cat)}">
                  <div>
                    <div class="coach-title">${esc(localizeText(txt.headline || txt.title || "Coaching cue"))} ${gainStr}</div>
                    ${txt.detail ? `<div class="coach-body">${esc(localizeText(txt.detail))}</div>` : ""}
                  </div>
                  <button class="btn btn-xs btn-ghost" data-jump-m="${focus}">Jump →</button>
                </div>
              `;
            })
            .join("")
        : `<div class="micro-mono">No major loss flagged in this segment — clean execution!</div>`
    }
  `;

  el.querySelectorAll("[data-jump-m]").forEach((btn) => {
    btn.addEventListener("click", () => {
      setSegment(seg.id, { jumpToEntry: false });
      setCursorDist(Number(btn.dataset.jumpM), "segment");
    });
  });
}

function renderCoachingList() {
  const el = document.getElementById("coachingList");
  const badge = document.getElementById("coachCountBadge");
  if (!el) return;

  const all = state.bundle?.coaching_summary || [];
  // Prefer items for current Run A, fallback to all session items
  const forRunA = all.filter((c) => !c.run_id || String(c.run_id) === String(state.runAId));
  const list = forRunA.length ? forRunA : all;
  if (badge) badge.textContent = String(list.length);

  if (!list.length) {
    el.innerHTML = `<div class="muted-placeholder">No coaching items generated yet.</div>`;
    return;
  }

  el.innerHTML = list
    .map((c, idx) => {
      const cat = String(c.category || "pace").toLowerCase();
      const gainStr = Number.isFinite(c.potential_gain_s)
        ? `<span class="pill pill-gain">−${c.potential_gain_s.toFixed(2)} s</span>`
        : "";
      return `
        <div class="coach-callout cat-${esc(cat)}">
          <div>
            <div class="coach-title">#${c.rank ?? idx + 1} · ${esc(localizeText(c.headline))} ${gainStr}</div>
            <div class="coach-body">${esc(localizeText(c.detail || ""))}</div>
          </div>
          <button class="btn btn-xs btn-accent-soft" data-coach-seg="${esc(c.segment_id ?? "")}" data-coach-m="${c.focus_m ?? 0}">Inspect →</button>
        </div>
      `;
    })
    .join("");

  el.querySelectorAll("[data-coach-m]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const sid = btn.dataset.coachSeg;
      if (sid) setSegment(sid, { jumpToEntry: false });
      setCursorDist(Number(btn.dataset.coachM) || 0, "coaching");
    });
  });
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
          <th>Start (m)</th>
          <th>vs B Start</th>
          <th>Dist (m)</th>
          <th>Entry → Min (${u})</th>
          <th>Peak Decel</th>
          <th>Type</th>
          <th>Trail (m)</th>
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
                <td class="mono">${Number.isFinite(diffM) ? fmtSigned(diffM, 1, "m") : "—"}</td>
                <td class="mono">${fmtNum(z.braking_dist_m ?? (z.end_m - z.start_m), 1)}</td>
                <td class="mono">${fmtMph(z.entry_mph, 1)} → ${fmtMph(z.min_mph ?? z.release_mph, 1)}</td>
                <td class="mono val-loss">${fmtNum(z.peak_brake_g ?? z.peak_decel_g, 2)}g</td>
                <td><span class="pill ${z.type === "regen" ? "pill-warn" : "pill-loss"}">${esc(z.type || "brake")}</span></td>
                <td class="mono">${fmtNum(z.trail_brake_dist_m, 1)}</td>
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
      const swing = Number.isFinite(item.consequence_s) ? `±${item.consequence_s.toFixed(2)}s at stake` : "";
      const pr = item.per_run?.[state.runAId] || null;
      const tr = item.target_recipe || {};

      const vsBest = Number.isFinite(pr?.delta_vs_best_s)
        ? `<span class="${pr.delta_vs_best_s <= 0.01 ? "val-gain" : "val-loss"}">vs Best: <b>${fmtSigned(pr.delta_vs_best_s, 2, "s")}</b></span>`
        : "";
      const vsPrev = Number.isFinite(pr?.delta_vs_prev_s)
        ? `<span class="${pr.delta_vs_prev_s <= 0 ? "val-gain" : "val-loss"}">vs Prev: <b>${fmtSigned(pr.delta_vs_prev_s, 2, "s")}</b></span>`
        : "";
      const targetSpd = Number.isFinite(tr.entry_mph) && Number.isFinite(tr.apex_mph) && Number.isFinite(tr.exit_mph)
        ? `Target (${esc(tr.best_run_label || "Best")}): <b>${fmtMph(tr.entry_mph, 0)}→${fmtMph(tr.apex_mph, 0)}→${fmtMph(tr.exit_mph, 0)} ${u}</b>`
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
              <button class="btn btn-xs btn-primary" data-pb-ghost="${esc(item.segment_id)}" data-pb-start="${item.start_m ?? 0}" title="Pin Ghost Race sync gate to this corner entry &amp; inspect">Ghost Race Corner →</button>
            </div>
          </div>
          <div class="pb-prescription">${esc(localizeText(item.prescription || ""))}</div>
          ${item.why ? `<div class="pb-why">${esc(localizeText(item.why))}</div>` : ""}
          <div class="pb-footer mono">
            <div class="pb-run-stats">
              ${pr && Number.isFinite(pr.split_s) ? `<span>${esc(runALabel)}: <b>${pr.split_s.toFixed(2)}s</b></span>` : ""}
              ${vsPrev}
              ${vsBest}
              ${pr?.status_note ? `<span class="pill">${esc(localizeText(pr.status_note))}</span>` : ""}
            </div>
            <div>${mySpd}${mySpd && targetSpd ? " · " : ""}${targetSpd}${roomPart}</div>
          </div>
        </article>
      `;
    })
    .join("");

  el.querySelectorAll("[data-pb-ghost]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const sid = btn.dataset.pbGhost;
      setSyncOption(`seg:${sid}`, { autoCompareVideo: true });
      setSegment(sid, { jumpToEntry: true });
      activateSubtab("inspector");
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
