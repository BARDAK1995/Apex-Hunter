/**
 * Apex Hunter store. It holds the shared state, the API client, the unit helpers
 * and the rules for comparing runs, and it keeps the cursor in step across all views.
 */

export const MPS_TO_MPH = 2.236936292;
export const MPS_TO_KMH = 3.6;
export const M_TO_FT = 3.280839895;

export const OPTIMAL_ID = "_optimal";
export const VIEWS = ["next", "cockpit", "map", "telemetry", "video", "paddock"];

// The address names the event and the tab. A link can also name the runs.
let address = new URLSearchParams(location.search);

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
  view: VIEWS.includes(address.get("view")) ? address.get("view") : "next",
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

  jobs: new Map(), // event ID -> its processing jobs, each { running, lost, events, error }
};

// Load saved preferences safely
try {
  const savedTheme = localStorage.getItem("apexhunter_theme");
  if (savedTheme === "light" || savedTheme === "dark") state.theme = savedTheme;
  const savedUnits = localStorage.getItem("apexhunter_units");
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

const NUMBER = String.raw`[+-]?\d+(?:\.\d+)?`;
// Several numbers can share one unit, as in "33.1 vs 40.2 mph" or "36.3→apex 36.7→exit 45.0 mph".
const NUMBERS = String.raw`${NUMBER}(?:\s*(?:→|->|–|-|,|vs|to|and)\s*(?:and )?(?:apex |exit )?${NUMBER})*`;

function convertUnit(text, unit, factor, target, digits) {
  const scale = (numbers) => numbers.replace(new RegExp(NUMBER, "g"), (num) => {
    const value = (Number(num) * factor).toFixed(num.includes(".") ? digits : 0);
    return num.startsWith("+") ? `+${value}` : value;
  });
  // A playbook sentence can repeat the unit's numbers after it, as in "45.0 mph (vs 29.8→29.3→37.2)".
  const group = new RegExp(`(${NUMBERS})\\s*${unit}\\b(?: \\(vs (${NUMBERS})\\))?`, "g");
  return text.replace(group, (_, numbers, others) =>
    `${scale(numbers)} ${target}${others ? ` (vs ${scale(others)})` : ""}`);
}

/** Rewrite the speeds and distances inside an analysis sentence in the chosen units. */
export function localizeText(str) {
  // The analysis writes cone room in both units, as in "4.4 ft (1.35 m)".
  const text = String(str ?? "").replace(
    new RegExp(`(${NUMBER}) ft \\((${NUMBER}) m\\)`, "g"), isMetric() ? "$2 m" : "$1 ft");
  if (!isMetric()) return convertUnit(text, "m", M_TO_FT, "ft", 1);
  return convertUnit(convertUnit(text, "mph", 1.609344, "km/h", 1), "ft", 1 / M_TO_FT, "m", 2);
}
export function fmtDist(meters, digits = 0) {
  if (!Number.isFinite(meters)) return "—";
  return `${(isMetric() ? meters : meters * M_TO_FT).toFixed(digits)} ${roomUnit()}`;
}
export function fmtSignedDist(meters, digits = 1) {
  return `${meters > 0 ? "+" : ""}${fmtDist(meters, digits)}`;
}
export function fmtNum(val, digits = 2) {
  return Number.isFinite(val) ? val.toFixed(digits) : "—";
}
export function fmtSigned(val, digits = 2, suffix = "") {
  if (!Number.isFinite(val)) return "—";
  const sign = val > 0 ? "+" : "";
  return `${sign}${val.toFixed(digits)}${suffix}`;
}
export function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}
export function clamp(v, lo, hi) {
  return Math.max(lo, Math.min(hi, v));
}

