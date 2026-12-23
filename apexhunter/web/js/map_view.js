/**
 * High-Precision Interactive Course Map (HiDPI Canvas 2D)
 * - Wheel and pinch zoom, drag pan, and Fit / Segment / Follow-Car camera modes
 * - Mapped cones (upright, pointer with direction arrow, start/finish gates, corridor boundaries)
 * - Clickable cones -> Camera Evidence Popover + Jump Video
 * - True-scale Tesla Model 3 oriented footprint (4.720 m x 1.849 m)
 * - Live left/right car-to-cone clearance whiskers ("how much room there is")
 * - Multi-run racing lines colored by Speed / Time Delta / Braking & Regen / Lateral G / Clearance
 * - Interactive Start/Finish Gate Tuner (drag or drop at cursor -> Save & Recompute)
 */
import {
  apiFetch,
  bus,
  clamp,
  deltaAtDist,
  fmtDist,
  fmtRoom,
  fmtSpeed,
  followProcessing,
  getActiveSegment,
  getRunA,
  getRunB,
  getRunBMatchState,
  getSegments,
  getSyncAnchor,
  hasGap,
  hasLocalClip,
  isGapStep,
  isMetric,
  OPTIMAL_ID,
  pinSyncHere,
  roomUnit,
  sampleAtDist,
  setCursorDist,
  setSegment,
  showToast,
  state,
} from "./store.js";
import { M_TO_FT } from "./measure.js";

// Tesla Model 3 dimensions (meters)
const CAR_LENGTH_M = 4.720;

let canvas, ctx;
let cam = { cx: 0, cy: 0, scale: 2.0, userTransformed: false };
let dragging = false;
let dragMoved = false;
let dragStart = { x: 0, y: 0, cx: 0, cy: 0 };
let pinch = null; // { span, scale, world } at the moment the second finger lands
const pointers = new Map(); // pressed pointers by id, in canvas pixels
let draggingGate = null; // "start_gate" | "finish_gate"
let screenCones = [];
let screenSegments = [];
let screenGates = [];
let rafId = 0;

function cssVar(name) {
  return getComputedStyle(document.body).getPropertyValue(name).trim();
}

function getCourseBounds(onlySegment = false) {
  const pts = [];
  const runA = getRunA();
  const runB = getRunB();
  const seg = onlySegment ? getActiveSegment() : null;

  const pushRun = (r) => {
    if (!r?.dist_series?.x?.length) return;
    const g = r.distance_grid_m;
    const xs = r.dist_series.x;
    const ys = r.dist_series.y;
    for (let i = 0; i < xs.length; i++) {
      if (seg && (g[i] < seg.start_m - 12 || g[i] > seg.end_m + 12)) continue;
      if (Number.isFinite(xs[i]) && Number.isFinite(ys[i])) pts.push([xs[i], ys[i]]);
    }
  };
  pushRun(runA);
  pushRun(runB);

  if (!seg) {
    const course = state.bundle?.course;
    if (Array.isArray(course?.centerline_xy)) {
      for (const pt of course.centerline_xy) {
        if (pt && Number.isFinite(pt[0]) && Number.isFinite(pt[1])) pts.push([pt[0], pt[1]]);
      }
    } else if (Array.isArray(course?.east_m) && Array.isArray(course?.north_m)) {
      for (let i = 0; i < course.east_m.length; i++) {
        pts.push([course.east_m[i], course.north_m[i]]);
      }
    }
    for (const c of state.bundle?.cones || []) {
      if (Number.isFinite(c.x) && Number.isFinite(c.y)) pts.push([c.x, c.y]);
    }
  }
  if (!pts.length) return [-50, 50, -30, 30];
  let xmin = Infinity, xmax = -Infinity, ymin = Infinity, ymax = -Infinity;
  for (const [x, y] of pts) {
    if (x < xmin) xmin = x;
    if (x > xmax) xmax = x;
    if (y < ymin) ymin = y;
    if (y > ymax) ymax = y;
  }
  return [xmin, xmax, ymin, ymax];
}

function fitMapToBounds(onlySegment = false) {
  if (!canvas) return;
  const W = canvas.clientWidth || 640;
  const H = canvas.clientHeight || 380;
  const [xmin, xmax, ymin, ymax] = getCourseBounds(onlySegment);
  const dx = Math.max(12, xmax - xmin);
  const dy = Math.max(12, ymax - ymin);
  cam.cx = (xmin + xmax) / 2;
  cam.cy = (ymin + ymax) / 2;
  cam.scale = Math.min((W - 64) / dx, (H - 64) / dy);
  cam.userTransformed = false;
  scheduleDraw();
}

function worldToScreen(wx, wy, W, H) {
  return [W / 2 + (wx - cam.cx) * cam.scale, H / 2 - (wy - cam.cy) * cam.scale];
}
function screenToWorld(sx, sy, W, H) {
  return [cam.cx + (sx - W / 2) / cam.scale, cam.cy - (sy - H / 2) / cam.scale];
}

// Color ramp helpers
function lerpRgb(c1, c2, t) {
  const f = clamp(t, 0, 1);
  const r = Math.round(c1[0] + (c2[0] - c1[0]) * f);
  const g = Math.round(c1[1] + (c2[1] - c1[1]) * f);
  const b = Math.round(c1[2] + (c2[2] - c1[2]) * f);
  return `rgb(${r},${g},${b})`;
}

function speedColor(mps, vmin, vmax) {
  const t = clamp((mps - vmin) / Math.max(2, vmax - vmin), 0, 1);
  if (t < 0.5) return lerpRgb([244, 63, 94], [245, 158, 11], t * 2);
  return lerpRgb([245, 158, 11], [16, 185, 129], (t - 0.5) * 2);
}

function latGColor(latG) {
  const a = clamp(Math.abs(latG) / 1.25, 0, 1);
  if (a < 0.5) return lerpRgb([56, 189, 248], [245, 158, 11], a * 2);
  return lerpRgb([245, 158, 11], [244, 63, 94], (a - 0.5) * 2);
}

function brakeColor(lonG, brakeFlag, brakeState) {
  if (brakeFlag || brakeState === "mech_brake" || brakeState === "mechanical" || brakeState === "trail_brake" || lonG < -0.35) {
    return "#f43f5e"; // Mechanical braking
  }
  if (brakeState === "lift_regen" || brakeState === "regen" || lonG < -0.10) {
    return "#fb923c"; // EV regen decel
  }
  if (lonG > 0.12) return "#10b981"; // Acceleration
  return "#64748b"; // Coast / steady
}

function clearanceColor(clrM) {
  if (!Number.isFinite(clrM)) return "#38bdf8";
  if (clrM < 0.30) return "#f43f5e"; // Near-hit!
  if (clrM < 0.70) return "#f59e0b"; // Tight
  if (clrM < 1.30) return "#10b981"; // Good tight line
  return "#38bdf8";                  // Plenty of room
}

function getConeSlamQa() {
  const qa = state.bundle?.cone_slam_qa || state.bundle?.cone_slam || null;
  if (!qa || typeof qa !== "object") return null;
  if (qa.applied === false || qa.enabled === false || qa.skipped === true) return null;
  if (qa.status && !["locked", "ok", "applied"].includes(String(qa.status).toLowerCase())) return null;
  return qa;
}

function pickNum(obj, keys) {
  if (!obj) return null;
  for (const k of keys) {
    const v = obj[k];
    if (typeof v === "number" && Number.isFinite(v)) return v;
  }
  return null;
}

