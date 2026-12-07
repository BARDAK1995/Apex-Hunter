/**
 * Apex Hunter Central Reactive Store, API Client, Normalization & Sync Bus
 * 60fps cursorDist coordination across Map, Telemetry, G-G, Video, and Segments.
 */

export const MPS_TO_MPH = 2.236936292;
export const MPS_TO_KMH = 3.6;
export const M_TO_FT = 3.280839895;

export const OPTIMAL_ID = "_optimal";

class EventBus {
  constructor() {
    this._listeners = new Map();
  }
  on(event, fn) {
    if (!this._listeners.has(event)) this._listeners.set(event, new Set());
    this._listeners.get(event).add(fn);
    return () => this._listeners.get(event)?.delete(fn);
  }
  emit(event, detail) {
    const set = this._listeners.get(event);
    if (!set) return;
    for (const fn of set) {
      try {
        fn(detail);
      } catch (err) {
        console.error(`[store:${event}] listener error:`, err);
      }
    }
  }
}

export const bus = new EventBus();

export const state = {
  offline: Boolean(window.__OFFLINE_SNAPSHOT__),
  events: [],
  eventId: null,
  bundle: null,
  runCache: new Map(), // runId -> normalized run JSON
  runAId: null,
  runBId: null,
  segmentId: null,     // null = full course
  cursorDist: 0,       // meters along course
  zoomRange: null,     // [d0, d1] or null
  view: "cockpit",     // cockpit | map | telemetry | video | paddock
  units: "imperial",   // imperial (mph/ft) | metric (kmh/m)
  theme: "light",      // light | dark

  // Map options
  mapColorBy: "speed", // speed | delta | brake | lat_g | clearance
  mapCameraMode: "fit",// fit | segment | follow
  showCones: true,
  showRawGps: false,
  gateTuneMode: false,
  draftGates: null,    // { start_gate, finish_gate }
  selectedConeId: null,

  // Telemetry options
  xAxisMode: "distance", // distance | time
  channels: { speed: true, delta: true, accel: true, inputs: true, line: true },

  // G-G options
  ggScope: "lap",      // lap | segment

  // Video & Ghost Compare Sync options
  videoLayout: "single", // single | dual_fr | quad | six | compare
  videoAngle: "front",
  blinkTarget: "A",      // A | B (instant toggle via C key)
  videoHud: true,
  compareSync: "ghost",  // ghost | distance
  syncGateMode: "start", // start | segment | seg:<id> | custom
  syncGateDist: 0,       // exact meter when syncGateMode === 'custom'
  playing: false,
  playbackRate: 1.0,

  // Active background job
  activeJob: null,
};

// Load saved preferences safely
try {
  localStorage.removeItem("apexdesk_theme");
  const savedTheme = localStorage.getItem("apexdesk_theme_v2");
  if (savedTheme === "light" || savedTheme === "dark") state.theme = savedTheme;
  const savedUnits = localStorage.getItem("apexdesk_units");
  if (savedUnits === "metric" || savedUnits === "imperial") state.units = savedUnits;
} catch {}

// ---------- Formatting & Unit Helpers ----------
export function isMetric() {
  return state.units === "metric";
}
export function speedUnit() {
  return isMetric() ? "km/h" : "mph";
}
export function roomUnit() {
  return isMetric() ? "m" : "ft";
}
export function fmtSpeed(mps, digits = 1) {
  if (!Number.isFinite(mps)) return "—";
  const val = mps * (isMetric() ? MPS_TO_KMH : MPS_TO_MPH);
  return val.toFixed(digits);
}
export function fmtMph(mph, digits = 1) {
  if (!Number.isFinite(mph)) return "—";
  const val = isMetric() ? mph * 1.609344 : mph;
  return val.toFixed(digits);
}
export function fmtRoom(meters, digits = 1) {
  if (!Number.isFinite(meters)) return "—";
  if (meters < 0.05) {
    return isMetric() ? "<0.05 m" : "<0.2 ft";
  }
  return isMetric() ? `${meters.toFixed(2)} m` : `${(meters * M_TO_FT).toFixed(digits)} ft`;
}
export function fmtGapDist(meters, digits = 1) {
  if (!Number.isFinite(meters)) return "—";
  return isMetric() ? `${meters.toFixed(digits)} m` : `${(meters * M_TO_FT).toFixed(digits)} ft`;
}
/** Convert imperial units (mph, ft) inside coaching/summary strings when metric mode is active. */
export function localizeText(str) {
  if (!str || !isMetric()) return String(str ?? "");
  return String(str)
    .replace(/([+-]?\d+(?:\.\d+)?)\s*mph\b/gi, (_, num) => {
      const sign = num.startsWith("+") ? "+" : "";
      const v = Number(num) * 1.609344;
      const d = num.includes(".") ? 1 : 0;
      return `${sign}${v.toFixed(d)} km/h`;
    })
    .replace(/([+-]?\d+(?:\.\d+)?)\s*ft\b/gi, (_, num) => {
      const sign = num.startsWith("+") ? "+" : "";
      const v = Number(num) / M_TO_FT;
      return `${sign}${v.toFixed(2)} m`;
    });
}
export function fmtDist(meters, digits = 0) {
  if (!Number.isFinite(meters)) return "—";
  return `${meters.toFixed(digits)} m`;
}
export function fmtNum(val, digits = 2) {
  return Number.isFinite(val) ? val.toFixed(digits) : "—";
}
export function fmtSigned(val, digits = 2, suffix = "") {
  if (!Number.isFinite(val)) return "—";
  const sign = val > 0 ? "+" : "";
  return `${sign}${val.toFixed(digits)}${suffix}`;
}
export function clamp(v, lo, hi) {
  return Math.max(lo, Math.min(hi, v));
}