export function runIdOf(r) {
  return r?.id ?? r?.run_id ?? "";
}
export function timingSource(source) {
  const names = {
    pillar_tripods: "Pillar sighting", repeater_tripods: "Repeater sighting",
    camera_tripods: "Side-camera sightings", plane: "Gate crossing", partial: "Partial",
    gap_interpolation: "Across gap", endpoint_estimate: "Extrapolated", course_projection: "Projected",
  };
  return names[source] || String(source || "—").replaceAll("_", " ");
}

export function runTimeOf(r) {
  if (!r) return null;
  if (Number.isFinite(r.official_time_s)) return r.official_time_s;
  if (Number.isFinite(r.telemetry_time_s)) return r.telemetry_time_s;
  if (Number.isFinite(r.elapsed_s)) return r.elapsed_s;
  if (Number.isFinite(r.nose_corrected_s)) return r.nose_corrected_s;
  return null;
}
function conePenalty(r) {
  return 2 * Number(r.cone_penalties || 0);
}
export function runAdjustedTime(r) {
  const base = runTimeOf(r);
  return Number.isFinite(base) ? base + conePenalty(r) : null;
}

/** Lap time of A minus B on one clock, with 2 s per scored cone on both sides. */
export function lapDelta(a, b) {
  if (!a || !b || a.dnf || b.dnf) return null;
  const official = [a, b].every((r) => Number.isFinite(r.official_time_s));
  const time = official ? "official_time_s" : "telemetry_time_s";
  // The recording of a partial run does not span the whole lap.
  if (![a, b].every((r) => Number.isFinite(r[time]) && (official || !r.is_partial))) return null;
  return {
    delta_s: a[time] + conePenalty(a) - b[time] - conePenalty(b),
    clock: official ? "Official times" : "Recorded times",
  };
}

/** Why a section of a run does not count, or "". The analysis names these sections in the run's review. */
export function splitIssue(run, segmentId) {
  if (!getRunSummary(run.id).review?.unusable_splits.includes(segmentId)) return "";
  const split = run.segmentMap.get(segmentId);
  if (!split.complete) return "Segment not complete";
  if (split.off_course) return "Path much shorter than in the other runs";
  if (!split.split_s) return "No segment time";
  return `Only ${fmtNum(split.coverage_pct, 0)}% recorded`;
}

/** Why the last processing found no run, in the words of the analysis. Empty when it gave no reason. */
export function noRunReason() {
  return [...new Set((state.bundle?.issues || []).map((issue) => issue.message.replace(/\.?$/, ".")))].join(" ");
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

/** A run that BEST can name although a cone flag or its short path can still take the place from it. */
export function inDoubt(run) {
  return Boolean(run?.open_cones.length || run?.suspected_off_course);
}

export function runLabel(runId) {
  return getRunSummary(runId)?.label || runId;
}

function getRunData(runId) {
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

/** True when the values between stations i-1 and i are interpolated across a recording gap. */
export function isGapStep(runData, i) {
  const gap = runData?.dist_series.is_gap;
  return Boolean(gap && (gap[i - 1] || gap[i]));
}
export function hasGap(runData) {
  return Boolean(runData?.dist_series.is_gap?.some(Boolean));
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
        label: `${tag} (${fmtDist(seg.start_m)})`,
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
        label: `${tag} · ${seg.name} (${fmtDist(seg.start_m)})`,
        shortLabel: tag,
        isMidCourse: seg.start_m > 0.5,
      };
    }
  } else if (mode === "custom" && Number.isFinite(state.syncGateDist)) {
    const d = clamp(state.syncGateDist, 0, getCourseLength());
    return {
      dist: d,
      label: `Custom (${fmtDist(d)})`,
      shortLabel: fmtDist(d),
      isMidCourse: d > 0.5,
    };
  }
  return { dist: 0, label: "Start", shortLabel: "Start", isMidCourse: false };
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
      ? `Ghost synced at ${fmtDist(clamped)} on the map and traces. Pick a recorded Run B for A vs B video.`
      : `Both cars start together at ${fmtDist(clamped)}`,
    isOpt ? "info" : "ok",
    isOpt ? 3000 : 2400
  );
}

