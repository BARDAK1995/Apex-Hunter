/**
 * Distance-Aligned Stacked Motorsport Telemetry Traces (HiDPI Canvas 2D)
 * Synchronized bands:
 *  1. Speed (mph / km/h) — Run A solid vs Run B dashed
 *  2. Time Delta Δt (s) — shaded Emerald (gain) / Coral (loss)
 *  3. Lat G & Lon G — with shaded Mechanical Brake (coral) & EV Regen (amber) zones
 *  4. Driver Inputs — Throttle %, Brake ON strip, Steering Wheel Angle (°)
 *  5. Lateral Line Offset (m) & Nearest Cone Clearance (ft/m) with near-hit threshold
 * Supports Distance vs Time X-axis, click-drag zoom, clickable segment headers, and 60fps hover sync.
 */
import {
  bus,
  clamp,
  deltaAtDist,
  distAtRunTime,
  findFirstCommonDist,
  fmtDist,
  fmtNum,
  fmtRoom,
  fmtSigned,
  fmtSignedDist,
  fmtSpeed,
  getActiveSegment,
  getCourseLength,
  getRunA,
  getRunB,
  getRunBMatchState,
  getSegments,
  getSyncAnchor,
  hasGap,
  isGapStep,
  isMetric,
  OPTIMAL_ID,
  roomUnit,
  sampleAtDist,
  setCursorDist,
  setSegment,
  setZoomRange,
  speedUnit,
  state,
} from "./store.js";
import { M_TO_FT, MPS_TO_KMH, MPS_TO_MPH } from "./measure.js";

let canvas, ctx;
let rafId = 0;
let segHeaderBoxes = [];
let dragZoom = null; // { x0, x1, d0, d1 }
let currentDomain = [0, 100]; // [minX, maxX] in meters (or seconds)

const PAD_L = 52;
const PAD_R = 14;
const PAD_T = 22; // Segment header strip
const PAD_B = 20; // Axis ticks

function cssVar(name) {
  return getComputedStyle(document.body).getPropertyValue(name).trim();
}

function getActiveBands() {
  const anchor = getSyncAnchor();
  const deltaLabel =
    state.compareSync === "ghost" && anchor.isMidCourse
      ? `Time Δ (s from ${anchor.shortLabel})`
      : "Time Δ (s)";
  const order = [
    { key: "speed", label: `Speed (${speedUnit()})`, weight: 1.2 },
    { key: "delta", label: deltaLabel, weight: 0.9 },
    { key: "accel", label: "Lat / Lon G", weight: 1.05 },
    { key: "inputs", label: "Pedal / Steer", weight: 1.05 },
    { key: "line", label: `Line / Room (${roomUnit()})`, weight: 0.95 },
  ];
  const enabled = order.filter((b) => state.channels[b.key]);
  return enabled.length ? enabled : [order[0]];
}

function getDomain(runA) {
  const maxD = getCourseLength();
  if (state.xAxisMode === "time" && runA?.dist_series?.t?.length) {
    const ts = runA.dist_series.t.filter(Number.isFinite);
    const tMin = ts.length ? ts[0] : 0;
    const tMax = ts.length ? ts[ts.length - 1] : 30;
    if (state.zoomRange) {
      const a0 = sampleAtDist(runA, state.zoomRange[0]);
      const a1 = sampleAtDist(runA, state.zoomRange[1]);
      if (Number.isFinite(a0?.t) && Number.isFinite(a1?.t) && a1.t > a0.t) {
        return [a0.t, a1.t];
      }
    }
    return [tMin, Math.max(tMin + 1, tMax)];
  }
  if (state.zoomRange) {
    return [Math.max(0, state.zoomRange[0]), Math.min(maxD, Math.max(state.zoomRange[0] + 5, state.zoomRange[1]))];
  }
  return [0, Math.max(10, maxD)];
}

function xToCoord(xVal, W) {
  const [d0, d1] = currentDomain;
  return PAD_L + ((xVal - d0) / Math.max(1e-6, d1 - d0)) * (W - PAD_L - PAD_R);
}
function screenToXVal(sx, W) {
  const [d0, d1] = currentDomain;
  const f = clamp((sx - PAD_L) / Math.max(1, W - PAD_L - PAD_R), 0, 1);
  return d0 + f * (d1 - d0);
}