export function runIdOf(r) {
  return r?.id ?? r?.run_id ?? "";
}
export function runTimeOf(r) {
  if (!r) return null;
  if (Number.isFinite(r.official_time_s)) return r.official_time_s;
  if (Number.isFinite(r.telemetry_time_s)) return r.telemetry_time_s;
  if (Number.isFinite(r.elapsed_s)) return r.elapsed_s;
  if (Number.isFinite(r.nose_corrected_s)) return r.nose_corrected_s;
  return null;
}
export function runAdjustedTime(r) {
  const base = runTimeOf(r);
  if (!Number.isFinite(base)) return null;
  const cones = Number(r.cone_penalties || 0);
  return base + cones * 2.0;
}

export function getRunSummary(runId) {
  if (!state.bundle || !runId) return null;
  if (runId === OPTIMAL_ID) {
    const opt = state.bundle.theoretical_optimal || {};
    return {
      id: OPTIMAL_ID,
      label: "Theoretical Optimal (Purple)",
      telemetry_time_s: opt.purple_time_s ?? opt.time_s ?? null,
      official_time_s: null,
      is_optimal: true,
    };
  }
  return (state.bundle.runs || []).find((r) => runIdOf(r) === runId) || null;
}

export function getRunData(runId) {
  return runId ? state.runCache.get(runId) || null : null;
}
export function getRunA() {
  return getRunData(state.runAId);
}
export function getRunB() {
  return getRunData(state.runBId);
}
export function getSegments() {
  return state.bundle?.segments || [];
}
export function getActiveSegment() {
  if (state.segmentId == null) return null;
  return getSegments().find((s) => String(s.id) === String(state.segmentId)) || null;
}
export function getCourseLength() {
  const c = state.bundle?.course;
  if (Number.isFinite(c?.length_m) && c.length_m > 0) return c.length_m;
  if (Number.isFinite(state.bundle?.course_length_m)) return state.bundle.course_length_m;
  const runA = getRunA();
  const grid = runA?.distance_grid_m;
  if (grid && grid.length) return grid[grid.length - 1];
  return 100;
}

// ---------- Data Normalization ----------
function normalizeRunData(raw) {
  if (!raw || typeof raw !== "object") return null;
  const ds = raw.dist_series || {};
  const grid = Array.isArray(raw.distance_grid_m)
    ? raw.distance_grid_m
    : Array.isArray(ds.s_m)
    ? ds.s_m
    : [];
  const n = grid.length;

  // Normalize heading_deg if only heading_rad is provided
  let headingDeg = ds.heading_deg;
  if (!Array.isArray(headingDeg) && Array.isArray(ds.heading_rad)) {
    headingDeg = ds.heading_rad.map((r) => (Number.isFinite(r) ? (r * 180) / Math.PI : null));
  }

  // Normalize combined_g if absent
  let combinedG = ds.combined_g;
  if (!Array.isArray(combinedG) && Array.isArray(ds.lat_g) && Array.isArray(ds.lon_g)) {
    combinedG = ds.lat_g.map((lx, i) => {
      const ly = ds.lon_g[i];
      return Number.isFinite(lx) && Number.isFinite(ly) ? Math.hypot(lx, ly) : null;
    });
  }

  // Normalize cameras.clips list
  const clipsRaw = raw.cameras?.clips || raw.clips || [];
  const clips = clipsRaw.map((c, idx) => ({
    clip_idx: c.clip_idx ?? idx,
    stamp: c.stamp || "",
    relpath: c.relpath || c.files?.front || "",
    files: c.files || (c.relpath ? { front: c.relpath } : {}),
    cam_offsets_s: c.cam_offsets_s || {},
    files_on_disk: c.files_on_disk || [],
    start_run_t: Number.isFinite(c.start_run_t) ? c.start_run_t : 0,
    end_run_t: Number.isFinite(c.end_run_t) ? c.end_run_t : 9999,
    clip_pts_start: Number.isFinite(c.clip_pts_start) ? c.clip_pts_start : 0,
    clip_pts_end: Number.isFinite(c.clip_pts_end) ? c.clip_pts_end : 60,
  }));

  // Normalize segments array (map by id too)
  const segList = Array.isArray(raw.segments) ? raw.segments : [];
  const segMap = new Map();
  for (const s of segList) {
    const sid = s.id ?? s.segment_id;
    if (sid != null) segMap.set(String(sid), s);
  }

  return {
    ...raw,
    id: raw.id ?? raw.run_id ?? "",
    distance_grid_m: grid,
    dist_len: n,
    dist_series: {
      ...ds,
      heading_deg: headingDeg || [],
      combined_g: combinedG || [],
    },
    time_series: raw.time_series || {},
    cameras: { ...(raw.cameras || {}), clips },
    segments: segList,
    segmentMap: segMap,
    braking_zones: raw.braking_zones || [],
    gg_stats: raw.gg_stats || {},
  };
}