function updateSlamBadge() {
  const el = document.getElementById("mapSlamBadge");
  if (!el) return;
  const qa = getConeSlamQa();
  if (!qa) {
    el.hidden = true;
    return;
  }
  el.hidden = false;
  const scBefore = pickNum(qa, ["cone_scatter_before_m", "scatter_before_m", "median_scatter_before_m"]);
  const scAfter = pickNum(qa, ["cone_scatter_after_m", "scatter_after_m", "median_scatter_after_m"]);
  const hoBefore = pickNum(qa, ["heldout_reproj_before_m", "heldout_residual_before_m", "held_out_residual_before_m"]);
  const hoAfter = pickNum(qa, ["heldout_reproj_after_m", "heldout_residual_after_m", "held_out_residual_after_m"]);
  const sideBefore = pickNum(qa, ["side_cam_lat_before_m"]);
  const sideAfter = pickNum(qa, ["side_cam_lat_after_m"]);
  const rmsShift = pickNum(qa, ["pose_shift_rms_m", "rms_pose_shift_m", "rms_shift_m"]);
  const maxShift = pickNum(qa, ["pose_shift_max_m", "max_pose_shift_m", "max_shift_m"]);
  const stepMax = pickNum(qa, ["max_kinematic_step_err_m", "max_step_err_m", "kinematic_step_max_m"]);

  const parts = ["Visual-Inertial Cone-SLAM Locked"];
  if (scBefore != null && scAfter != null) parts.push(`Cone scatter: ${fmtDist(scBefore, 2)} → ${fmtDist(scAfter, 2)}`);
  if (hoBefore != null && hoAfter != null) parts.push(`Held-out reproj: ${fmtDist(hoBefore, 2)} → ${fmtDist(hoAfter, 2)}`);
  if (sideBefore != null && sideAfter != null) parts.push(`Side-cam lat: ${fmtDist(sideBefore, 2)} → ${fmtDist(sideAfter, 2)}`);
  if (rmsShift != null) parts.push(`Drift corrected: ${fmtDist(rmsShift, 2)} RMS${maxShift != null ? ` (${fmtDist(maxShift, 2)} max)` : ""}`);
  if (stepMax != null) parts.push(`Kinematic step err: ${fmtDist(stepMax, 3)}`);
  el.title = parts.join(" · ");
}

function updateLegend() {
  const el = document.getElementById("mapLegend");
  if (!el) return;
  const mode = state.mapColorBy;
  let grad = "";
  if (mode === "speed") {
    grad = `<span>Speed: Slow <i class="legend-grad" style="background:linear-gradient(90deg,#f43f5e,#f59e0b,#10b981)"></i> Fast</span>`;
  } else if (mode === "delta") {
    grad = `<span>Δ vs B: <b style="color:#10b981">A Faster</b> · <b style="color:#f43f5e">A Slower</b></span>`;
  } else if (mode === "brake") {
    grad = `<span><b style="color:#f43f5e">Brake</b> · <b style="color:#fb923c">EV Regen</b> · <b style="color:#10b981">Accel</b></span>`;
  } else if (mode === "lat_g") {
    grad = `<span>Lat G: 0g <i class="legend-grad" style="background:linear-gradient(90deg,#38bdf8,#f59e0b,#f43f5e)"></i> 1.25g+</span>`;
  } else {
    const [close, tight] = isMetric() ? ["0.3 m", "0.7–1.3 m"] : ["1 ft", "2–4 ft"];
    grad = `<span>Room: <b style="color:#f43f5e">&lt;${close} Hit Risk</b> · <b style="color:#10b981">${tight} Tight</b> · <b style="color:#38bdf8">Open</b></span>`;
  }
  let diagLegend = "";
  if (state.showRawGps) {
    const runA = getRunA();
    const hasSlam = Boolean(getConeSlamQa());
    const hasGpsImu = Boolean(runA?.time_series?.gps_x?.length || runA?.dist_series?.gps_x?.length);
    if (hasSlam && hasGpsImu) {
      diagLegend = `<span><b>━━</b> Cone-SLAM</span><span><b style="color:#a855f7">- -</b> GPS+IMU</span><span><b style="color:#f43f5e">···</b> Raw GPS</span>`;
    } else if (hasGpsImu) {
      diagLegend = `<span><b style="color:#a855f7">- -</b> GPS+IMU</span><span><b style="color:#f43f5e">···</b> Raw GPS</span>`;
    } else {
      diagLegend = `<span><b style="color:#f43f5e">···</b> Raw GPS</span>`;
    }
  }
  const gapLegend = hasGap(getRunA()) || hasGap(getRunB())
    ? `<span><b style="color:var(--ink-muted)">···</b> Interpolated</span>`
    : "";
  el.innerHTML = `${grad}<span><b style="color:var(--run-b)">- -</b> Run B</span>${gapLegend}<span><b style="color:var(--cone)">▲</b> Cones</span>${diagLegend}`;
}

/** Stroke a run's line, either its measured or its interpolated stretches. */
function strokeLine(runData, gaps, W, H) {
  const { x, y } = runData.dist_series;
  ctx.beginPath();
  let pen = false;
  for (let i = 1; i < x.length; i++) {
    const draws = isGapStep(runData, i) === gaps && [x[i - 1], y[i - 1], x[i], y[i]].every(Number.isFinite);
    if (draws) {
      if (!pen) ctx.moveTo(...worldToScreen(x[i - 1], y[i - 1], W, H));
      ctx.lineTo(...worldToScreen(x[i], y[i], W, H));
    }
    pen = draws;
  }
  ctx.stroke();
}

function drawCarFootprint(g, x, y, headingDeg, W, H, style) {
  if (!Number.isFinite(x) || !Number.isFinite(y) || !Number.isFinite(headingDeg)) return;
  const [sx, sy] = worldToScreen(x, y, W, H);
  const rad = (headingDeg * Math.PI) / 180;
  // Minimum pixel visibility even when zoomed far out
  const pxL = Math.max(12, CAR_LENGTH_M * cam.scale);
  const pxW = Math.max(5.5, 1.849 * cam.scale);
  const pxMirrorW = Math.max(pxW + 2, 2.089 * cam.scale);
  const halfL = pxL / 2;
  const halfW = pxW / 2;
  const halfMW = pxMirrorW / 2;

  g.save();
  g.translate(sx, sy);
  g.rotate(rad); // 0 = North (-Y on screen), +CW = East (+X on screen)

  // Car body rounded rectangle
  const r = Math.min(4, halfW * 0.45);
  g.beginPath();
  g.roundRect(-halfW, -halfL, pxW, pxL, r);
  g.fillStyle = style.fill;
  g.fill();
  g.lineWidth = style.lineWidth;
  g.strokeStyle = style.stroke;
  g.stroke();

  // Mirror bumps around x_body = +0.65m (near front A-pillar)
  if (cam.scale >= 2.2) {
    const mirrorY = -halfL * 0.28;
    const mh = Math.max(2, 0.22 * cam.scale);
    g.fillStyle = style.stroke;
    g.fillRect(-halfMW, mirrorY - mh / 2, halfMW - halfW + 1, mh);
    g.fillRect(halfW - 1, mirrorY - mh / 2, halfMW - halfW + 1, mh);
  }

  // Front windshield / nose direction indicator
  g.beginPath();
  g.moveTo(0, -halfL + 1.5);
  g.lineTo(-halfW * 0.55, -halfL * 0.25);
  g.lineTo(halfW * 0.55, -halfL * 0.25);
  g.closePath();
  g.fillStyle = style.nose;
  g.fill();
  g.restore();
}

