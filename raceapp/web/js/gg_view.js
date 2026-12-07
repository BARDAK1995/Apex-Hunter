/**
 * Interactive G-G Friction Circle & Traction Utilization Diagram (HiDPI Canvas 2D)
 * - Concentric G rings (0.5g, 1.0g, 1.25g, 1.5g) + Event Grip Envelope ring
 * - Full-lap scatter cloud (Run B + Run A) + bright highlight for active segment
 * - Live animated cursor dot + fading 0.8s trail comet synced to cursorDist
 * - Traction Utilization %, Peak Combined G, Trail-Braking % & Quadrant breakdown
 */
import {
  bus,
  fmtNum,
  getActiveSegment,
  getRunA,
  getRunB,
  getRunBMatchDist,
  OPTIMAL_ID,
  sampleAtDist,
  state,
} from "./store.js";

let canvas, ctx;
let rafId = 0;

function cssVar(name) {
  return getComputedStyle(document.body).getPropertyValue(name).trim();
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

  const bg = cssVar("--canvas-bg") || "#0b1117";
  const gridCol = cssVar("--grid-line");
  const gridStrong = cssVar("--grid-strong");
  const inkDim = cssVar("--ink-dim");
  const colA = cssVar("--run-a");
  const colB = state.runBId === OPTIMAL_ID ? cssVar("--optimal") : cssVar("--run-b");
  const colLoss = cssVar("--loss");
  const colGain = cssVar("--gain");

  ctx.fillStyle = bg;
  ctx.fillRect(0, 0, W, H);

  const cx = W / 2;
  const cy = H / 2;
  const maxG = 1.55;
  const radius = Math.min(W, H) * 0.43;
  const gx = (lat) => cx + (lat / maxG) * radius;
  const gy = (lon) => cy + (lon / maxG) * radius; // -lon = Brake UP, +lon = Accel DOWN

  // 1. Concentric G-Rings & Crosshair Axes
  ctx.save();
  ctx.font = "10px Consolas, monospace";
  ctx.fillStyle = inkDim;
  for (const ring of [0.5, 1.0, 1.25, 1.5]) {
    const r = (ring / maxG) * radius;
    ctx.strokeStyle = ring === 1.0 ? gridStrong : gridCol;
    ctx.lineWidth = ring === 1.0 ? 1.4 : 1;
    ctx.beginPath();
    ctx.arc(cx, cy, r, 0, Math.PI * 2);
    ctx.stroke();
    ctx.fillText(`${ring.toFixed(ring === 1.25 ? 2 : 1)}g`, cx + 3, cy - r + 10);
  }

  // Event auto-calibrated grip envelope ring
  const envG = state.bundle?.event_grip_envelope?.p98_combined_g;
  if (Number.isFinite(envG) && envG > 0.3 && envG <= 2.0) {
    ctx.strokeStyle = "rgba(192, 132, 252, 0.55)";
    ctx.lineWidth = 1.3;
    ctx.setLineDash([4, 4]);
    ctx.beginPath();
    ctx.arc(cx, cy, (envG / maxG) * radius, 0, Math.PI * 2);
    ctx.stroke();
    ctx.setLineDash([]);
  }

  // Axes
  ctx.strokeStyle = gridStrong;
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.moveTo(cx - radius, cy);
  ctx.lineTo(cx + radius, cy);
  ctx.moveTo(cx, cy - radius);
  ctx.lineTo(cx, cy + radius);
  ctx.stroke();

  // Labels (driver-felt G-ball convention matching video HUD & MP4s: BRAKE top, ACCEL bottom)
  ctx.textAlign = "center";
  ctx.fillStyle = colLoss;
  ctx.fillText("BRAKE", cx, cy - radius - 5);
  ctx.fillStyle = colGain;
  ctx.fillText("ACCEL", cx, cy + radius + 12);
  ctx.fillStyle = inkDim;
  ctx.textAlign = "right";
  ctx.fillText("LEFT", cx - radius - 5, cy + 3);
  ctx.textAlign = "left";
  ctx.fillText("RIGHT", cx + radius + 5, cy + 3);
  ctx.restore();

  const runA = getRunA();
  const runB = getRunB();
  const activeSeg = getActiveSegment();
  const segOnly = state.ggScope === "segment" && Boolean(activeSeg);

  const plotCloud = (run, color, alphaAll, alphaSeg, dotR) => {
    if (!run?.dist_series?.lat_g?.length) return;
    const lat = run.dist_series.lat_g;
    const lon = run.dist_series.lon_g;
    const grid = run.distance_grid_m;
    ctx.save();
    for (let i = 0; i < lat.length; i++) {
      const lx = lat[i], ly = lon[i];
      if (!Number.isFinite(lx) || !Number.isFinite(ly)) continue;
      const inSeg = activeSeg && grid[i] >= activeSeg.start_m && grid[i] <= activeSeg.end_m;
      if (segOnly && !inSeg) continue;
      ctx.globalAlpha = activeSeg ? (inSeg ? alphaSeg : alphaAll * 0.35) : alphaAll;
      ctx.fillStyle = color;
      ctx.beginPath();
      ctx.arc(gx(lx), gy(ly), inSeg ? dotR + 0.6 : dotR, 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.restore();
  };

  if (runB) plotCloud(runB, colB, 0.32, 0.68, 1.7);
  if (runA) plotCloud(runA, colA, 0.42, 0.84, 1.9);

  // 1b. Friction Envelope Polygons (36-bin outer boundary from gg_stats.envelope_xy)
  const drawEnvelope = (run, color, dash, fillAlpha) => {
    const env = run?.gg_stats?.envelope_xy;
    if (!Array.isArray(env) || env.length < 3) return;
    // Ignore empty angular bins at (0, 0) so no sharp wedge spikes back to the origin
    const pts = env.filter((pt) => pt && Number.isFinite(pt[0]) && Number.isFinite(pt[1]) && Math.hypot(pt[0], pt[1]) >= 0.08);
    if (pts.length < 3) return;
    ctx.save();
    ctx.beginPath();
    pts.forEach((pt, idx) => {
      const px = gx(pt[0]), py = gy(pt[1]);
      if (idx === 0) ctx.moveTo(px, py); else ctx.lineTo(px, py);
    });
    ctx.closePath();
    if (fillAlpha > 0) {
      ctx.fillStyle = color;
      ctx.globalAlpha = fillAlpha;
      ctx.fill();
    }
    ctx.globalAlpha = 0.85;
    ctx.strokeStyle = color;
    ctx.lineWidth = 1.5;
    ctx.setLineDash(dash);
    ctx.stroke();
    ctx.restore();
  };
  if (!segOnly) {
    if (runB) drawEnvelope(runB, colB, [5, 3], 0.04);
    if (runA) drawEnvelope(runA, colA, [], 0.08);
  }

  // 2. Live 0.8s Comet Trail + Animated Cursor Dot (Run A + Ghost Car B)
  const drawComet = (run, color, isPrimary, distM) => {
    if (!run) return;
    const cur = sampleAtDist(run, distM);
    if (!cur || !Number.isFinite(cur.lat_g) || !Number.isFinite(cur.lon_g)) return;

    // Build trail from time_series (preferred 36Hz) or dist_series
    const trail = [];
    const ts = run.time_series;
    if (Array.isArray(ts?.t) && ts.t.length && Number.isFinite(cur.t)) {
      const tEnd = cur.t;
      const tStart = tEnd - 0.85;
      for (let i = 0; i < ts.t.length; i++) {
        if (ts.t[i] >= tStart && ts.t[i] <= tEnd) {
          const lx = ts.lat_g?.[i], ly = ts.lon_g?.[i];
          if (Number.isFinite(lx) && Number.isFinite(ly)) {
            trail.push([lx, ly, (ts.t[i] - tStart) / 0.85]);
          }
        }
      }
    } else {
      const dStart = Math.max(0, distM - 16);
      const grid = run.distance_grid_m;
      for (let i = 0; i < grid.length; i++) {
        if (grid[i] >= dStart && grid[i] <= distM) {
          const lx = run.dist_series.lat_g?.[i], ly = run.dist_series.lon_g?.[i];
          if (Number.isFinite(lx) && Number.isFinite(ly)) {
            trail.push([lx, ly, (grid[i] - dStart) / Math.max(1, distM - dStart)]);
          }
        }
      }
    }

    ctx.save();
    for (let i = 1; i < trail.length; i++) {
      const [x0, y0] = trail[i - 1];
      const [x1, y1, age] = trail[i];
      ctx.strokeStyle = color;
      ctx.globalAlpha = Math.max(0.1, age * (isPrimary ? 0.9 : 0.6));
      ctx.lineWidth = isPrimary ? 2.6 : 1.8;
      ctx.beginPath();
      ctx.moveTo(gx(x0), gy(y0));
      ctx.lineTo(gx(x1), gy(y1));
      ctx.stroke();
    }
    ctx.globalAlpha = 1;
    const px = gx(cur.lat_g);
    const py = gy(cur.lon_g);
    ctx.fillStyle = color;
    ctx.beginPath();
    ctx.arc(px, py, isPrimary ? 5.5 : 4.2, 0, Math.PI * 2);
    ctx.fill();
    ctx.strokeStyle = "#ffffff";
    ctx.lineWidth = isPrimary ? 2 : 1.2;
    ctx.stroke();
    ctx.restore();
  };

  if (runB) drawComet(runB, colB, false, getRunBMatchDist(runA, runB, state.cursorDist));
  if (runA) drawComet(runA, colA, true, state.cursorDist);

  renderGGStats(runA, runB);
}

function renderGGStats(runA, runB) {
  const el = document.getElementById("ggStatsGrid");
  if (!el) return;
  if (!runA) {
    el.innerHTML = "";
    return;
  }
  const activeSeg = getActiveSegment();
  const segA = activeSeg ? runA.segmentMap?.get(String(activeSeg.id)) : null;
  const segB = activeSeg && runB ? runB.segmentMap?.get(String(activeSeg.id)) : null;

  const ggA = runA.gg_stats || {};
  const ggB = runB?.gg_stats || {};
  const useSeg = state.ggScope === "segment" && segA;

  const peakG = useSeg ? segA.peak_combined_g : ggA.peak_combined_g;
  const peakGB = useSeg ? segB?.peak_combined_g : ggB.peak_combined_g;
  const utilA = useSeg ? segA.traction_util_pct : ggA.traction_util_pct;
  const utilB = useSeg ? segB?.traction_util_pct : ggB.traction_util_pct;
  const trailA = ggA.trail_brake_pct;
  const trailB = ggB.trail_brake_pct;
  const curA = sampleAtDist(runA, state.cursorDist);
  const liveG = curA && Number.isFinite(curA.combined_g) ? curA.combined_g : null;

  el.innerHTML = `
    <div class="gg-stat-box">
      <div class="gg-stat-label">Live Combined G</div>
      <div class="gg-stat-val val-a">${fmtNum(liveG, 2)} g</div>
    </div>
    <div class="gg-stat-box">
      <div class="gg-stat-label">${useSeg ? "Seg" : "Peak"} Combined G</div>
      <div class="gg-stat-val">${fmtNum(peakG, 2)} g ${Number.isFinite(peakGB) ? `<span class="val-b">/ ${fmtNum(peakGB, 2)}</span>` : ""}</div>
    </div>
    <div class="gg-stat-box">
      <div class="gg-stat-label">Traction Utilization</div>
      <div class="gg-stat-val val-gain">${fmtNum(utilA, 0)}% ${Number.isFinite(utilB) ? `<span class="val-b">/ ${fmtNum(utilB, 0)}%</span>` : ""}</div>
    </div>
    <div class="gg-stat-box">
      <div class="gg-stat-label">Trail-Brake Blend</div>
      <div class="gg-stat-val">${fmtNum(trailA, 1)}% ${Number.isFinite(trailB) ? `<span class="val-b">/ ${fmtNum(trailB, 1)}%</span>` : ""}</div>
    </div>
  `;
}

export function scheduleGGDraw() {
  if (!rafId) rafId = requestAnimationFrame(draw);
}

export function initGGView() {
  canvas = document.getElementById("ggCanvas");
  if (!canvas) return;
  ctx = canvas.getContext("2d");

  document.querySelectorAll("#ggScopePills .pill-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.ggScope = btn.dataset.ggscope;
      document.querySelectorAll("#ggScopePills .pill-btn").forEach((b) => b.classList.toggle("active", b === btn));
      scheduleGGDraw();
    });
  });

  new ResizeObserver(scheduleGGDraw).observe(canvas.parentElement);

  bus.on("bundle:loaded", scheduleGGDraw);
  bus.on("runs:changed", scheduleGGDraw);
  bus.on("segment:changed", scheduleGGDraw);
  bus.on("cursor:changed", scheduleGGDraw);
  bus.on("sync:changed", scheduleGGDraw);
  bus.on("theme:changed", scheduleGGDraw);
  bus.on("view:changed", () => setTimeout(scheduleGGDraw, 30));
}