// ---------- Fast Interpolation & Lookup Helpers ----------
export function binarySearchIndex(arr, target) {
  if (!arr || !arr.length) return -1;
  let lo = 0;
  let hi = arr.length - 1;
  if (target <= arr[0]) return 0;
  if (target >= arr[hi]) return hi;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    const v = arr[mid];
    if (v === target) return mid;
    if (v < target) lo = mid + 1;
    else hi = mid - 1;
  }
  return Math.max(0, lo - 1);
}

function interpNum(arr, i0, i1, f) {
  if (!arr) return null;
  const a = arr[i0];
  const b = arr[i1];
  if (!Number.isFinite(a) && !Number.isFinite(b)) return null;
  if (!Number.isFinite(a)) return b;
  if (!Number.isFinite(b)) return a;
  return a + f * (b - a);
}

function interpAngleDeg(arr, i0, i1, f) {
  if (!arr) return null;
  const a = arr[i0];
  const b = arr[i1];
  if (!Number.isFinite(a) && !Number.isFinite(b)) return null;
  if (!Number.isFinite(a)) return b;
  if (!Number.isFinite(b)) return a;
  let diff = ((b - a + 540) % 360) - 180;
  return a + f * diff;
}

export function sampleAtDist(runData, distM) {
  if (!runData || !runData.distance_grid_m || !runData.distance_grid_m.length) return null;
  const grid = runData.distance_grid_m;
  const ds = runData.dist_series;
  const i0 = binarySearchIndex(grid, distM);
  if (i0 < 0) return null;
  const i1 = Math.min(grid.length - 1, i0 + 1);
  const span = grid[i1] - grid[i0];
  const f = span > 1e-6 ? clamp((distM - grid[i0]) / span, 0, 1) : 0;
  const inear = f < 0.5 ? i0 : i1;

  return {
    dist_m: distM,
    idx: inear,
    t: interpNum(ds.t, i0, i1, f),
    x: interpNum(ds.x, i0, i1, f),
    y: interpNum(ds.y, i0, i1, f),
    heading_deg: interpAngleDeg(ds.heading_deg, i0, i1, f),
    speed_mps: interpNum(ds.speed_mps, i0, i1, f),
    lat_g: interpNum(ds.lat_g, i0, i1, f),
    lon_g: interpNum(ds.lon_g, i0, i1, f),
    combined_g: interpNum(ds.combined_g, i0, i1, f),
    throttle_pct: interpNum(ds.throttle_pct, i0, i1, f),
    brake: ds.brake ? Number(ds.brake[inear] || 0) : 0,
    brake_state: ds.brake_state ? ds.brake_state[inear] : null,
    steer_deg: interpNum(ds.steer_deg, i0, i1, f),
    understeer_deg: interpNum(ds.understeer_deg, i0, i1, f),
    line_offset_m: interpNum(ds.line_offset_m, i0, i1, f),
    clearance_left_m: interpNum(ds.clearance_left_m, i0, i1, f),
    clearance_right_m: interpNum(ds.clearance_right_m, i0, i1, f),
    clearance_min_m: interpNum(ds.clearance_min_m, i0, i1, f),
    nearest_cone_id: ds.nearest_cone_id ? ds.nearest_cone_id[inear] : null,
    nearest_part: ds.nearest_part ? ds.nearest_part[inear] : null,
  };
}