function drawGateLine(g, gate, label, color, W, H, isDraggable, reservedBoxes = null) {
  if (!gate || !Number.isFinite(gate.east_m) || !Number.isFinite(gate.north_m)) return;
  const hRad = Number.isFinite(gate.heading_rad) ? gate.heading_rad : 0;
  // Normal perpendicular to travel heading
  const nx = Math.cos(hRad);
  const ny = -Math.sin(hRad);
  const halfSpan = 7.0;
  const [ax, ay] = worldToScreen(gate.east_m - nx * halfSpan, gate.north_m - ny * halfSpan, W, H);
  const [bx, by] = worldToScreen(gate.east_m + nx * halfSpan, gate.north_m + ny * halfSpan, W, H);
  const [cx, cy] = worldToScreen(gate.east_m, gate.north_m, W, H);

  g.save();
  g.strokeStyle = color;
  g.lineWidth = isDraggable ? 3.5 : 2.5;
  g.beginPath();
  g.moveTo(ax, ay);
  g.lineTo(bx, by);
  g.stroke();

  // Gate end-posts
  for (const [px, py] of [[ax, ay], [bx, by]]) {
    g.fillStyle = color;
    g.beginPath();
    g.arc(px, py, isDraggable ? 4.5 : 3, 0, Math.PI * 2);
    g.fill();
  }
  if (isDraggable) {
    g.fillStyle = "#ffffff";
    g.strokeStyle = color;
    g.lineWidth = 2;
    g.beginPath();
    g.arc(cx, cy, 7, 0, Math.PI * 2);
    g.fill();
    g.stroke();
  }

  g.font = "700 12px Consolas, monospace";
  const tw = g.measureText(label).width + 10;
  const th = 16;
  const topY = Math.max(6, cy - (label === "FINISH" ? 30 : 24));
  const boxX = clamp(cx - tw / 2, 6, Math.max(6, W - tw - 6));
  g.fillStyle = "rgba(10,15,20,0.88)";
  g.beginPath();
  g.roundRect(boxX, topY, tw, th, 4);
  g.fill();
  g.fillStyle = color;
  g.textAlign = "center";
  g.textBaseline = "middle";
  g.fillText(label, boxX + tw / 2, topY + th / 2 + 0.5);
  g.restore();

  if (reservedBoxes) reservedBoxes.push({ x: boxX - 4, y: topY - 4, w: tw + 8, h: th + 8 });
  screenGates.push({ key: label.toLowerCase().includes("start") ? "start_gate" : "finish_gate", cx, cy, r: 16 });
}