function updateReadout(runA, runB) {
  const el = document.getElementById("telemetryReadout");
  if (!el) return;
  if (!runA) {
    el.textContent = "Select a run to inspect telemetry";
    return;
  }
  const sA = sampleAtDist(runA, state.cursorDist);
  const sB = runB ? sampleAtDist(runB, state.cursorDist) : null;
  if (!sA) return;

  const syncAnchor = getSyncAnchor();
  const anchor =
    state.compareSync === "ghost" && syncAnchor.isMidCourse
      ? syncAnchor.dist
      : state.zoomRange
      ? state.zoomRange[0]
      : findFirstCommonDist(runA, runB);
  const dt = runB ? deltaAtDist(runA, runB, state.cursorDist, anchor) : null;
  const dtCls = !Number.isFinite(dt) ? "" : dt < 0 ? "val-gain" : dt > 0 ? "val-loss" : "";
  const dtTag = state.compareSync === "ghost" && syncAnchor.isMidCourse ? `Δt(${syncAnchor.shortLabel})` : "Δt";

  const spdA = fmtSpeed(sA.speed_mps, 1);
  const spdB = sB ? fmtSpeed(sB.speed_mps, 1) : null;
  const spdDiff = sB && Number.isFinite(sA.speed_mps) && Number.isFinite(sB.speed_mps)
    ? fmtSigned((sA.speed_mps - sB.speed_mps) * (isMetric() ? MPS_TO_KMH : MPS_TO_MPH), 1)
    : null;

  const items = [
    `<span class="ro-item"><span class="ro-label">Dist</span><b>${fmtDist(state.cursorDist, 0)}</b></span>`,
    `<span class="ro-item"><span class="ro-label">Spd</span><b class="val-a">${spdA}</b>${spdB ? `/<span class="val-b">${spdB}</span> (${spdDiff})` : ""} ${speedUnit()}</span>`,
  ];
  if (Number.isFinite(dt)) {
    items.push(`<span class="ro-item"><span class="ro-label">${dtTag}</span><b class="${dtCls}">${fmtSigned(dt, 3, "s")}</b></span>`);
  }
  items.push(
    `<span class="ro-item"><span class="ro-label">Lat</span><b>${fmtSigned(sA.lat_g, 2, "g")}</b></span>`,
    `<span class="ro-item"><span class="ro-label">Lon</span><b>${fmtSigned(sA.lon_g, 2, "g")}</b></span>`,
    `<span class="ro-item"><span class="ro-label">Pedal</span><b>${fmtNum(sA.throttle_pct, 0)}%</b></span>`,
    `<span class="ro-item"><span class="ro-label">Brake</span><b class="${sA.brake || sA.brake_state === "mech_brake" || sA.brake_state === "trail_brake" ? "val-loss" : ""}">${sA.brake || sA.brake_state === "mech_brake" || sA.brake_state === "trail_brake" ? "ON" : (sA.brake_state === "lift_regen" || sA.brake_state === "regen" ? "REGEN" : "OFF")}</b></span>`,
    `<span class="ro-item"><span class="ro-label">Steer</span><b>${fmtSigned(sA.steer_deg, 0, "°")}</b></span>`,
  );
  if (Number.isFinite(sA.line_offset_m)) {
    items.push(`<span class="ro-item"><span class="ro-label">Line</span><b>${fmtSignedDist(sA.line_offset_m, 2)}</b></span>`);
  }
  if (Number.isFinite(sA.clearance_min_m)) {
    const cls = sA.clearance_min_m < 0.30 ? "val-loss" : sA.clearance_min_m < 0.70 ? "val-warn" : "val-gain";
    items.push(`<span class="ro-item"><span class="ro-label">Room</span><b class="${cls}">${fmtRoom(sA.clearance_min_m)}</b></span>`);
  }
  if (hasGap(runA) || hasGap(runB)) {
    items.push(`<span class="ro-item"><b style="color:var(--ink-muted)">- -</b>Interpolated</span>`);
  }
  el.innerHTML = items.join("");
}

/** Draw one trace. Steps for which isGap(k) holds are interpolated and get a thin muted dash. */
function drawTrace(g, xs, ys, isGap, xMap, yMap, color, width, dash = []) {
  const drawSteps = (gaps) => {
    g.beginPath();
    let pen = false;
    for (let k = 1; k < xs.length; k++) {
      const draws = isGap(k) === gaps && Number.isFinite(ys[k - 1]) && Number.isFinite(ys[k]);
      if (draws) {
        if (!pen) g.moveTo(xMap(xs[k - 1]), yMap(ys[k - 1]));
        g.lineTo(xMap(xs[k]), yMap(ys[k]));
      }
      pen = draws;
    }
    g.stroke();
  };
  g.save();
  g.strokeStyle = color;
  g.lineWidth = width;
  g.setLineDash(dash);
  drawSteps(false);
  g.strokeStyle = cssVar("--ink-muted");
  g.lineWidth = 1.2;
  g.setLineDash([2, 3]);
  drawSteps(true);
  g.restore();
}