// The recording paths in the analysis survive a clone. The MP4s stay local.
export function hasLocalClip(relpath) {
  return Boolean(!state.offline && relpath && state.bundle?.local_media?.clips.includes(relpath));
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
    available: hasLocalClip(relpath),
  };
}

export function mediaUrl(relpath) {
  if (!state.eventId || !relpath) return "";
  const encoded = relpath
    .split("/")
    .map((p) => encodeURIComponent(p))
    .join("/");
  return `/api/media/${encodeURIComponent(state.eventId)}/${encoded}`;
}

// ---------- API Client ----------
const NO_ANSWER = "The app does not answer.";

export async function apiFetch(url, options = {}) {
  let res, data;
  try {
    res = await fetch(url, options);
    const ct = res.headers.get("content-type") || "";
    data = ct.includes("application/json") ? await res.json() : await res.text();
  } catch {
    throw new Error(NO_ANSWER); // The connection can also drop inside an answer.
  }
  if (!res.ok) {
    const msg = typeof data === "object" && data?.error ? data.error : `HTTP ${res.status}`;
    throw new Error(msg);
  }
  return data;
}

/** Read again every 3 s until the app answers. */
async function untilAnswered(read, onLost = () => {}) {
  for (;;) {
    try {
      return await read();
    } catch (err) {
      if (err.message !== NO_ANSWER) throw err;
      onLost();
      await new Promise((resolve) => setTimeout(resolve, 3000));
    }
  }
}

// ---------- Events ----------
export async function refreshEvents() {
  state.events = (await untilAnswered(() => apiFetch("/api/events"))).events;
  bus.emit("events:loaded", state.events);
}

/** Open the event and the tab that the address names, or else the newest event. */
export async function start() {
  if (state.offline) {
    const { event_id: id, event_name: name, bundle } = window.__OFFLINE_SNAPSHOT__;
    state.events = [{ id, name, has_bundle: true, run_count: bundle.runs.length }];
    bus.emit("events:loaded", state.events);
    await loadEvent(id);
    return;
  }
  window.addEventListener("popstate", () => {
    address = new URLSearchParams(location.search);
    showView(address.get("view"));
    if (address.get("event") !== wanted.eventId) openEvent(address.get("event"));
    else writeAddress("replaceState");
  });
  await refreshEvents();
  const asked = address.get("event");
  const named = state.events.find((e) => e.id === asked);
  if (asked && !named) showToast(`There is no event named ${asked}.`, "warn", 6000);
  const event = named || state.events[0];
  if (event) {
    try {
      await untilAnswered(async () => {
        if (!wanted.eventId) await loadEvent(event.id); // The driver can choose another event meanwhile.
      }, () => showToast("The app does not answer. This page tries again.", "warn", 3000));
    } catch (err) {
      showNotLoaded(event.id, err);
    }
  } else {
    address.delete("event");
    writeAddress("replaceState");
    bus.emit("bundle:loaded", null);
  }
}

export async function selectEvent(eventId) {
  await openEvent(eventId, "pushState");
}

/** Load the event again after its data changed, unless the driver has left it. */
export async function reloadEvent(eventId) {
  if (wanted.eventId === eventId) await openEvent(eventId);
}

async function openEvent(eventId, method) {
  try {
    await loadEvent(eventId, method);
  } catch (err) {
    showNotLoaded(eventId, err);
  }
}

/** The event on the screen stays. Without one, the page says that no event is open. */
function showNotLoaded(eventId, err) {
  showToast(`${eventId} did not load. ${err.message}`, "err", 6000);
  if (!state.eventId) bus.emit("bundle:loaded", null);
}

let wanted = { eventId: null }; // The last request for an event. An answer to an earlier one is dropped.