function draw() {
  rafId = 0;
  if (!canvas || !ctx) return;
  const W = canvas.clientWidth;
  const H = canvas.clientHeight;
  if (W < 10 || H < 10) return;

  const dpr = window.devicePixelRatio || 1;
  if (canvas.width !== Math.round(W * dpr) || canvas.height !== Math.round(H * dpr)) {
    canvas.width = Math.round(W * dpr);
    canvas.height = Math.round(H * dpr);
  }
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

  const runA = getRunA();
  const runB = getRunB();
  const sA = runA ? sampleAtDist(runA, state.cursorDist) : null;
  const matchB = runB ? getRunBMatchState(runA, runB, state.cursorDist) : null;
  const sB = runB && matchB ? sampleAtDist(runB, matchB.distB) : null;
  const syncAnchor = getSyncAnchor();

  // Follow-car camera tracking
  if (state.mapCameraMode === "follow" && sA && Number.isFinite(sA.x) && Number.isFinite(sA.y)) {
    cam.cx = sA.x;
    cam.cy = sA.y;
    if (!cam.userTransformed) cam.scale = Math.max(W / 65, 5.5);
  }

  ctx.fillStyle = cssVar("--canvas-bg") || "#0b1117";
  ctx.fillRect(0, 0, W, H);

  // Adaptive grid with round steps in the chosen unit
  const unitM = isMetric() ? 1 : 1 / M_TO_FT;
  const rawGrid = 70 / Math.max(0.1, cam.scale) / unitM;
  const pow10 = 10 ** Math.floor(Math.log10(rawGrid));
  const gridStep = rawGrid / pow10 < 2 ? pow10 : rawGrid / pow10 < 5 ? pow10 * 2 : pow10 * 5;
  const step = gridStep * unitM;
  const [wLeft, wTop] = screenToWorld(0, 0, W, H);
  const [wRight, wBot] = screenToWorld(W, H, W, H);

  ctx.strokeStyle = cssVar("--grid-line");
  ctx.lineWidth = 1;
  ctx.beginPath();
  for (let gx = Math.floor(wLeft / step) * step; gx <= wRight; gx += step) {
    const [sx] = worldToScreen(gx, 0, W, H);
    ctx.moveTo(sx, 0);
    ctx.lineTo(sx, H);
  }
  for (let gy = Math.floor(wBot / step) * step; gy <= wTop; gy += step) {
    const [, sy] = worldToScreen(0, gy, W, H);
    ctx.moveTo(0, sy);
    ctx.lineTo(W, sy);
  }
  ctx.stroke();

  // 1. Course Corridor Envelope Shading
  const corridor = state.bundle?.corridor || state.bundle?.course;
  const leftXY = corridor?.left_xy || corridor?.envelope_left_xy;
  const rightXY = corridor?.right_xy || corridor?.envelope_right_xy;
  if (state.showCones && Array.isArray(leftXY) && Array.isArray(rightXY) && leftXY.length >= 2 && rightXY.length >= 2) {
    ctx.save();
    ctx.beginPath();
    let started = false;
    for (const pt of leftXY) {
      if (!pt || !Number.isFinite(pt[0]) || !Number.isFinite(pt[1])) continue;
      const [sx, sy] = worldToScreen(pt[0], pt[1], W, H);
      if (!started) { ctx.moveTo(sx, sy); started = true; } else ctx.lineTo(sx, sy);
    }
    for (let i = rightXY.length - 1; i >= 0; i--) {
      const pt = rightXY[i];
      if (!pt || !Number.isFinite(pt[0]) || !Number.isFinite(pt[1])) continue;
      const [sx, sy] = worldToScreen(pt[0], pt[1], W, H);
      ctx.lineTo(sx, sy);
    }
    ctx.closePath();
    ctx.fillStyle = state.theme === "dark" ? "rgba(56, 189, 248, 0.055)" : "rgba(2, 132, 199, 0.075)";
    ctx.fill();
    ctx.strokeStyle = state.theme === "dark" ? "rgba(148, 178, 204, 0.18)" : "rgba(15, 23, 42, 0.16)";
    ctx.lineWidth = 1;
    ctx.setLineDash([4, 4]);
    ctx.stroke();
    ctx.restore();
  }

  // 2. Highlight Active Segment Band along Centerline
  const activeSeg = getActiveSegment();
  if (activeSeg && runA?.dist_series?.x?.length) {
    const g = runA.distance_grid_m;
    const xs = runA.dist_series.x;
    const ys = runA.dist_series.y;
    ctx.save();
    ctx.strokeStyle = state.theme === "dark" ? "rgba(56, 189, 248, 0.22)" : "rgba(2, 132, 199, 0.22)";
    ctx.lineWidth = Math.max(12, 3.2 * cam.scale);
    ctx.lineCap = "round";
    ctx.lineJoin = "round";
    ctx.beginPath();
    let move = true;
    for (let i = 0; i < g.length; i++) {
      if (g[i] < activeSeg.start_m || g[i] > activeSeg.end_m) { move = true; continue; }
      if (!Number.isFinite(xs[i]) || !Number.isFinite(ys[i])) { move = true; continue; }
      const [sx, sy] = worldToScreen(xs[i], ys[i], W, H);
      if (move) { ctx.moveTo(sx, sy); move = false; } else ctx.lineTo(sx, sy);
    }
    ctx.stroke();
    ctx.restore();
  }

  // 3. Optional Pre-SLAM GPS+IMU & Raw GPS Diagnostic Overlays (comparing against solid Cone-SLAM line)
  if (state.showRawGps) {
    const gx = runA?.time_series?.gps_x?.length ? runA.time_series.gps_x : runA?.dist_series?.gps_x;
    const gy = runA?.time_series?.gps_y?.length ? runA.time_series.gps_y : runA?.dist_series?.gps_y;
    if (gx?.length && gy?.length) {
      ctx.save();
      ctx.strokeStyle = state.theme === "dark" ? "rgba(192, 132, 252, 0.65)" : "rgba(147, 51, 234, 0.58)";
      ctx.lineWidth = 1.9;
      ctx.setLineDash([7, 4]);
      ctx.beginPath();
      let move = true;
      for (let i = 0; i < gx.length; i++) {
        if (!Number.isFinite(gx[i]) || !Number.isFinite(gy[i])) { move = true; continue; }
        if (!move && i > 0 && Math.hypot(gx[i] - gx[i - 1], gy[i] - gy[i - 1]) > 15) { move = true; }
        const [sx, sy] = worldToScreen(gx[i], gy[i], W, H);
        if (move) { ctx.moveTo(sx, sy); move = false; } else ctx.lineTo(sx, sy);
      }
      ctx.stroke();
      ctx.restore();
    }
    if (runA?.time_series?.raw_x?.length) {
      const rx = runA.time_series.raw_x;
      const ry = runA.time_series.raw_y;
      ctx.save();
      ctx.strokeStyle = "rgba(244, 63, 94, 0.48)";
      ctx.lineWidth = 1.4;
      ctx.setLineDash([2.5, 3.5]);
      ctx.beginPath();
      let move = true;
      for (let i = 0; i < rx.length; i++) {
        if (!Number.isFinite(rx[i]) || !Number.isFinite(ry[i])) { move = true; continue; }
        const [sx, sy] = worldToScreen(rx[i], ry[i], W, H);
        if (move) { ctx.moveTo(sx, sy); move = false; } else ctx.lineTo(sx, sy);
      }
      ctx.stroke();
      ctx.restore();
    }
  }

  // 4. Run B Trajectory (dashed amber/purple reference line)
  if (runB?.dist_series?.x?.length) {
    ctx.save();
    ctx.strokeStyle = state.runBId === "_optimal" ? cssVar("--optimal") : cssVar("--run-b");
    ctx.globalAlpha = 0.8;
    ctx.lineWidth = 2.2;
    ctx.setLineDash([6, 4]);
    strokeLine(runB, false, W, H);
    ctx.restore();
  }

  // 5. Run A Colored Racing Line
  if (runA?.dist_series?.x?.length) {
    const ds = runA.dist_series;
    const grid = runA.distance_grid_m;
    const spds = (ds.speed_mps || []).filter(Number.isFinite);
    const vmin = spds.length ? Math.min(...spds) : 5;
    const vmax = spds.length ? Math.max(...spds) : 30;
    const mode = state.mapColorBy;

    ctx.save();
    ctx.lineWidth = 3.4;
    ctx.lineCap = "round";
    for (let i = 1; i < ds.x.length; i++) {
      if (isGapStep(runA, i)) continue;
      const x0 = ds.x[i - 1], y0 = ds.y[i - 1], x1 = ds.x[i], y1 = ds.y[i];
      if (!Number.isFinite(x0) || !Number.isFinite(y0) || !Number.isFinite(x1) || !Number.isFinite(y1)) continue;
      if (Math.hypot(x1 - x0, y1 - y0) > 15) continue;
      const [sx0, sy0] = worldToScreen(x0, y0, W, H);
      const [sx1, sy1] = worldToScreen(x1, y1, W, H);
      let col = cssVar("--run-a");
      if (mode === "speed" && Number.isFinite(ds.speed_mps?.[i])) {
        col = speedColor(ds.speed_mps[i], vmin, vmax);
      } else if (mode === "delta" && runB) {
        const dt0 = deltaAtDist(runA, runB, grid[i - 1]);
        const dt1 = deltaAtDist(runA, runB, grid[i]);
        if (Number.isFinite(dt0) && Number.isFinite(dt1)) {
          const slope = dt1 - dt0;
          col = slope < -0.002 ? "#10b981" : slope > 0.002 ? "#f43f5e" : "#94a3b8";
        }
      } else if (mode === "brake") {
        col = brakeColor(ds.lon_g?.[i] ?? 0, ds.brake?.[i], ds.brake_state?.[i]);
      } else if (mode === "lat_g") {
        col = latGColor(ds.lat_g?.[i] ?? 0);
      } else if (mode === "clearance") {
        col = clearanceColor(ds.clearance_min_m?.[i]);
      }
      ctx.strokeStyle = col;
      ctx.beginPath();
      ctx.moveTo(sx0, sy0);
      ctx.lineTo(sx1, sy1);
      ctx.stroke();
    }
    ctx.restore();
  }

  // 5b. Interpolated stretches of both lines
  ctx.save();
  ctx.strokeStyle = cssVar("--ink-muted");
  ctx.lineWidth = 1.5;
  ctx.setLineDash([2, 3]);
  for (const run of [runB, runA]) if (hasGap(run)) strokeLine(run, true, W, H);
  ctx.restore();

  // 6. Mapped Cones
  screenCones = [];
  if (state.showCones) {
    const cones = state.bundle?.cones || [];
    for (const cone of cones) {
      if (!Number.isFinite(cone.x) || !Number.isFinite(cone.y)) continue;
      const [sx, sy] = worldToScreen(cone.x, cone.y, W, H);
      if (sx < -20 || sx > W + 20 || sy < -20 || sy > H + 20) continue;
      screenCones.push({ cone, sx, sy });

      const role = cone.role || "course";
      const isSelected = String(state.selectedConeId) === String(cone.id);
      let fill = "#ff7a1a";
      let size = 5;
      if (role === "start_gate") { fill = "#10b981"; size = 6.5; }
      else if (role === "finish_gate") { fill = "#f43f5e"; size = 6.5; }
      else if (role === "pointer_apex" || role === "slalom") { fill = "#f59e0b"; size = 6; }
      else if (role === "outer_boundary" || role === "wall") { fill = "rgba(255, 122, 26, 0.72)"; size = 4.2; }

      ctx.save();
      // Pointer cone direction tick
      if (cone.type === "pointer" && Number.isFinite(cone.pointer_dir_rad)) {
        const px = sx + Math.sin(cone.pointer_dir_rad) * 11;
        const py = sy - Math.cos(cone.pointer_dir_rad) * 11;
        ctx.strokeStyle = "#fde047";
        ctx.lineWidth = 2;
        ctx.beginPath();
        ctx.moveTo(sx, sy);
        ctx.lineTo(px, py);
        ctx.stroke();
      }
      ctx.fillStyle = fill;
      ctx.beginPath();
      ctx.moveTo(sx, sy - size);
      ctx.lineTo(sx - size * 0.82, sy + size * 0.7);
      ctx.lineTo(sx + size * 0.82, sy + size * 0.7);
      ctx.closePath();
      ctx.fill();

      if (isSelected || (sA?.nearest_cone_id != null && String(sA.nearest_cone_id) === String(cone.id))) {
        ctx.strokeStyle = isSelected ? "#ffffff" : "#f43f5e";
        ctx.lineWidth = 2;
        ctx.beginPath();
        ctx.arc(sx, sy, size + 5, 0, Math.PI * 2);
        ctx.stroke();
      }
      ctx.restore();
    }
  }

  // 7. Start & Finish Gates (+ glowing SYNC line when Ghost synced at a mid-course gate!)
  screenGates = [];
  const placedBoxes = [{ x: 4, y: 4, w: 120, h: 62 }]; // Reserve top-left North + scale bar area
  const gatesSrc = state.gateTuneMode && state.draftGates ? state.draftGates : state.bundle?.course;
  if (gatesSrc?.start_gate) {
    drawGateLine(ctx, gatesSrc.start_gate, "START", "#10b981", W, H, state.gateTuneMode, placedBoxes);
  }
  if (gatesSrc?.finish_gate) {
    drawGateLine(ctx, gatesSrc.finish_gate, "FINISH", "#f43f5e", W, H, state.gateTuneMode, placedBoxes);
  }
  if (state.compareSync === "ghost" && syncAnchor.isMidCourse && runA) {
    const sp = sampleAtDist(runA, syncAnchor.dist);
    if (sp && Number.isFinite(sp.x) && Number.isFinite(sp.y)) {
      const hRad = ((sp.heading_deg || 0) * Math.PI) / 180;
      const nx = Math.cos(hRad);
      const ny = -Math.sin(hRad);
      const halfSpan = 8.5;
      const [ax, ay] = worldToScreen(sp.x - nx * halfSpan, sp.y - ny * halfSpan, W, H);
      const [bx, by] = worldToScreen(sp.x + nx * halfSpan, sp.y + ny * halfSpan, W, H);
      const [cx, cy] = worldToScreen(sp.x, sp.y, W, H);
      ctx.save();
      ctx.strokeStyle = "rgba(56, 189, 248, 0.35)";
      ctx.lineWidth = 7;
      ctx.beginPath(); ctx.moveTo(ax, ay); ctx.lineTo(bx, by); ctx.stroke();
      ctx.strokeStyle = "#38bdf8";
      ctx.lineWidth = 2.4;
      ctx.setLineDash([5, 3]);
      ctx.beginPath(); ctx.moveTo(ax, ay); ctx.lineTo(bx, by); ctx.stroke();
      ctx.setLineDash([]);
      const lbl = `SYNC ${syncAnchor.shortLabel}`;
      ctx.font = "700 12px Consolas, monospace";
      const tw = ctx.measureText(lbl).width + 10;
      const th = 16;
      const boxX = clamp(cx - tw / 2, 6, Math.max(6, W - tw - 6));
      const boxY = Math.max(6, cy - 26);
      ctx.fillStyle = "rgba(7, 22, 34, 0.92)";
      ctx.strokeStyle = "#38bdf8";
      ctx.lineWidth = 1.2;
      ctx.beginPath(); ctx.roundRect(boxX, boxY, tw, th, 4); ctx.fill(); ctx.stroke();
      ctx.fillStyle = "#7dd3fc";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(lbl, boxX + tw / 2, boxY + th / 2 + 0.5);
      ctx.restore();
      placedBoxes.push({ x: boxX - 4, y: boxY - 4, w: tw + 8, h: th + 8 });
    }
  }

  // 8. Clickable Segment Badges on Map (collision-avoided against gates & other badges)
  screenSegments = [];
  const segs = getSegments();
  if (runA && segs.length) {
    ctx.save();
    ctx.font = "600 12px Consolas, monospace";
    for (let idx = 0; idx < segs.length; idx++) {
      const seg = segs[idx];
      const midD = Number.isFinite(seg.apex_m) ? seg.apex_m : (seg.start_m + seg.end_m) / 2;
      const pt = sampleAtDist(runA, midD);
      if (!pt || !Number.isFinite(pt.x) || !Number.isFinite(pt.y)) continue;
      const [sx, sy] = worldToScreen(pt.x, pt.y, W, H);
      if (sx < 14 || sx > W - 14 || sy < 14 || sy > H - 14) continue;
      const shortTag = `S${idx + 1}`;
      const tw = ctx.measureText(shortTag).width + 10;
      const th = 16;
      let bx = sx - tw / 2;
      let by = sy - 22;
      if (placedBoxes.some((b) => bx < b.x + b.w + 3 && bx + tw + 3 > b.x && by < b.y + b.h + 3 && by + th + 3 > b.y)) {
        by = sy + 10;
      }
      if (placedBoxes.some((b) => bx < b.x + b.w + 2 && bx + tw + 2 > b.x && by < b.y + b.h + 2 && by + th + 2 > b.y)) {
        continue;
      }
      placedBoxes.push({ x: bx, y: by, w: tw, h: th });
      const isAct = activeSeg && String(activeSeg.id) === String(seg.id);
      ctx.fillStyle = isAct ? cssVar("--run-a") : "rgba(15, 23, 32, 0.84)";
      ctx.strokeStyle = isAct ? "#ffffff" : "rgba(148,178,204,0.35)";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.roundRect(bx, by, tw, th, 4);
      ctx.fill();
      ctx.stroke();
      ctx.fillStyle = isAct ? "#04131c" : "#eef4f8";
      ctx.textAlign = "center";
      ctx.fillText(shortTag, bx + tw / 2, by + 12);
      screenSegments.push({ id: seg.id, x: bx, y: by, w: tw, h: th });
    }
    ctx.restore();
  }

  // 9. Braking Zone Entry Markers (small crimson diamonds)
  if (runA?.braking_zones?.length) {
    ctx.save();
    for (const bz of runA.braking_zones) {
      const pt = sampleAtDist(runA, bz.start_m);
      if (!pt || !Number.isFinite(pt.x)) continue;
      const [sx, sy] = worldToScreen(pt.x, pt.y, W, H);
      ctx.fillStyle = "#f43f5e";
      ctx.beginPath();
      ctx.moveTo(sx, sy - 5);
      ctx.lineTo(sx + 4.5, sy);
      ctx.lineTo(sx, sy + 5);
      ctx.lineTo(sx - 4.5, sy);
      ctx.closePath();
      ctx.fill();
    }
    ctx.restore();
  }

  // 10. Car Footprints, Ghost Race Tether/Gap Badge & Real-Time Clearance Whiskers
  const colB = state.runBId === OPTIMAL_ID ? cssVar("--optimal") : cssVar("--run-b");
  const isGhostSeparated = Boolean(
    matchB && matchB.mode === "ghost" && (matchB.finished || Math.abs(matchB.gapM) >= 0.4)
  );

  // Subtle dashed tether between Car A and Ghost Car B when both are on screen
  if (isGhostSeparated && sA && sB && Number.isFinite(sA.x) && Number.isFinite(sB.x)) {
    const [ax, ay] = worldToScreen(sA.x, sA.y, W, H);
    const [bx, by] = worldToScreen(sB.x, sB.y, W, H);
    const bOnScreen = bx >= 12 && bx <= W - 12 && by >= 12 && by <= H - 12;
    if (bOnScreen && Math.hypot(bx - ax, by - ay) > 10) {
      ctx.save();
      ctx.strokeStyle = state.runBId === OPTIMAL_ID ? "rgba(192,132,252,0.5)" : "rgba(245,158,11,0.5)";
      ctx.lineWidth = 1.4;
      ctx.setLineDash([4, 4]);
      ctx.beginPath();
      ctx.moveTo(ax, ay);
      ctx.lineTo(bx, by);
      ctx.stroke();
      ctx.restore();
    }
  }

  if (sB && Number.isFinite(sB.x)) {
    drawCarFootprint(ctx, sB.x, sB.y, sB.heading_deg, W, H, {
      fill: state.runBId === OPTIMAL_ID ? "rgba(192, 132, 252, 0.28)" : "rgba(245, 158, 11, 0.28)",
      stroke: colB,
      nose: "#fef08a",
      lineWidth: 1.8,
    });
  }

  if (sA && Number.isFinite(sA.x)) {
    // Draw clearance whisker to nearest cone if available
    const nearestCone = sA.nearest_cone_id != null
      ? (state.bundle?.cones || []).find((c) => String(c.id) === String(sA.nearest_cone_id))
      : null;
    if (nearestCone && Number.isFinite(nearestCone.x)) {
      const [cx, cy] = worldToScreen(sA.x, sA.y, W, H);
      const [kx, ky] = worldToScreen(nearestCone.x, nearestCone.y, W, H);
      const nearHit = Number.isFinite(sA.clearance_min_m) && sA.clearance_min_m < 0.30;
      ctx.save();
      ctx.strokeStyle = nearHit ? "#f43f5e" : "#10b981";
      ctx.lineWidth = 2;
      ctx.setLineDash([3, 3]);
      ctx.beginPath();
      ctx.moveTo(cx, cy);
      ctx.lineTo(kx, ky);
      ctx.stroke();
      ctx.restore();
    }
    drawCarFootprint(ctx, sA.x, sA.y, sA.heading_deg, W, H, {
      fill: "rgba(56, 189, 248, 0.32)",
      stroke: "#38bdf8",
      nose: "#ffffff",
      lineWidth: 2,
    });
  }

  // Ghost Car B Gap Badge (on-screen near Car B, or edge-clamped with directional arrow when off-screen!)
  if (isGhostSeparated && sA && sB && Number.isFinite(sA.x) && Number.isFinite(sB.x)) {
    const [ax, ay] = worldToScreen(sA.x, sA.y, W, H);
    const [bx, by] = worldToScreen(sB.x, sB.y, W, H);
    const bOnScreen = bx >= 16 && bx <= W - 16 && by >= 16 && by <= H - 16;

    const fromPart = matchB.isMidCourse ? ` from ${matchB.anchorLabel}` : "";
    const dtStr = Number.isFinite(matchB.gapS)
      ? ` (${matchB.gapS >= 0 ? "−" : "+"}${Math.abs(matchB.gapS).toFixed(2)}s${fromPart})`
      : "";
    let badgeText = "";
    if (matchB.finished) {
      badgeText = `B FINISHED${dtStr}`;
    } else if (matchB.gapM >= 0.4) {
      badgeText = `B +${fmtDist(Math.abs(matchB.gapM), 1)} ahead${dtStr}`;
    } else if (matchB.gapM <= -0.4) {
      badgeText = `B ${fmtDist(Math.abs(matchB.gapM), 1)} behind${dtStr}`;
    }

    if (badgeText) {
      ctx.save();
      ctx.font = "700 12px Consolas, monospace";
      const tw = ctx.measureText(badgeText).width + 14;
      const th = 20;
      let px, py;

      if (bOnScreen) {
        px = clamp(bx - tw / 2, 10, Math.max(10, W - tw - 10));
        py = by - 34;
        if (py < 36) py = Math.min(H - th - 36, by + 18);
      } else {
        // Clamp ray from Car A to Car B onto viewport border and draw a directional arrow!
        const dx = bx - ax;
        const dy = by - ay;
        const margin = 16;
        let tHit = 1.0;
        if (dx > 1e-3) tHit = Math.min(tHit, (W - margin - ax) / dx);
        if (dx < -1e-3) tHit = Math.min(tHit, (margin - ax) / dx);
        if (dy > 1e-3) tHit = Math.min(tHit, (H - margin - ay) / dy);
        if (dy < -1e-3) tHit = Math.min(tHit, (margin - ay) / dy);
        tHit = clamp(tHit, 0, 1);
        const ex = clamp(ax + dx * tHit, margin, W - margin);
        const ey = clamp(ay + dy * tHit, margin, H - margin);
        const ang = Math.atan2(dy, dx);

        ctx.save();
        ctx.translate(ex, ey);
        ctx.rotate(ang);
        ctx.fillStyle = colB;
        ctx.beginPath();
        ctx.moveTo(8, 0);
        ctx.lineTo(-6, -5.5);
        ctx.lineTo(-3, 0);
        ctx.lineTo(-6, 5.5);
        ctx.closePath();
        ctx.fill();
        ctx.restore();

        px = clamp(ex - tw / 2 - Math.cos(ang) * (tw / 2 + 12), 10, Math.max(10, W - tw - 10));
        py = clamp(ey - th / 2 - Math.sin(ang) * 18, 38, Math.max(38, H - th - 36));
      }

      ctx.fillStyle = state.theme === "dark" ? "rgba(10, 15, 20, 0.90)" : "rgba(255, 255, 255, 0.95)";
      ctx.strokeStyle = colB;
      ctx.lineWidth = 1.4;
      ctx.beginPath();
      ctx.roundRect(px, py, tw, th, 5);
      ctx.fill();
      ctx.stroke();

      ctx.fillStyle = colB;
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(badgeText, px + tw / 2, py + th / 2 + 0.5);
      ctx.restore();
    }
  }

  // 10b. Dynamically Measured Top-Right Room L / R Pill (never clips right margin!)
  if (sA && Number.isFinite(sA.x)) {
    const hasRoom = Number.isFinite(sA.clearance_left_m) || Number.isFinite(sA.clearance_right_m) || Number.isFinite(sA.clearance_min_m);
    if (hasRoom) {
      const nearHit = Number.isFinite(sA.clearance_min_m) && sA.clearance_min_m < 0.30;
      const lStr = Number.isFinite(sA.clearance_left_m) ? fmtRoom(sA.clearance_left_m) : "—";
      const rStr = Number.isFinite(sA.clearance_right_m) ? fmtRoom(sA.clearance_right_m) : "—";
      const part = sA.nearest_part ? ` (${sA.nearest_part})` : "";
      let txt = `Room L: ${lStr} | R: ${rStr}${part}${nearHit ? " ⚠" : ""}`;

      ctx.save();
      ctx.font = "700 12px Consolas, monospace";
      const maxAvail = Math.max(110, W - 140);
      if (ctx.measureText(txt).width + 18 > maxAvail) {
        txt = `L:${lStr} R:${rStr}${nearHit ? " ⚠" : ""}`;
      }
      const pillW = Math.min(W - 20, ctx.measureText(txt).width + 16);
      const pillH = 22;
      const pillX = Math.max(10, W - pillW - 10);
      const pillY = 8;

      ctx.fillStyle = nearHit
        ? "rgba(120, 14, 36, 0.92)"
        : state.theme === "dark"
        ? "rgba(10, 15, 20, 0.86)"
        : "rgba(255, 255, 255, 0.92)";
      ctx.strokeStyle = nearHit ? "#f43f5e" : "rgba(56, 189, 248, 0.45)";
      ctx.lineWidth = 1.2;
      ctx.beginPath();
      ctx.roundRect(pillX, pillY, pillW, pillH, 6);
      ctx.fill();
      ctx.stroke();

      ctx.fillStyle = nearHit ? "#ffe4e6" : cssVar("--ink");
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(txt, pillX + pillW / 2, pillY + pillH / 2 + 0.5);
      ctx.restore();
    }
  }

  // 11. North Arrow & Scale Bar (clean pill backdrop with explicit baseline spacing)
  ctx.save();
  ctx.font = "700 12px Consolas, monospace";
  ctx.textAlign = "left";
  ctx.textBaseline = "top";
  const scalePx = step * cam.scale;
  const showScale = scalePx >= 24 && scalePx <= 165;
  const boxW = Math.max(54, showScale ? scalePx + 18 : 42);
  const boxH = showScale ? 52 : 24;
  ctx.fillStyle = state.theme === "dark" ? "rgba(10, 15, 20, 0.76)" : "rgba(255, 255, 255, 0.86)";
  ctx.strokeStyle = state.theme === "dark" ? "rgba(255, 255, 255, 0.12)" : "rgba(15, 23, 42, 0.14)";
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.roundRect(8, 8, boxW, boxH, 6);
  ctx.fill();
  ctx.stroke();

  ctx.fillStyle = cssVar("--ink");
  ctx.fillText("↑ N", 15, 13);
  if (showScale) {
    ctx.strokeStyle = cssVar("--ink");
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.moveTo(15, 32);
    ctx.lineTo(15 + scalePx, 32);
    ctx.moveTo(15, 29);
    ctx.lineTo(15, 35);
    ctx.moveTo(15 + scalePx, 29);
    ctx.lineTo(15 + scalePx, 35);
    ctx.stroke();
    ctx.fillStyle = cssVar("--ink-dim");
    ctx.fillText(`${gridStep} ${roomUnit()}`, 15, 40);
  }
  ctx.restore();

  // Update badge
  const badge = document.getElementById("mapCursorBadge");
  if (badge && sA) {
    badge.textContent = `${fmtDist(state.cursorDist)} · ${fmtSpeed(sA.speed_mps)} ${state.units === "metric" ? "km/h" : "mph"}`;
  }
}