function draw() {
  rafId = 0;
  if (!canvas || !ctx) return;
  const W = canvas.clientWidth;
  const H = canvas.clientHeight;
  if (W < 20 || H < 20) return;

  const dpr = window.devicePixelRatio || 1;
  if (canvas.width !== Math.round(W * dpr) || canvas.height !== Math.round(H * dpr)) {
    canvas.width = Math.round(W * dpr);
    canvas.height = Math.round(H * dpr);
  }
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

  const runA = getRunA();
  const runB = getRunB();
  const bg = cssVar("--canvas-bg") || "#0b1117";
  const gridCol = cssVar("--grid-line");
  const gridStrong = cssVar("--grid-strong");
  const inkDim = cssVar("--ink-dim");
  const colA = cssVar("--run-a");
  const colB = state.runBId === OPTIMAL_ID ? cssVar("--optimal") : cssVar("--run-b");
  const colGain = cssVar("--gain");
  const colLoss = cssVar("--loss");
  const colRegen = cssVar("--regen");

  ctx.fillStyle = bg;
  ctx.fillRect(0, 0, W, H);

  if (!runA || !runA.distance_grid_m?.length) {
    ctx.fillStyle = inkDim;
    ctx.font = "13px system-ui";
    ctx.textAlign = "center";
    ctx.fillText("No telemetry traces loaded", W / 2, H / 2);
    return;
  }

  currentDomain = getDomain(runA);
  const [domMin, domMax] = currentDomain;
  const xMap = (v) => xToCoord(v, W);

  const bands = getActiveBands();
  const totalWeight = bands.reduce((s, b) => s + b.weight, 0);
  const plotH = Math.max(60, H - PAD_T - PAD_B);
  const gapPx = 6;
  const usableH = plotH - gapPx * (bands.length - 1);

  // Extract visible indices for Run A & Run B
  const isTime = state.xAxisMode === "time";
  const getXArr = (r) => (isTime ? r.dist_series.t : r.distance_grid_m);
  const sliceVisible = (r) => {
    if (!r) return { xs: [], idxs: [] };
    const xa = getXArr(r) || [];
    const xs = [], idxs = [];
    for (let i = 0; i < xa.length; i++) {
      const v = xa[i];
      if (!Number.isFinite(v)) continue;
      if (v >= domMin - 2 && v <= domMax + 2) {
        xs.push(v);
        idxs.push(i);
      }
    }
    return { xs, idxs };
  };
  const visA = sliceVisible(runA);
  const visB = sliceVisible(runB);
  const gapA = (k) => isGapStep(runA, visA.idxs[k]);
  const gapB = (k) => isGapStep(runB, visB.idxs[k]);
  const gapEither = (k) => gapA(k) || isGapStep(runB, visA.idxs[k]);

  // 1. Segment Header Strip & Background Vertical Lines
  segHeaderBoxes = [];
  const segs = getSegments();
  const activeSeg = getActiveSegment();
  ctx.save();
  ctx.font = "600 12px Consolas, monospace";
  for (let i = 0; i < segs.length; i++) {
    const seg = segs[i];
    let x0 = seg.start_m, x1 = seg.end_m;
    if (isTime) {
      const p0 = sampleAtDist(runA, seg.start_m);
      const p1 = sampleAtDist(runA, seg.end_m);
      if (!Number.isFinite(p0?.t) || !Number.isFinite(p1?.t)) continue;
      x0 = p0.t;
      x1 = p1.t;
    }
    if (x1 < domMin || x0 > domMax) continue;
    const sx0 = Math.max(PAD_L, xMap(x0));
    const sx1 = Math.min(W - PAD_R, xMap(x1));
    const sw = sx1 - sx0;
    const isAct = activeSeg && String(activeSeg.id) === String(seg.id);

    // Subtle alternating band shading
    if (isAct) {
      ctx.fillStyle = state.theme === "dark" ? "rgba(56, 189, 248, 0.08)" : "rgba(2, 132, 199, 0.09)";
      ctx.fillRect(sx0, PAD_T, sw, plotH);
    } else if (i % 2 === 1) {
      ctx.fillStyle = state.theme === "dark" ? "rgba(255,255,255,0.018)" : "rgba(0,0,0,0.02)";
      ctx.fillRect(sx0, PAD_T, sw, plotH);
    }

    // Segment divider line
    ctx.strokeStyle = gridCol;
    ctx.beginPath();
    ctx.moveTo(sx0, PAD_T);
    ctx.lineTo(sx0, H - PAD_B);
    ctx.stroke();

    // Header pill (fit dynamically by measured pixel width!)
    if (sw >= 18) {
      ctx.fillStyle = isAct ? colA : state.theme === "dark" ? "#16212c" : "#e2e8f0";
      ctx.fillRect(sx0 + 1, 2, Math.max(0, sw - 2), PAD_T - 4);
      ctx.fillStyle = isAct ? "#04131c" : inkDim;
      ctx.textAlign = "center";
      const availW = sw - 8;
      const shortLbl = `S${i + 1}`;
      const fullLbl = `${shortLbl} ${seg.name || ""}`.trim();
      let lbl = shortLbl;
      if (ctx.measureText(fullLbl).width <= availW) {
        lbl = fullLbl;
      } else if (availW > 38) {
        let cut = fullLbl;
        while (cut.length > shortLbl.length + 2 && ctx.measureText(cut + "…").width > availW) {
          cut = cut.slice(0, -1).trimEnd();
        }
        lbl = cut.length > shortLbl.length + 1 ? `${cut}…` : shortLbl;
      }
      ctx.fillText(lbl, sx0 + sw / 2, PAD_T - 7);
      segHeaderBoxes.push({ id: seg.id, x: sx0, y: 0, w: sw, h: PAD_T });
    }
  }
  ctx.restore();

  // 2. Render Each Stacked Band
  let yCursor = PAD_T;
  const spdScale = isMetric() ? MPS_TO_KMH : MPS_TO_MPH;
  const roomScale = isMetric() ? 1 : M_TO_FT;
  const syncAnchor = getSyncAnchor();
  const anchor =
    state.compareSync === "ghost" && syncAnchor.isMidCourse
      ? syncAnchor.dist
      : state.zoomRange
      ? state.zoomRange[0]
      : findFirstCommonDist(runA, runB);

  for (const band of bands) {
    const bh = (usableH * band.weight) / totalWeight;
    const yTop = yCursor + 2;
    const yBot = yCursor + bh - 2;
    yCursor += bh + gapPx;

    // Band frame
    ctx.strokeStyle = gridCol;
    ctx.lineWidth = 1;
    ctx.strokeRect(PAD_L, yTop, W - PAD_L - PAD_R, yBot - yTop);

    // Band label
    ctx.save();
    ctx.fillStyle = inkDim;
    ctx.font = "600 12px Consolas, monospace";
    ctx.textAlign = "left";
    ctx.fillText(band.label, PAD_L + 5, yTop + 12);
    ctx.restore();

    const drawYAxis = (vMin, vMax, ticks = 3, digits = 0, zeroLine = false) => {
      const yMap = (v) => yBot - ((v - vMin) / Math.max(1e-6, vMax - vMin)) * (yBot - yTop);
      ctx.save();
      ctx.font = "12px Consolas, monospace";
      ctx.textAlign = "right";
      ctx.fillStyle = inkDim;
      for (let t = 0; t < ticks; t++) {
        const v = vMin + (t / (ticks - 1)) * (vMax - vMin);
        const py = yMap(v);
        ctx.strokeStyle = gridCol;
        ctx.beginPath();
        ctx.moveTo(PAD_L, py);
        ctx.lineTo(W - PAD_R, py);
        ctx.stroke();
        ctx.fillText(v.toFixed(digits), PAD_L - 5, clamp(py + 4, yTop + 9, yBot));
      }
      if (zeroLine && vMin < 0 && vMax > 0) {
        const py0 = yMap(0);
        ctx.strokeStyle = gridStrong;
        ctx.beginPath();
        ctx.moveTo(PAD_L, py0);
        ctx.lineTo(W - PAD_R, py0);
        ctx.stroke();
      }
      ctx.restore();
      return yMap;
    };

    ctx.save();
    ctx.beginPath();
    ctx.rect(PAD_L, yTop, W - PAD_L - PAD_R, yBot - yTop);
    ctx.clip();

    if (band.key === "speed") {
      const valsA = visA.idxs.map((i) => (Number.isFinite(runA.dist_series.speed_mps?.[i]) ? runA.dist_series.speed_mps[i] * spdScale : null));
      const valsB = visB.idxs.map((i) => (Number.isFinite(runB?.dist_series?.speed_mps?.[i]) ? runB.dist_series.speed_mps[i] * spdScale : null));
      const all = [...valsA, ...valsB].filter(Number.isFinite);
      const lo = all.length ? Math.max(0, Math.floor((Math.min(...all) - 4) / 10) * 10) : 0;
      const hi = all.length ? Math.ceil((Math.max(...all) + 4) / 10) * 10 : 70;
      const yMap = drawYAxis(lo, Math.max(lo + 10, hi), 3, 0);
      if (runB) drawTrace(ctx, visB.xs, valsB, gapB, xMap, yMap, colB, 1.6, [5, 3]);
      drawTrace(ctx, visA.xs, valsA, gapA, xMap, yMap, colA, 2.1);
    } else if (band.key === "delta") {
      if (runB) {
        const deltas = visA.idxs.map((i) => deltaAtDist(runA, runB, runA.distance_grid_m[i], anchor));
        const finite = deltas.filter(Number.isFinite);
        const bound = finite.length ? Math.max(0.15, Math.ceil(Math.max(...finite.map(Math.abs)) * 10) / 10) : 0.5;
        const yMap = drawYAxis(-bound, bound, 3, 2, true);
        const py0 = yMap(0);
        // Shaded gain/loss area
        for (let k = 1; k < visA.xs.length; k++) {
          const d0 = deltas[k - 1], d1 = deltas[k];
          if (!Number.isFinite(d0) || !Number.isFinite(d1)) continue;
          const px0 = xMap(visA.xs[k - 1]), px1 = xMap(visA.xs[k]);
          const py1 = yMap(d0), py2 = yMap(d1);
          ctx.fillStyle = (d0 + d1) / 2 <= 0 ? "rgba(16,185,129,0.22)" : "rgba(244,63,94,0.22)";
          ctx.beginPath();
          ctx.moveTo(px0, py0);
          ctx.lineTo(px0, py1);
          ctx.lineTo(px1, py2);
          ctx.lineTo(px1, py0);
          ctx.closePath();
          ctx.fill();
        }
        drawTrace(ctx, visA.xs, deltas, gapEither, xMap, yMap, state.theme === "dark" ? "#f8fafc" : "#0f172a", 1.9);
      } else {
        drawYAxis(-0.5, 0.5, 3, 1, true);
        ctx.fillStyle = inkDim;
        ctx.font = "12px Consolas, monospace";
        ctx.fillText("Select Run B to view Time Δ", PAD_L + 95, yTop + 12);
      }
    } else if (band.key === "accel") {
      const latA = visA.idxs.map((i) => runA.dist_series.lat_g?.[i] ?? null);
      const lonA = visA.idxs.map((i) => runA.dist_series.lon_g?.[i] ?? null);
      const latB = visB.idxs.map((i) => runB?.dist_series?.lat_g?.[i] ?? null);
      const yMap = drawYAxis(-1.4, 1.4, 3, 1, true);

      // Shade brake / regen zones
      for (let k = 0; k < visA.idxs.length; k++) {
        const idx = visA.idxs[k];
        const brk = runA.dist_series.brake?.[idx];
        const st = runA.dist_series.brake_state?.[idx];
        const ped = runA.dist_series.throttle_pct?.[idx] ?? 0;
        const lon = runA.dist_series.lon_g?.[idx] ?? 0;
        if (brk || st === "mech_brake" || st === "mechanical" || st === "trail_brake") {
          ctx.fillStyle = "rgba(244, 63, 94, 0.16)";
          ctx.fillRect(xMap(visA.xs[k]) - 1, yTop, 3, yBot - yTop);
        } else if (st === "lift_regen" || st === "regen" || (ped < 8 && lon < -0.14)) {
          ctx.fillStyle = "rgba(251, 146, 60, 0.13)";
          ctx.fillRect(xMap(visA.xs[k]) - 1, yTop, 3, yBot - yTop);
        }
      }
      if (runB) drawTrace(ctx, visB.xs, latB, gapB, xMap, yMap, colB, 1.2, [4, 3]);
      drawTrace(ctx, visA.xs, lonA, gapA, xMap, yMap, colRegen, 1.5);
      drawTrace(ctx, visA.xs, latA, gapA, xMap, yMap, colA, 2.0);
    } else if (band.key === "inputs") {
      // Normalized 0..100 for throttle + steering scaled to [-180..180]
      const pedalA = visA.idxs.map((i) => runA.dist_series.throttle_pct?.[i] ?? null);
      const pedalB = visB.idxs.map((i) => runB?.dist_series?.throttle_pct?.[i] ?? null);
      const steerA = visA.idxs.map((i) => {
        const w = runA.dist_series.steer_deg?.[i];
        return Number.isFinite(w) ? clamp(50 + (w / 180) * 48, 0, 100) : null;
      });
      const yMap = drawYAxis(0, 100, 3, 0);

      // Brake ON strip along top
      for (let k = 0; k < visA.idxs.length; k++) {
        if (runA.dist_series.brake?.[visA.idxs[k]]) {
          ctx.fillStyle = colLoss;
          ctx.fillRect(xMap(visA.xs[k]) - 1.5, yTop, 3, 5);
        }
      }
      if (runB) drawTrace(ctx, visB.xs, pedalB, gapB, xMap, yMap, colB, 1.2, [4, 3]);
      drawTrace(ctx, visA.xs, pedalA, gapA, xMap, yMap, colGain, 1.8);
      drawTrace(ctx, visA.xs, steerA, gapA, xMap, yMap, "#a78bfa", 1.5);
    } else if (band.key === "line") {
      // Plot lateral line offset (Run A cyan, Run B dashed amber) + overlay close cone room markers!
      const offsets = (run, vis) => vis.idxs.map((i) => {
        const d = run.dist_series.line_offset_m?.[i];
        return Number.isFinite(d) ? d * roomScale : null;
      });
      const offA = offsets(runA, visA);
      const offB = offsets(runB, visB);
      const finite = [...offA, ...offB].filter(Number.isFinite);
      const bound = finite.length ? Math.ceil(Math.max(2, ...finite.map(Math.abs)) + 0.5) : 3.0;
      const yMap = drawYAxis(-bound, bound, 3, 1, true);
      if (runB) drawTrace(ctx, visB.xs, offB, gapB, xMap, yMap, colB, 1.3, [4, 3]);
      drawTrace(ctx, visA.xs, offA, gapA, xMap, yMap, colA, 1.8);

      // Overlay cone-room dots along bottom-to-top scale (0..3.5m) wherever a cone is close
      for (let k = 0; k < visA.idxs.length; k++) {
        const clr = runA.dist_series.clearance_min_m?.[visA.idxs[k]];
        if (!Number.isFinite(clr) || clr > 3.0) continue;
        const px = xMap(visA.xs[k]);
        const py = yBot - (clamp(clr, 0, 3.0) / 3.0) * (yBot - yTop);
        ctx.fillStyle = clr < 0.30 ? colLoss : clr < 0.75 ? "#f59e0b" : "#10b981";
        ctx.beginPath();
        ctx.arc(px, py, clr < 0.30 ? 3.2 : 2.2, 0, Math.PI * 2);
        ctx.fill();
      }
    }
    ctx.restore();
  }

  // 3. Bottom X-Axis Ticks
  ctx.save();
  ctx.fillStyle = inkDim;
  ctx.font = "12px Consolas, monospace";
  ctx.textAlign = "center";
  const tickScale = isTime ? 1 : roomScale;
  const span = (domMax - domMin) * tickScale;
  const maxTicks = (W - PAD_L - PAD_R) / 62;
  const xStep = [1, 2, 5, 10, 20, 50, 100, 200, 500].find((s) => span / s <= maxTicks) ?? 1000;
  for (let v = Math.ceil((domMin * tickScale) / xStep) * xStep; v <= domMax * tickScale; v += xStep) {
    const px = xMap(v / tickScale);
    if (px < PAD_L + 14 || px > W - PAD_R - 22) continue;
    ctx.fillText(`${v} ${isTime ? "s" : roomUnit()}`, px, H - 5);
  }
  ctx.restore();

  // 4. Drag-zoom Selection Highlight
  if (dragZoom && Math.abs(dragZoom.x1 - dragZoom.x0) > 6) {
    const zx0 = Math.min(dragZoom.x0, dragZoom.x1);
    const zw = Math.abs(dragZoom.x1 - dragZoom.x0);
    ctx.fillStyle = "rgba(56, 189, 248, 0.16)";
    ctx.fillRect(zx0, PAD_T, zw, plotH);
    ctx.strokeStyle = colA;
    ctx.strokeRect(zx0, PAD_T, zw, plotH);
  }

  // 4b. Glowing Vertical SYNC Gate Marker when synced mid-course
  if (state.compareSync === "ghost" && syncAnchor.isMidCourse) {
    let syncXVal = syncAnchor.dist;
    if (isTime) {
      const sp = sampleAtDist(runA, syncAnchor.dist);
      syncXVal = Number.isFinite(sp?.t) ? sp.t : NaN;
    }
    if (Number.isFinite(syncXVal) && syncXVal >= domMin && syncXVal <= domMax) {
      const sx = xMap(syncXVal);
      ctx.save();
      ctx.strokeStyle = "#38bdf8";
      ctx.lineWidth = 1.6;
      ctx.setLineDash([5, 3]);
      ctx.beginPath();
      ctx.moveTo(sx, PAD_T);
      ctx.lineTo(sx, H - PAD_B);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.font = "700 12px Consolas, monospace";
      const lbl = "SYNC";
      const tw = ctx.measureText(lbl).width + 8;
      ctx.fillStyle = "#071622";
      ctx.strokeStyle = "#38bdf8";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.roundRect(clamp(sx - tw / 2, PAD_L, W - PAD_R - tw), PAD_T + 2, tw, 15, 3);
      ctx.fill();
      ctx.stroke();
      ctx.fillStyle = "#7dd3fc";
      ctx.textAlign = "center";
      ctx.fillText(lbl, clamp(sx, PAD_L + tw / 2, W - PAD_R - tw / 2), PAD_T + 13.5);
      ctx.restore();
    }
  }

  // 5. Synced Cursor Vertical Crosshairs (Run A solid white + Ghost Car B dashed amber/purple!)
  const matchB = runB ? getRunBMatchState(runA, runB, state.cursorDist) : null;
  const showGhostB = Boolean(
    !isTime && matchB && matchB.mode === "ghost" && Number.isFinite(matchB.distB) && Math.abs(matchB.distB - state.cursorDist) >= 0.4
  );

  if (showGhostB && matchB.distB >= domMin && matchB.distB <= domMax) {
    const bx = xMap(matchB.distB);
    ctx.save();
    ctx.strokeStyle = colB;
    ctx.lineWidth = 1.6;
    ctx.setLineDash([4, 3]);
    ctx.beginPath();
    ctx.moveTo(bx, PAD_T);
    ctx.lineTo(bx, H - PAD_B);
    ctx.stroke();
    ctx.setLineDash([]);
    // Small 'B' pill at top
    ctx.fillStyle = colB;
    ctx.beginPath();
    ctx.roundRect(bx - 7, PAD_T + 1, 14, 15, 3);
    ctx.fill();
    ctx.fillStyle = "#090d12";
    ctx.font = "800 12px Consolas, monospace";
    ctx.textAlign = "center";
    ctx.fillText("B", bx, PAD_T + 12.5);
    ctx.restore();
  }

  let cursorXVal = state.cursorDist;
  if (isTime) {
    const s = sampleAtDist(runA, state.cursorDist);
    if (Number.isFinite(s?.t)) cursorXVal = s.t;
  }
  if (cursorXVal >= domMin && cursorXVal <= domMax) {
    const cx = xMap(cursorXVal);
    ctx.save();
    ctx.strokeStyle = state.theme === "dark" ? "#ffffff" : "#0c1722";
    ctx.lineWidth = 1.5;
    ctx.beginPath();
    ctx.moveTo(cx, PAD_T);
    ctx.lineTo(cx, H - PAD_B);
    ctx.stroke();
    if (showGhostB) {
      ctx.fillStyle = colA;
      ctx.beginPath();
      ctx.roundRect(cx - 7, PAD_T + 1, 14, 15, 3);
      ctx.fill();
      ctx.fillStyle = "#04131c";
      ctx.font = "800 12px Consolas, monospace";
      ctx.textAlign = "center";
      ctx.fillText("A", cx, PAD_T + 12.5);
    }
    ctx.restore();
  }

  updateReadout(runA, runB);
}