/** Compute time delta (Run A minus Run B) at distM, anchored at start of active scope or first common valid station. */
export function deltaAtDist(runA, runB, distM, anchorDistM = null) {
  if (!runA || !runB) return null;
  const sA = sampleAtDist(runA, distM);
  const sB = sampleAtDist(runB, distM);
  if (!sA || !sB || !Number.isFinite(sA.t) || !Number.isFinite(sB.t)) return null;
  let baseA = 0;
  let baseB = 0;
  const anchor = anchorDistM != null ? anchorDistM : findFirstCommonDist(runA, runB);
  if (anchor != null) {
    const a0 = sampleAtDist(runA, anchor);
    const b0 = sampleAtDist(runB, anchor);
    if (a0 && b0 && Number.isFinite(a0.t) && Number.isFinite(b0.t)) {
      baseA = a0.t;
      baseB = b0.t;
    }
  }
  return (sA.t - baseA) - (sB.t - baseB);
}

export function findFirstCommonDist(runA, runB) {
  if (!runA || !runB) return null;
  const gA = runA.distance_grid_m;
  const tA = runA.dist_series?.t;
  const tB = runB.dist_series?.t;
  if (!gA?.length || !tA?.length || !tB?.length) return null;
  const n = Math.min(gA.length, tA.length, tB.length);
  for (let i = 0; i < n; i++) {
    if (Number.isFinite(tA[i]) && Number.isFinite(tB[i])) return gA[i];
  }
  return null;
}

export function distAtRunTime(runData, runT) {
  if (!runData || !runData.dist_series?.t?.length || !Number.isFinite(runT)) return null;
  const ts = runData.dist_series.t;
  const grid = runData.distance_grid_m;
  // Find bracketing valid samples (handles nulls on partial runs cleanly)
  let prevIdx = -1;
  for (let i = 0; i < ts.length; i++) {
    const tv = ts[i];
    if (!Number.isFinite(tv)) continue;
    if (tv >= runT) {
      if (prevIdx < 0) return grid[i];
      const dt = tv - ts[prevIdx];
      const f = dt > 1e-6 ? clamp((runT - ts[prevIdx]) / dt, 0, 1) : 0;
      return grid[prevIdx] + f * (grid[i] - grid[prevIdx]);
    }
    prevIdx = i;
  }
  return prevIdx >= 0 ? grid[prevIdx] : null;
}

/** Valid time/distance bounds of a run's distance series. */
function runValidBounds(runData) {
  const ts = runData?.dist_series?.t;
  const grid = runData?.distance_grid_m;
  if (!ts?.length || !grid?.length) return null;
  let first = -1, last = -1;
  for (let i = 0; i < ts.length; i++) {
    if (Number.isFinite(ts[i])) {
      if (first < 0) first = i;
      last = i;
    }
  }
  if (first < 0) return null;
  return { tMin: ts[first], tMax: ts[last], dMin: grid[first], dMax: grid[last] };
}

/** Resolve the active Ghost Race sync gate anchor distance and human labels. */
export function getSyncAnchor() {
  const mode = state.syncGateMode || "start";
  const segs = getSegments();
  if (mode === "segment") {
    const seg = getActiveSegment();
    if (seg && Number.isFinite(seg.start_m)) {
      const idx = segs.findIndex((s) => String(s.id) === String(seg.id));
      const tag = idx >= 0 ? `S${idx + 1}` : seg.name;
      return {
        dist: seg.start_m,
        label: `${tag} (${Math.round(seg.start_m)}m)`,
        shortLabel: tag,
        isMidCourse: seg.start_m > 0.5,
      };
    }
  } else if (mode.startsWith("seg:")) {
    const targetId = mode.slice(4);
    const idx = segs.findIndex((s) => String(s.id) === targetId);
    if (idx >= 0 && Number.isFinite(segs[idx].start_m)) {
      const seg = segs[idx];
      const tag = `S${idx + 1}`;
      return {
        dist: seg.start_m,
        label: `${tag} · ${seg.name} (${Math.round(seg.start_m)}m)`,
        shortLabel: tag,
        isMidCourse: seg.start_m > 0.5,
      };
    }
  } else if (mode === "custom" && Number.isFinite(state.syncGateDist)) {
    const d = clamp(state.syncGateDist, 0, getCourseLength());
    return {
      dist: d,
      label: `Custom (${Math.round(d)}m)`,
      shortLabel: `${Math.round(d)}m`,
      isMidCourse: d > 0.5,
    };
  }
  return { dist: 0, label: "Start (0 m)", shortLabel: "Start", isMidCourse: false };
}