function scheduleDraw() {
  if (!rafId) rafId = requestAnimationFrame(draw);
}

// ---------- Cone Evidence Popover ----------
function openConePopover(cone) {
  state.selectedConeId = cone.id;
  const pop = document.getElementById("conePopover");
  const img = document.getElementById("conePopImg");
  const loading = document.getElementById("conePopLoading");
  const title = document.getElementById("conePopTitle");
  const meta = document.getElementById("conePopMeta");
  const jumpBtn = document.getElementById("btnConeJumpVideo");
  if (!pop) return;

  pop.hidden = false;
  title.textContent = `Cone #${cone.id} · ${(cone.role || "course").replace(/_/g, " ")}`;
  const spread = Number.isFinite(cone.spread_m) ? `±${fmtDist(cone.spread_m, 2)}` : "—";
  const conf = Number.isFinite(cone.confidence) ? `${Math.round(cone.confidence * 100)}%` : "—";
  meta.textContent = `Station ${fmtDist(cone.s_m)} · Offset ${fmtDist(cone.d_m, 1)} · ${cone.support_runs || 1} runs (${cone.sightings_count || 1} sightings) · Spread ${spread} · Conf ${conf}`;

  const cached = state.bundle?.local_media?.thumbnails.includes(cone.id);
  if (!state.offline && (cached || hasLocalClip(cone.evidence?.relpath))) {
    loading.hidden = false;
    loading.textContent = "Extracting camera frame…";
    img.hidden = true;
    img.onload = () => { loading.hidden = true; img.hidden = false; };
    img.onerror = () => { loading.hidden = false; loading.textContent = "Frame preview unavailable"; };
    img.src = `/api/events/${encodeURIComponent(state.eventId)}/cone-thumb/${encodeURIComponent(cone.id)}`;
  } else {
    img.hidden = true;
    loading.hidden = false;
    loading.textContent = state.offline ? "Live frame thumbs require local server" :
      cone.evidence ? "Original camera clip unavailable on this machine" : "No camera crop stored";
  }

  jumpBtn.onclick = () => {
    if (Number.isFinite(cone.s_m)) {
      setCursorDist(Math.max(0, cone.s_m - 6), "cone");
      bus.emit("video:focus", { camera: cone.evidence?.camera || "front" });
    }
  };
  scheduleDraw();
}