async function loadEvent(eventId, method = "replaceState") {
  const mine = wanted = { eventId };
  let bundle, cache, runs, current, films = [];
  try {
    // Ask for the jobs before the bundle. A job that ends in between then loads the event again.
    if (eventId !== state.eventId && !state.offline) films = await followRunningJobs(eventId);
    do {
      bundle = state.offline
        ? window.__OFFLINE_SNAPSHOT__.bundle
        : await apiFetch(`/api/events/${encodeURIComponent(eventId)}/bundle`);
      cache = new Map();
      do {
        runs = chooseRuns(eventId, bundle);
        current = await loadRuns(eventId, runs, bundle, cache);
      } while (current && String(runs) !== String(chooseRuns(eventId, bundle))); // The driver picked another run meanwhile.
    } while (!current);
  } catch (err) {
    if (wanted !== mine) return;
    wanted = { eventId: state.eventId };
    throw err;
  }
  if (wanted !== mine) return;

  const opened = eventId !== state.eventId;
  const place = opened
    ? { segmentId: null, zoomRange: null, cursorDist: 0, compareSync: "ghost", syncGateMode: "start", syncGateDist: 0 }
    : samePlace(bundle);
  Object.assign(state, { eventId, bundle, runCache: cache, runAId: runs[0], runBId: runs[1], ...place });
  if (opened) {
    wantedRuns = null;
    bus.emit("event:changed", { films });
  }
  writeAddress(method);
  bus.emit("bundle:loaded", bundle);
  bus.emit("runs:changed");
  bus.emit("cursor:changed", { dist: state.cursorDist, source: "init" });
}

/** The chosen section and race gate in a new bundle. It can divide the course anew, so both keep their place and not their ID. */
function samePlace(bundle) {
  const there = (id) => sameSection(getSegments().find((s) => s.id === id), bundle.segments)?.id;
  const segmentId = there(state.segmentId) ?? null;
  const [, gate] = state.syncGateMode.split("seg:");
  return {
    segmentId,
    zoomRange: state.segmentId !== null && segmentId === null ? null : state.zoomRange,
    syncGateMode: !gate ? state.syncGateMode : there(gate) ? `seg:${there(gate)}` : "start",
  };
}

/** The section at the same place in another analysis. */
export function sameSection(section, sections) {
  const middle = section && (section.start_m + section.end_m) / 2;
  return section && sections.find((s) => s.start_m <= middle && middle < s.end_m);
}

/** Run A and Run B for a new bundle. The event on the screen keeps its runs, also when they have new numbers. */
function chooseRuns(eventId, bundle) {
  const { runs, theoretical_optimal: optimal } = bundle;
  const kept = (id) => sameRun(id, state.bundle, bundle);
  const newest = (rows) => (rows.filter((r) => !r.excluded).at(-1) || rows.at(-1))?.id;
  let a, b;
  if (eventId === state.eventId) {
    const old = state.bundle.runs;
    // The run that was just driven takes the place of the newest run before it.
    if (!(runs.length > old.length && state.runAId === newest(old))) a = kept(state.runAId);
    b = kept(state.runBId);
  } else if ([null, eventId].includes(address.get("event"))) {
    a = runs.find((r) => r.id === address.get("runA"))?.id;
    b = [...runs, optimal].find((r) => r?.id === address.get("runB"))?.id;
  }
  a ||= newest(runs) || null;
  const best = bundle.best_clean_run_id;
  b ||= (best !== a && best) || runs.find((r) => r.eligible && r.id !== a)?.id || (optimal ? OPTIMAL_ID : null);
  return [a, b];
}

/** The number of the same run in another bundle. */
function sameRun(id, from, to) {
  return id === OPTIMAL_ID ? to.theoretical_optimal?.id : sameRecording(from.runs.find((r) => r.id === id), to.runs)?.id;
}