export function getSyncAnchorDist() {
  return getSyncAnchor().dist;
}

/**
 * Compute where Ghost Car B is relative to Run A at cursorDist:
 * - compareSync === 'distance': Same course meter (distB = cursorDist)
 * - compareSync === 'ghost':    Real time-synced ghost race starting nose-to-nose at syncGateDist!
 *   Positive dtFromSync / gapS => Run A is slower (Car B is ahead by gapS seconds).
 *   Positive gapM              => Car B is physically ahead of Car A on track (distB > cursorDist).
 */
export function getRunBMatchState(runA, runB, cursorDist) {
  if (!runB) return null;
  const anchor = getSyncAnchor();
  const compareMode = state.compareSync || "ghost";

  // Pick a covered anchor distance s0 (fallback to first common station on partial runs)
  let s0 = anchor.dist;
  let sA0 = runA ? sampleAtDist(runA, s0) : null;
  let sB0 = sampleAtDist(runB, s0);
  if (runA && (!Number.isFinite(sA0?.t) || !Number.isFinite(sB0?.t))) {
    const common = findFirstCommonDist(runA, runB);
    if (common != null) {
      s0 = common;
      sA0 = sampleAtDist(runA, s0);
      sB0 = sampleAtDist(runB, s0);
    }
  }

  if (!runA || compareMode === "distance") {
    const sB = sampleAtDist(runB, cursorDist);
    const dtFromSync = runA ? deltaAtDist(runA, runB, cursorDist, s0) : null;
    return {
      mode: "distance",
      distB: cursorDist,
      tB: sB && Number.isFinite(sB.t) ? sB.t : null,
      dtFromSync,
      gapS: dtFromSync,
      gapM: 0,
      finished: false,
      notStarted: false,
      anchorDist: s0,
      anchorLabel: anchor.shortLabel,
      isMidCourse: anchor.isMidCourse,
    };
  }

  const boundsB = runValidBounds(runB);
  const sACur = sampleAtDist(runA, cursorDist);
  if (!boundsB || !sACur || !Number.isFinite(sACur.t) || !Number.isFinite(sA0?.t) || !Number.isFinite(sB0?.t)) {
    const sB = sampleAtDist(runB, cursorDist);
    return {
      mode: "ghost",
      distB: cursorDist,
      tB: sB && Number.isFinite(sB.t) ? sB.t : null,
      dtFromSync: null,
      gapS: null,
      gapM: 0,
      finished: false,
      notStarted: false,
      anchorDist: s0,
      anchorLabel: anchor.shortLabel,
      isMidCourse: anchor.isMidCourse,
    };
  }

  const tRel = sACur.t - sA0.t;
  const targetTB = sB0.t + tRel;
  let distB;
  let tB = targetTB;
  let finished = false;
  let notStarted = false;

  if (targetTB > boundsB.tMax + 0.005) {
    finished = true;
    distB = boundsB.dMax;
    tB = boundsB.tMax;
  } else if (targetTB < boundsB.tMin - 0.005) {
    notStarted = true;
    distB = boundsB.dMin;
    tB = boundsB.tMin;
  } else {
    const inv = distAtRunTime(runB, targetTB);
    distB = Number.isFinite(inv) ? inv : cursorDist;
  }

  let dtFromSync = deltaAtDist(runA, runB, cursorDist, s0);
  if (!Number.isFinite(dtFromSync) && finished) {
    dtFromSync = targetTB - boundsB.tMax;
  }

  return {
    mode: "ghost",
    distB,
    tB,
    dtFromSync,
    gapS: dtFromSync,
    gapM: distB - cursorDist,
    finished,
    notStarted,
    finishAgoS: finished ? targetTB - boundsB.tMax : 0,
    anchorDist: s0,
    anchorLabel: anchor.shortLabel,
    isMidCourse: anchor.isMidCourse,
  };
}

export function getRunBMatchDist(runA, runB, cursorDist) {
  const st = getRunBMatchState(runA, runB, cursorDist);
  return st ? st.distB : cursorDist;
}

export function hasComparableVideoRunB() {
  if (!state.runBId || state.runBId === OPTIMAL_ID) return false;
  const rb = getRunB();
  return Boolean(rb && Array.isArray(rb.cameras?.clips) && rb.cameras.clips.length > 0);
}

export function setSyncOption(optionValue, { autoCompareVideo = false } = {}) {
  if (optionValue === "distance") {
    state.compareSync = "distance";
  } else if (optionValue === "start" || optionValue === "segment" || optionValue === "custom" || optionValue.startsWith("seg:")) {
    state.compareSync = "ghost";
    state.syncGateMode = optionValue;
  }
  bus.emit("sync:changed", {
    compareSync: state.compareSync,
    syncGateMode: state.syncGateMode,
    syncGateDist: state.syncGateDist,
    autoCompareVideo: Boolean(autoCompareVideo),
  });
}