function closeConePopover() {
  state.selectedConeId = null;
  const pop = document.getElementById("conePopover");
  if (pop) pop.hidden = true;
  scheduleDraw();
}

// ---------- Gate Tuning Helpers ----------
function enterGateTune(on) {
  state.gateTuneMode = on;
  const bar = document.getElementById("gateTuneBar");
  const btn = document.getElementById("btnGateTune");
  if (bar) bar.hidden = !on;
  if (btn) btn.classList.toggle("active", on);
  if (canvas) canvas.classList.toggle("tuning", on);
  if (on) {
    const course = state.bundle?.course || {};
    state.draftGates = {
      start_gate: course.start_gate ? { ...course.start_gate } : null,
      finish_gate: course.finish_gate ? { ...course.finish_gate } : null,
    };
  } else {
    state.draftGates = null;
  }
  scheduleDraw();
}

function dropGateAtCursor(which) {
  const runA = getRunA();
  const s = runA ? sampleAtDist(runA, state.cursorDist) : null;
  if (!s || !Number.isFinite(s.x)) {
    showToast("Scrub to a valid run position first.", "warn");
    return;
  }
  if (!state.draftGates) state.draftGates = {};
  state.draftGates[which] = {
    east_m: s.x,
    north_m: s.y,
    heading_rad: ((s.heading_deg || 0) * Math.PI) / 180,
    s_m: state.cursorDist,
    source: "manual",
  };
  scheduleDraw();
  showToast(`${which === "start_gate" ? "Start" : "Finish"} gate placed at ${fmtDist(state.cursorDist)}. Click Save & Recompute.`, "info");
}