/** The row of the same recording in another analysis. A recording key is a moment well inside its run. */
export function sameRecording(run, rows) {
  if (!run) return null;
  const [stamp, pts] = run.recording_key.split("@");
  return rows.find((r) => r.video_clips.some((c) => c.stamp === stamp && c.clip_pts_start <= pts && pts <= c.clip_pts_end));
}

/**
 * Load runs into the cache of their bundle. The answer is false when the app has a newer analysis than the bundle.
 * A late answer lands in the cache of an event that has left the screen.
 */
async function loadRuns(eventId, runIds, bundle, cache) {
  const current = await Promise.all(runIds.filter((id) => id && !cache.has(id)).map(async (id) => {
    try {
      const run = state.offline
        ? { ...window.__OFFLINE_SNAPSHOT__.runs[id], generated_iso: bundle.generated_iso }
        : await apiFetch(`/api/events/${encodeURIComponent(eventId)}/runs/${encodeURIComponent(id)}`);
      if (run.generated_iso !== bundle.generated_iso) return false;
      cache.set(id, normalizeRunData(run));
    } catch (err) {
      if (err.message === NO_ANSWER) throw err;
      showToast(`${id} did not load. ${err.message}`, "err");
    }
    return true;
  }));
  return current.every(Boolean);
}

let wantedRuns; // The last request for two runs in the open event. An earlier one ends without an effect.

/** Compare two runs. The answer is true when both are on the screen and no later request came meanwhile. */
export async function setRuns(runAId, runBId) {
  // A run is not compared with itself. The two runs change places.
  if (runAId === runBId) [runAId, runBId] = [state.runBId, state.runAId];
  const { eventId, bundle, runCache: cache } = state;
  if (!bundle?.runs.some((r) => r.id === runAId)) {
    showToast("Run A must be a recorded run.", "warn");
    bus.emit("runs:changed"); // The lists show again what stays.
    return false;
  }
  const mine = wantedRuns = {};
  Object.assign(state, { runAId, runBId });
  writeAddress("replaceState");
  const current = await loadRuns(eventId, [runAId, runBId], bundle, cache)
    .catch((err) => { showToast(err.message, "err"); return true; });
  if (wantedRuns !== mine) return false;
  if (!current) {
    await reloadEvent(eventId);
  } else if (cache === state.runCache) { // Otherwise a newer bundle has come with both runs.
    bus.emit("runs:changed");
    bus.emit("cursor:changed", { dist: state.cursorDist, source: "runs" });
  }
  return wantedRuns === mine && [[runAId, state.runAId], [runBId, state.runBId]].every(([asked, shown]) =>
    !asked || (shown === sameRun(asked, bundle, state.bundle) && state.runCache.has(shown)));
}

// ---------- Address ----------
/** Keep the address in step. A linked run stays in it while it is on the screen. The report is a file and keeps its address. */
function writeAddress(method) {
  if (state.offline) return;
  address.set("view", state.view);
  if (state.eventId) { // Until an event is open, the address still names the one to open.
    address.set("event", state.eventId);
    for (const [name, runId] of [["runA", state.runAId], ["runB", state.runBId]]) {
      if (address.get(name) !== runId) address.delete(name);
    }
  }
  if (location.search === `?${address}`) return;
  // Back must not lead to an address that names no event or no tab.
  const present = new URLSearchParams(location.search);
  history[present.has("event") && present.has("view") ? method : "replaceState"](null, "", `?${address}`);
}

// ---------- Jobs ----------
/**
 * Follow the event stream of a job. After a lost connection the browser connects again and the
 * server sends every event again, so `progress` can see an event twice. `error` gets one sentence.
 */
export function followJob(jobId, { progress, done, error }) {
  const source = new EventSource(`/api/jobs/${encodeURIComponent(jobId)}/events`);
  source.addEventListener("progress", (ev) => progress(JSON.parse(ev.data)));
  source.addEventListener("done", (ev) => {
    source.close();
    done(JSON.parse(ev.data));
  });
  source.addEventListener("error", (ev) => {
    if (ev.data) {
      source.close();
      error(JSON.parse(ev.data).error);
    } else if (source.readyState === EventSource.CLOSED) {
      error("The app no longer knows this job. Start it again.");
    }
  });
  return source;
}