export function pinSyncHere(distM = state.cursorDist) {
  const clamped = clamp(Number(distM) || 0, 0, getCourseLength());
  state.compareSync = "ghost";
  state.syncGateMode = "custom";
  state.syncGateDist = clamped;
  const isOpt = state.runBId === OPTIMAL_ID;
  bus.emit("sync:changed", {
    compareSync: state.compareSync,
    syncGateMode: state.syncGateMode,
    syncGateDist: state.syncGateDist,
    autoCompareVideo: !isOpt,
  });
  showToast(
    isOpt
      ? `Ghost synced at ${Math.round(clamped)} m on Map & Telemetry (pick a recorded Run B for A vs B video)`
      : `Ghost Race synced nose-to-nose at ${Math.round(clamped)} m`,
    isOpt ? "info" : "ok",
    isOpt ? 3000 : 2400
  );
}

/** Map run elapsed time -> exact camera file & PTS using STRICT cross-camera sync formula. */
export function videoLocationAtRunTime(runData, runT, camera = "front") {
  if (!runData || !Number.isFinite(runT)) return null;
  const clips = runData.cameras?.clips || [];
  if (!clips.length) return null;

  // Prefer exact time_series lookup if present (handles clip joins accurately)
  const ts = runData.time_series;
  let clipIdx = -1;
  let primaryPts = null;
  let seq = null;

  if (Array.isArray(ts?.t) && ts.t.length && Array.isArray(ts.clip_idx) && Array.isArray(ts.clip_pts_s)) {
    const i0 = binarySearchIndex(ts.t, runT);
    const i1 = Math.min(ts.t.length - 1, i0 + 1);
    if (i0 >= 0) {
      clipIdx = ts.clip_idx[i0];
      if (i1 !== i0 && ts.clip_idx[i1] === clipIdx && ts.t[i1] - ts.t[i0] < 0.25) {
        const f = clamp((runT - ts.t[i0]) / Math.max(1e-6, ts.t[i1] - ts.t[i0]), 0, 1);
        primaryPts = ts.clip_pts_s[i0] + f * (ts.clip_pts_s[i1] - ts.clip_pts_s[i0]);
      } else {
        primaryPts = ts.clip_pts_s[i0] + (runT - ts.t[i0]);
      }
      seq = Array.isArray(ts.seq) ? ts.seq[i0] : null;
    }
  }

  let clip = clips.find((c) => c.clip_idx === clipIdx);
  if (!clip) {
    clip = clips.find((c) => runT >= c.start_run_t - 0.05 && runT <= c.end_run_t + 0.05) || clips[0];
    primaryPts = clip.clip_pts_start + (runT - clip.start_run_t);
  }
  if (!clip) return null;

  const relpath = clip.files?.[camera] || (camera === "front" ? clip.relpath : null);
  const offset = Number(clip.cam_offsets_s?.[camera] ?? 0);
  const camPts = Math.max(0, (primaryPts ?? 0) + offset);
  return {
    clip,
    camera,
    relpath: relpath || null,
    pts_s: camPts,
    primary_pts_s: primaryPts,
    seq,
    // The server lists in files_on_disk the clip files it can stream.
    available: Boolean(relpath) && clip.files_on_disk.includes(relpath),
  };
}

export function mediaUrl(relpath, preferRectified = false) {
  if (!state.eventId || !relpath) return "";
  const encoded = relpath
    .split("/")
    .map((p) => encodeURIComponent(p))
    .join("/");
  const q = preferRectified ? "?prefer_rectified=1" : "";
  return `/api/media/${encodeURIComponent(state.eventId)}/${encoded}${q}`;
}

// ---------- API Client ----------
export async function apiFetch(url, options = {}) {
  const res = await fetch(url, options);
  const ct = res.headers.get("content-type") || "";
  const data = ct.includes("application/json") ? await res.json() : await res.text();
  if (!res.ok) {
    const msg = typeof data === "object" && data?.error ? data.error : `HTTP ${res.status}`;
    throw new Error(msg);
  }
  return data;
}