async function saveGates(reset = false) {
  const { eventId } = state;
  try {
    const { job_id } = await apiFetch(`/api/events/${encodeURIComponent(eventId)}/gates`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(reset ? { reset: true } : state.draftGates),
    });
    showToast(reset ? "The gates are automatic again." : "Gates saved.", "ok");
    enterGateTune(false);
    followProcessing(eventId, job_id);
  } catch (err) {
    showToast(err.message, "err", 9000);
  }
}

// ---------- Init & Pointer Interactions ----------
export function initMapView() {
  canvas = document.getElementById("mapCanvas");
  if (!canvas) return;
  ctx = canvas.getContext("2d");

  const colorSel = document.getElementById("mapColorBy");
  colorSel?.addEventListener("change", () => {
    state.mapColorBy = colorSel.value;
    updateLegend();
    scheduleDraw();
  });

  const camSel = document.getElementById("mapCameraMode");
  camSel?.addEventListener("change", () => {
    state.mapCameraMode = camSel.value;
    cam.userTransformed = false;
    if (state.mapCameraMode === "fit") fitMapToBounds(false);
    else if (state.mapCameraMode === "segment") fitMapToBounds(Boolean(getActiveSegment()));
    else scheduleDraw();
  });

  const bindToggle = (id, key, onToggle = null) => {
    const el = document.getElementById(id);
    el?.addEventListener("click", () => {
      state[key] = !state[key];
      el.classList.toggle("active", state[key]);
      if (onToggle) onToggle();
      scheduleDraw();
    });
  };
  bindToggle("btnToggleCones", "showCones");
  bindToggle("btnToggleRawGps", "showRawGps", updateLegend);

  document.getElementById("btnMapZoomIn")?.addEventListener("click", () => {
    cam.scale = clamp(cam.scale * 1.35, 0.25, 60);
    cam.userTransformed = true;
    scheduleDraw();
  });
  document.getElementById("btnMapZoomOut")?.addEventListener("click", () => {
    cam.scale = clamp(cam.scale / 1.35, 0.25, 60);
    cam.userTransformed = true;
    scheduleDraw();
  });
  document.getElementById("btnMapReset")?.addEventListener("click", () => {
    if (camSel) camSel.value = "fit";
    state.mapCameraMode = "fit";
    fitMapToBounds(false);
  });

  document.getElementById("btnSyncHere")?.addEventListener("click", () => pinSyncHere(state.cursorDist));

  // Gate tuning buttons
  document.getElementById("btnGateTune")?.addEventListener("click", () => enterGateTune(!state.gateTuneMode));
  document.getElementById("btnDropStartGate")?.addEventListener("click", () => dropGateAtCursor("start_gate"));
  document.getElementById("btnDropFinishGate")?.addEventListener("click", () => dropGateAtCursor("finish_gate"));
  document.getElementById("btnSaveGates")?.addEventListener("click", () => saveGates(false));
  document.getElementById("btnResetGates")?.addEventListener("click", () => saveGates(true));
  document.getElementById("btnCancelGates")?.addEventListener("click", () => enterGateTune(false));
  document.getElementById("btnCloseConePop")?.addEventListener("click", closeConePopover);

  /** Set the scale and keep a world point under a canvas point. */
  const zoomAbout = (sx, sy, scale, [wx, wy], rect) => {
    cam.scale = clamp(scale, 0.25, 65);
    cam.cx = wx - (sx - rect.width / 2) / cam.scale;
    cam.cy = wy + (sy - rect.height / 2) / cam.scale;
    cam.userTransformed = true;
    scheduleDraw();
  };

  // Wheel zoom around pointer
  canvas.addEventListener("wheel", (ev) => {
    ev.preventDefault();
    const rect = canvas.getBoundingClientRect();
    const sx = ev.clientX - rect.left;
    const sy = ev.clientY - rect.top;
    const factor = ev.deltaY < 0 ? 1.18 : 1 / 1.18;
    zoomAbout(sx, sy, cam.scale * factor, screenToWorld(sx, sy, rect.width, rect.height), rect);
  }, { passive: false });

  const startPan = ({ x, y }) => {
    dragging = true;
    dragStart = { x, y, cx: cam.cx, cy: cam.cy };
  };
  const twoFingers = () => {
    const [a, b] = pointers.values();
    return { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2, span: Math.max(1, Math.hypot(a.x - b.x, a.y - b.y)) };
  };

  // Drag pan or drag gate handle
  canvas.addEventListener("pointerdown", (ev) => {
    const rect = canvas.getBoundingClientRect();
    const sx = ev.clientX - rect.left;
    const sy = ev.clientY - rect.top;
    pointers.set(ev.pointerId, { x: sx, y: sy });
    canvas.setPointerCapture(ev.pointerId);

    if (pointers.size > 1) {
      const { x, y, span } = twoFingers();
      pinch = { span, scale: cam.scale, world: screenToWorld(x, y, rect.width, rect.height) };
      dragging = false;
      draggingGate = null;
      dragMoved = true; // The end of a pinch is not a click.
      return;
    }
    dragMoved = false;

    if (state.gateTuneMode) {
      const hitGate = screenGates.find((g) => Math.hypot(g.cx - sx, g.cy - sy) <= g.r);
      if (hitGate) {
        draggingGate = hitGate.key;
        return;
      }
    }
    startPan({ x: sx, y: sy });
    canvas.classList.add("panning");
  });

  canvas.addEventListener("pointermove", (ev) => {
    const rect = canvas.getBoundingClientRect();
    const sx = ev.clientX - rect.left;
    const sy = ev.clientY - rect.top;
    if (pointers.has(ev.pointerId)) pointers.set(ev.pointerId, { x: sx, y: sy });

    if (pinch) {
      const { x, y, span } = twoFingers();
      zoomAbout(x, y, (pinch.scale * span) / pinch.span, pinch.world, rect);
      return;
    }

    if (draggingGate && state.draftGates) {
      dragMoved = true;
      const [wx, wy] = screenToWorld(sx, sy, rect.width, rect.height);
      const prev = state.draftGates[draggingGate] || { heading_rad: 0 };
      state.draftGates[draggingGate] = { ...prev, east_m: wx, north_m: wy, source: "manual" };
      scheduleDraw();
      return;
    }

    if (dragging) {
      const dx = sx - dragStart.x;
      const dy = sy - dragStart.y;
      if (Math.hypot(dx, dy) > 3) dragMoved = true;
      cam.cx = dragStart.cx - dx / cam.scale;
      cam.cy = dragStart.cy + dy / cam.scale;
      cam.userTransformed = true;
      scheduleDraw();
      return;
    }

    // Hover sync to nearest point on Run A line when not panning
    if (!state.playing && !state.gateTuneMode) {
      const runA = getRunA();
      if (runA?.dist_series?.x?.length) {
        let bestD2 = 18 * 18;
        let bestIdx = -1;
        const xs = runA.dist_series.x;
        const ys = runA.dist_series.y;
        for (let i = 0; i < xs.length; i++) {
          if (!Number.isFinite(xs[i]) || !Number.isFinite(ys[i])) continue;
          const [px, py] = worldToScreen(xs[i], ys[i], rect.width, rect.height);
          const d2 = (px - sx) ** 2 + (py - sy) ** 2;
          if (d2 < bestD2) { bestD2 = d2; bestIdx = i; }
        }
        if (bestIdx >= 0) {
          setCursorDist(runA.distance_grid_m[bestIdx], "hover");
        }
      }
    }
  });

  const release = (ev) => {
    pointers.delete(ev.pointerId);
    pinch = null;
    dragging = false;
    draggingGate = null;
    canvas.classList.remove("panning");
    // The finger that stays after a pinch goes on with the pan.
    const [rest] = pointers.values();
    if (rest) startPan(rest);
  };
  canvas.addEventListener("pointercancel", release);
  canvas.addEventListener("pointerup", (ev) => {
    const rect = canvas.getBoundingClientRect();
    const sx = ev.clientX - rect.left;
    const sy = ev.clientY - rect.top;
    release(ev);

    if (dragMoved) return;

    // 1. Click on segment pill?
    const hitSeg = screenSegments.find((s) => sx >= s.x && sx <= s.x + s.w && sy >= s.y && sy <= s.y + s.h);
    if (hitSeg) {
      setSegment(hitSeg.id, { jumpToEntry: true });
      return;
    }

    // 2. Click on cone?
    const hitCone = screenCones
      .map((c) => ({ ...c, dist: Math.hypot(c.sx - sx, c.sy - sy) }))
      .sort((a, b) => a.dist - b.dist)[0];
    if (hitCone && hitCone.dist <= 12) {
      openConePopover(hitCone.cone);
      return;
    }

    // 3. Click on racing line -> seek cursor
    const runA = getRunA();
    if (runA?.dist_series?.x?.length) {
      let bestD2 = 34 * 34;
      let bestIdx = -1;
      const xs = runA.dist_series.x;
      const ys = runA.dist_series.y;
      for (let i = 0; i < xs.length; i++) {
        if (!Number.isFinite(xs[i]) || !Number.isFinite(ys[i])) continue;
        const [px, py] = worldToScreen(xs[i], ys[i], rect.width, rect.height);
        const d2 = (px - sx) ** 2 + (py - sy) ** 2;
        if (d2 < bestD2) { bestD2 = d2; bestIdx = i; }
      }
      if (bestIdx >= 0) setCursorDist(runA.distance_grid_m[bestIdx], "map");
    }
  });

  new ResizeObserver(() => {
    if (!cam.userTransformed) fitMapToBounds(state.mapCameraMode === "segment" && Boolean(getActiveSegment()));
    else scheduleDraw();
  }).observe(canvas.parentElement);

  bus.on("event:changed", () => {
    enterGateTune(false);
    closeConePopover();
    cam.userTransformed = false;
  });
  // The event on the screen can load again while the driver looks at a cone or moves a gate.
  bus.on("bundle:loaded", () => {
    const cone = state.bundle?.cones.find((c) => c.id === state.selectedConeId);
    if (cone) openConePopover(cone);
    else closeConePopover();
  });
  bus.on("runs:changed", () => {
    updateSlamBadge();
    updateLegend();
    if (!cam.userTransformed) fitMapToBounds(state.mapCameraMode === "segment" && Boolean(getActiveSegment()));
    else scheduleDraw();
  });
  bus.on("segment:changed", (seg) => {
    if (state.mapCameraMode === "segment") fitMapToBounds(Boolean(seg));
    else scheduleDraw();
  });
  bus.on("cursor:changed", scheduleDraw);
  bus.on("sync:changed", scheduleDraw);
  bus.on("theme:changed", scheduleDraw);
  bus.on("units:changed", () => { updateSlamBadge(); updateLegend(); scheduleDraw(); });
  bus.on("view:changed", () => setTimeout(() => {
    if (!cam.userTransformed) fitMapToBounds(state.mapCameraMode === "segment" && Boolean(getActiveSegment()));
    else scheduleDraw();
  }, 30));

  updateSlamBadge();
  updateLegend();
}