export function scheduleTelemetryDraw() {
  if (!rafId) rafId = requestAnimationFrame(draw);
}

function updateScopeBadge() {
  const badge = document.getElementById("telemetryScopeBadge");
  const resetBtn = document.getElementById("btnResetTelemetryZoom");
  const seg = getActiveSegment();
  if (badge) {
    if (seg) badge.textContent = `${seg.name} (${fmtDist(seg.start_m)}–${fmtDist(seg.end_m)})`;
    else if (state.zoomRange) badge.textContent = `Zoom ${fmtDist(state.zoomRange[0])}–${fmtDist(state.zoomRange[1])}`;
    else badge.textContent = "Full Course";
  }
  if (resetBtn) resetBtn.hidden = !state.zoomRange && !seg;
}

export function initTelemetryView() {
  canvas = document.getElementById("telemetryCanvas");
  if (!canvas) return;
  ctx = canvas.getContext("2d");

  // X-axis toggle
  document.querySelectorAll("#xAxisPills .pill-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.xAxisMode = btn.dataset.xaxis;
      document.querySelectorAll("#xAxisPills .pill-btn").forEach((b) => b.classList.toggle("active", b === btn));
      scheduleTelemetryDraw();
    });
  });

  // Channel visibility toggles
  document.querySelectorAll("#channelToggles [data-ch]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const ch = btn.dataset.ch;
      state.channels[ch] = !state.channels[ch];
      btn.classList.toggle("active", state.channels[ch]);
      scheduleTelemetryDraw();
    });
  });

  document.getElementById("btnResetTelemetryZoom")?.addEventListener("click", () => {
    setSegment(null);
    setZoomRange(null);
  });

  // Pointer interactions: hover sync, segment header click, drag-to-zoom
  const xValToDist = (xv) => {
    if (state.xAxisMode !== "time") return xv;
    const runA = getRunA();
    const d = distAtRunTime(runA, xv);
    return Number.isFinite(d) ? d : state.cursorDist;
  };

  canvas.addEventListener("pointerdown", (ev) => {
    const rect = canvas.getBoundingClientRect();
    const sx = ev.clientX - rect.left;
    const sy = ev.clientY - rect.top;

    // Click on segment header pill
    if (sy <= PAD_T) {
      const hit = segHeaderBoxes.find((b) => sx >= b.x && sx <= b.x + b.w);
      if (hit) {
        setSegment(String(state.segmentId) === String(hit.id) ? null : hit.id, { jumpToEntry: true });
        return;
      }
    }

    const xv = screenToXVal(sx, rect.width);
    dragZoom = { x0: sx, x1: sx, d0: xValToDist(xv), d1: xValToDist(xv) };
    canvas.setPointerCapture(ev.pointerId);
  });

  canvas.addEventListener("pointermove", (ev) => {
    const rect = canvas.getBoundingClientRect();
    const sx = ev.clientX - rect.left;
    const xv = screenToXVal(sx, rect.width);
    const dist = xValToDist(xv);

    if (dragZoom) {
      dragZoom.x1 = sx;
      dragZoom.d1 = dist;
      scheduleTelemetryDraw();
      return;
    }

    if (!state.playing && sx >= PAD_L && sx <= rect.width - PAD_R) {
      setCursorDist(dist, "hover");
    }
  });

  // The browser cancels the pointer when a vertical swipe scrolls the page.
  canvas.addEventListener("pointercancel", () => {
    dragZoom = null;
    scheduleTelemetryDraw();
  });

  canvas.addEventListener("pointerup", (ev) => {
    if (!dragZoom) return;
    const rect = canvas.getBoundingClientRect();
    const sx = ev.clientX - rect.left;
    const dx = Math.abs(sx - dragZoom.x0);
    const dLo = Math.min(dragZoom.d0, dragZoom.d1);
    const dHi = Math.max(dragZoom.d0, dragZoom.d1);
    dragZoom = null;

    if (dx > 14 && dHi - dLo >= 6) {
      setZoomRange([dLo, dHi]);
    } else {
      setCursorDist(xValToDist(screenToXVal(sx, rect.width)), "telemetry");
    }
    scheduleTelemetryDraw();
  });

  canvas.addEventListener("dblclick", () => {
    setSegment(null);
    setZoomRange(null);
  });

  new ResizeObserver(scheduleTelemetryDraw).observe(canvas.parentElement);

  bus.on("bundle:loaded", () => { updateScopeBadge(); scheduleTelemetryDraw(); });
  bus.on("runs:changed", scheduleTelemetryDraw);
  bus.on("segment:changed", () => { updateScopeBadge(); scheduleTelemetryDraw(); });
  bus.on("zoom:changed", () => { updateScopeBadge(); scheduleTelemetryDraw(); });
  bus.on("cursor:changed", scheduleTelemetryDraw);
  bus.on("sync:changed", scheduleTelemetryDraw);
  bus.on("theme:changed", scheduleTelemetryDraw);
  bus.on("units:changed", () => { updateScopeBadge(); scheduleTelemetryDraw(); });
  bus.on("view:changed", () => setTimeout(scheduleTelemetryDraw, 30));
}