export async function loadEvents(selectId = null) {
  if (state.offline && window.__OFFLINE_SNAPSHOT__) {
    const snap = window.__OFFLINE_SNAPSHOT__;
    state.events = [
      {
        id: snap.event_id,
        name: snap.event_name,
        has_bundle: true,
        status: "ready",
        run_count: (snap.bundle?.runs || []).length,
      },
    ];
    bus.emit("events:loaded", state.events);
    await selectEvent(snap.event_id);
    return;
  }

  const data = await apiFetch("/api/events");
  state.events = data.events || [];
  bus.emit("events:loaded", state.events);

  if (!state.events.length) {
    state.eventId = null;
    state.bundle = null;
    bus.emit("bundle:loaded", null);
    return;
  }

  const urlEvent = new URLSearchParams(location.search).get("event");
  const preferred =
    selectId ||
    urlEvent ||
    state.eventId ||
    state.events.find((e) => e.has_bundle)?.id ||
    state.events[0].id;

  const target = state.events.find(
    (e) => e.id === preferred || e.name.toLowerCase() === String(preferred).toLowerCase()
  ) || state.events[0];
  await selectEvent(target.id);
}

export async function selectEvent(eventId, { preserveSelection = false } = {}) {
  state.eventId = eventId;
  state.runCache.clear();
  state.selectedConeId = null;
  state.gateTuneMode = false;
  state.draftGates = null;
  if (!preserveSelection) {
    state.segmentId = null;
    state.zoomRange = null;
    state.cursorDist = 0;
    state.compareSync = "ghost";
    state.syncGateMode = "start";
    state.syncGateDist = 0;
  }

  let bundle;
  if (state.offline && window.__OFFLINE_SNAPSHOT__) {
    bundle = window.__OFFLINE_SNAPSHOT__.bundle;
  } else {
    bundle = await apiFetch(`/api/events/${encodeURIComponent(eventId)}/bundle`);
  }
  state.bundle = bundle;

  const runs = bundle?.runs || [];
  const raceRuns = runs.filter((r) => (r.activity_type || "race") === "race" && !r.excluded);
  const completeClean = raceRuns.filter((r) => !r.is_partial && !r.dnf && !(r.cone_penalties > 0));
  const bestId =
    bundle?.theoretical_optimal?.best_clean_run_id ||
    raceRuns.find((r) => r.is_best)?.id ||
    raceRuns.find((r) => r.is_best)?.run_id ||
    (completeClean.length
      ? runIdOf([...completeClean].sort((a, b) => (runTimeOf(a) ?? 9999) - (runTimeOf(b) ?? 9999))[0])
      : runIdOf(raceRuns[0] || runs[0]));

  // Default Run A = latest run (what you just drove in Heat 1/2!), Run B = best clean run (or 2nd run if latest IS best)
  const urlParams = new URLSearchParams(location.search);
  const urlRunA = urlParams.get("runA");
  const urlRunB = urlParams.get("runB");

  if (!preserveSelection || !runs.some((r) => runIdOf(r) === state.runAId)) {
    if (urlRunA && runs.some((r) => runIdOf(r) === urlRunA)) {
      state.runAId = urlRunA;
    } else if (raceRuns.length >= 2) {
      // Pick latest non-best race run if available, else last race run
      const latest = raceRuns[raceRuns.length - 1];
      state.runAId = runIdOf(latest);
    } else if (runs.length) {
      state.runAId = runIdOf(runs[0]);
    } else {
      state.runAId = null;
    }
  }

  if (!preserveSelection || (state.runBId !== OPTIMAL_ID && !runs.some((r) => runIdOf(r) === state.runBId))) {
    if (urlRunB && (urlRunB === OPTIMAL_ID || runs.some((r) => runIdOf(r) === urlRunB))) {
      state.runBId = urlRunB;
    } else if (bestId && bestId !== state.runAId) {
      state.runBId = bestId;
    } else {
      const other = raceRuns.find((r) => runIdOf(r) !== state.runAId) || runs.find((r) => runIdOf(r) !== state.runAId);
      state.runBId = other ? runIdOf(other) : (bundle?.theoretical_optimal ? OPTIMAL_ID : null);
    }
  }

  // Preload Run A and Run B data in parallel
  await Promise.all([
    state.runAId ? ensureRunLoaded(state.runAId) : Promise.resolve(),
    state.runBId ? ensureRunLoaded(state.runBId) : Promise.resolve(),
  ]);

  bus.emit("bundle:loaded", bundle);
  bus.emit("runs:changed", { runAId: state.runAId, runBId: state.runBId });
  bus.emit("cursor:changed", { dist: state.cursorDist, source: "init" });
}

export async function ensureRunLoaded(runId) {
  if (!runId || !state.eventId) return null;
  if (state.runCache.has(runId)) return state.runCache.get(runId);

  try {
    let raw;
    if (state.offline && window.__OFFLINE_SNAPSHOT__) {
      raw = window.__OFFLINE_SNAPSHOT__.runs?.[runId];
      if (!raw) return null;
    } else {
      raw = await apiFetch(`/api/events/${encodeURIComponent(state.eventId)}/runs/${encodeURIComponent(runId)}`);
    }
    const norm = normalizeRunData(raw);
    if (norm) state.runCache.set(runId, norm);
    return norm;
  } catch (err) {
    console.warn(`Failed to load run ${runId}:`, err.message);
    return null;
  }
}