const followed = new Set(); // Job IDs. Several entries can share one recalculation.

/** The processing job of the open event that runs. Jobs of one event run in turn, so later ones wait. Without one, the last job. */
export function currentJob() {
  const jobs = state.jobs.get(state.eventId) || [];
  return jobs.find((job) => job.running) || jobs.at(-1);
}

/** Follow a processing job of an event. The driver can open another event meanwhile. A quiet job shows only its failure. */
export function followProcessing(eventId, jobId, { quiet = false } = {}) {
  if (followed.has(jobId)) return;
  followed.add(jobId);
  const job = { running: true, lost: false, events: [], error: "" };
  if (!quiet) state.jobs.set(eventId, [...(state.jobs.get(eventId) || []), job]);
  const show = (change, event) => {
    Object.assign(job, change);
    if (event) job.events[event.seq - 1] = event;
    if (!quiet) bus.emit("job:update");
  };
  show();
  const source = followJob(jobId, {
    progress: (event) => show({ lost: false }, event),
    async done(event) {
      show({ lost: false }, event);
      try {
        await untilAnswered(async () => {
          if (wanted.eventId === eventId) await loadEvent(eventId);
        }, () => show({ lost: true }));
      } catch (err) {
        showNotLoaded(eventId, err);
      }
      show({ running: false, lost: false });
      if (!quiet) {
        showToast(`${eventId} is processed.`, "ok");
        const { warnings } = event.result;
        if (warnings.length) showToast(`${eventId}. ${warnings.join(" ")}`, "warn", 9000);
      }
      await refreshEvents();
    },
    error(message) {
      show({ running: false, lost: false, error: message });
      if (quiet) showToast("The segment analysis and the optimal lap stay as they were until you process the event again.", "warn", 9000);
      else showToast(`${eventId} was not processed. ${message}`, "err", 9000);
    },
  });
  source.addEventListener("error", () => {
    if (source.readyState === EventSource.CONNECTING) show({ lost: true });
  });
}

/** Follow the processing jobs of an event that have not ended. Return its films, which the export dialog follows. */
async function followRunningJobs(eventId) {
  const { jobs } = await apiFetch(`/api/jobs?event_id=${encodeURIComponent(eventId)}`);
  const open = jobs.filter((job) => ["queued", "running"].includes(job.status)).reverse(); // The oldest first.
  for (const { job_id, mode } of open) {
    if (mode !== "film") followProcessing(eventId, job_id, { quiet: mode === "analytics_only" });
  }
  return open.filter((job) => job.mode === "film");
}

export async function startProcessing(eventId, mode) {
  try {
    const { job_id } = await apiFetch(`/api/events/${encodeURIComponent(eventId)}/process`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ mode }),
    });
    followProcessing(eventId, job_id);
  } catch (err) {
    showToast(`${eventId} was not processed. ${err.message}`, "err", 6000);
  }
}

// ---------- Cursor, section and tab ----------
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

function showView(view) {
  state.view = view;
  document.body.className = `theme-${state.theme} view-${view}`;
  bus.emit("view:changed", view);
}

export function setView(view) {
  showView(view);
  writeAddress("pushState");
}

export function toggleTheme() {
  state.theme = state.theme === "dark" ? "light" : "dark";
  document.body.className = `theme-${state.theme} view-${state.view}`;
  try {
    localStorage.setItem("apexhunter_theme", state.theme);
  } catch {}
  bus.emit("theme:changed", state.theme);
}

export function toggleUnits() {
  state.units = state.units === "imperial" ? "metric" : "imperial";
  try {
    localStorage.setItem("apexhunter_units", state.units);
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