export async function setRuns(runAId, runBId) {
  state.runAId = runAId;
  state.runBId = runBId;
  await Promise.all([
    runAId ? ensureRunLoaded(runAId) : Promise.resolve(),
    runBId ? ensureRunLoaded(runBId) : Promise.resolve(),
  ]);
  bus.emit("runs:changed", { runAId, runBId });
  bus.emit("cursor:changed", { dist: state.cursorDist, source: "runs" });
}

export function setCursorDist(distM, source = "ui") {
  const maxD = getCourseLength();
  const clamped = clamp(Number(distM) || 0, 0, maxD);
  if (Math.abs(clamped - state.cursorDist) < 1e-4 && source === "hover") return;
  state.cursorDist = clamped;
  bus.emit("cursor:changed", { dist: clamped, source });
}

export function setSegment(segmentId, { jumpToEntry = false } = {}) {
  state.segmentId = segmentId == null ? null : String(segmentId);
  const seg = getActiveSegment();
  if (seg) {
    state.zoomRange = [seg.start_m, seg.end_m];
    if (jumpToEntry) {
      setCursorDist(seg.start_m, "segment");
    } else if (state.cursorDist < seg.start_m || state.cursorDist > seg.end_m) {
      setCursorDist(seg.apex_m ?? (seg.start_m + seg.end_m) / 2, "segment");
    }
  } else {
    state.zoomRange = null;
  }
  bus.emit("segment:changed", seg);
}

export function setZoomRange(range) {
  state.zoomRange = range;
  bus.emit("zoom:changed", range);
}

export function setView(viewName) {
  state.view = viewName;
  document.body.className = `theme-${state.theme} view-${viewName}`;
  bus.emit("view:changed", viewName);
}

export function toggleTheme() {
  state.theme = state.theme === "dark" ? "light" : "dark";
  document.body.className = `theme-${state.theme} view-${state.view}`;
  try {
    localStorage.setItem("apexdesk_theme_v2", state.theme);
  } catch {}
  bus.emit("theme:changed", state.theme);
}

export function toggleUnits() {
  state.units = state.units === "imperial" ? "metric" : "imperial";
  try {
    localStorage.setItem("apexdesk_units", state.units);
  } catch {}
  bus.emit("units:changed", state.units);
}

export function showToast(message, level = "info", durationMs = 3800) {
  const stack = document.getElementById("toastStack");
  if (!stack) return;
  const el = document.createElement("div");
  el.className = `toast toast-${level}`;
  el.textContent = message;
  stack.appendChild(el);
  setTimeout(() => {
    el.style.opacity = "0";
    el.style.transition = "opacity 220ms";
    setTimeout(() => el.remove(), 240);
  }, durationMs);
}

/** Start a background pipeline job and stream SSE progress updates until complete. */
export async function triggerProcessing({ mode = "full", skip_vision = false, fast_mode = false } = {}) {
  if (!state.eventId) throw new Error("No event selected");
  const resp = await apiFetch(`/api/events/${encodeURIComponent(state.eventId)}/process`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ mode, skip_vision, fast_mode }),
  });
  const jobId = resp.job_id;
  state.activeJob = resp.job;
  bus.emit("job:update", { type: "progress", stage: "queued", progress: 0, message: "Pipeline started…", job_id: jobId });

  return new Promise((resolve, reject) => {
    const es = new EventSource(`/api/jobs/${encodeURIComponent(jobId)}/events`);
    const finish = (ok, data) => {
      es.close();
      state.activeJob = null;
      if (ok) resolve(data);
      else reject(new Error(data?.error || data?.message || "Pipeline failed"));
    };
    es.addEventListener("progress", (ev) => {
      try {
        const d = JSON.parse(ev.data);
        bus.emit("job:update", d);
      } catch {}
    });
    es.addEventListener("done", async (ev) => {
      let d = {};
      try { d = JSON.parse(ev.data); } catch {}
      bus.emit("job:update", { ...d, type: "done", progress: 100 });
      try {
        await loadEvents(state.eventId);
      } catch {}
      finish(true, d);
    });
    es.addEventListener("error", (ev) => {
      let d = { error: "Processing connection interrupted" };
      if (ev.data) {
        try { d = JSON.parse(ev.data); } catch {}
      }
      bus.emit("job:update", { ...d, type: "error" });
      finish(false, d);
    });
  });
}
