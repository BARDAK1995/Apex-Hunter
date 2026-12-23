/**
 * Synchronized Multi-Camera Tesla Video Deck + Live Canvas Telemetry HUD
 * - Direct RFC 7233 byte-range streaming of native H.264 TeslaCam MP4s (zero pre-render!)
 * - Strict cross-camera sync: t_cam = clip_pts_s + cam_offsets_s[cam]
 * - Layouts: 1-Cam, Front+Rear, 4-Cam Quad, 6-Cam Grid, Run A vs B Split-Screen
 * - Instant A/B blink toggle ('C' key), Same-Meter or Entry-Gate aligned dual replay
 * - Seamless multi-clip join switching + +/-1 frame stepping + live Canvas HUD
 */
import {
  bus,
  clamp,
  distAtRunTime,
  fmtDist,
  fmtNum,
  fmtRoom,
  fmtSigned,
  fmtSpeed,
  getActiveSegment,
  getCourseLength,
  getRunA,
  getRunB,
  getRunBMatchState,
  getRunSummary,
  getSegments,
  hasComparableVideoRunB,
  mediaUrl,
  OPTIMAL_ID,
  sameSection,
  sampleAtDist,
  setCursorDist,
  setRuns,
  setSegment,
  setSyncOption,
  showToast,
  speedUnit,
  state,
  videoLocationAtRunTime,
} from "./store.js";

const CAM_LABELS = {
  front: "FRONT",
  back: "REAR",
  left_pillar: "L PILLAR",
  right_pillar: "R PILLAR",
  left_repeater: "L REPEATER",
  right_repeater: "R REPEATER",
};

const LAYOUT_SPECS = {
  single: (angle) => [{ slot: "main", runSide: "blink", cam: angle }],
  dual_fr: () => [
    { slot: "front", runSide: "blink", cam: "front" },
    { slot: "back", runSide: "blink", cam: "back" },
  ],
  quad: () => [
    { slot: "front", runSide: "blink", cam: "front" },
    { slot: "back", runSide: "blink", cam: "back" },
    { slot: "lr", runSide: "blink", cam: "left_repeater", mirror: true },
    { slot: "rr", runSide: "blink", cam: "right_repeater", mirror: true },
  ],
  six: () => [
    { slot: "lp", runSide: "blink", cam: "left_pillar" },
    { slot: "front", runSide: "blink", cam: "front" },
    { slot: "rp", runSide: "blink", cam: "right_pillar" },
    { slot: "lr", runSide: "blink", cam: "left_repeater", mirror: true },
    { slot: "back", runSide: "blink", cam: "back" },
    { slot: "rr", runSide: "blink", cam: "right_repeater", mirror: true },
  ],
  compare: (angle) => [
    { slot: "cmpA", runSide: "A", cam: angle },
    { slot: "cmpB", runSide: "B", cam: angle },
  ],
};

let tilesContainer, stageEl, hudCanvas, hudCtx, emptyEl, scrubberEl;
let tileEntries = []; // [{ spec, wrap, video, badge, unavail, currentSrc, pendingSeek }]
let playRaf = 0;
let lastFrameTs = 0;
let playRunT = 0; // Active run elapsed seconds during continuous playback
let replayEnd = null; // Where a replay stops that joins several sections
let loadedRuns = null;
let hudRaf = 0;
let seekThrottleTs = 0;
const HUD_G_BLEND_TAU_S = 0.08; // Gentle 80ms smoothing blend at full 60 fps during playback (zero freeze)
let hudGBlend = { ts: 0, runId: null, lat: null, lon: null };

function setVideoLayout(layout) {
  if (!LAYOUT_SPECS[layout]) return;
  state.videoLayout = layout;
  document.querySelectorAll("#videoLayoutPills .pill-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.layout === layout);
  });
  rebuildTiles();
}

function resolveRunForSide(side) {
  if (side === "A") return { run: getRunA(), summary: getRunSummary(state.runAId), tag: "A" };
  if (side === "B") {
    const rb = state.runBId === OPTIMAL_ID ? null : getRunB();
    return { run: rb, summary: getRunSummary(state.runBId), tag: "B" };
  }
  // blink target
  if (state.blinkTarget === "B" && state.runBId && state.runBId !== OPTIMAL_ID && getRunB()) {
    return { run: getRunB(), summary: getRunSummary(state.runBId), tag: "B" };
  }
  return { run: getRunA(), summary: getRunSummary(state.runAId), tag: "A" };
}

function rebuildTiles() {
  if (!tilesContainer || !stageEl) return;
  pausePlayback();
  stageEl.className = `video-stage layout-${state.videoLayout}`;

  const specs = (LAYOUT_SPECS[state.videoLayout] || LAYOUT_SPECS.single)(state.videoAngle);
  tilesContainer.replaceChildren();
  tileEntries = [];

  for (const spec of specs) {
    const wrap = document.createElement("div");
    wrap.className = "video-tile" + (spec.mirror ? " mirror" : "");

    const video = document.createElement("video");
    video.muted = true;
    video.playsInline = true;
    video.setAttribute("muted", "");
    video.setAttribute("playsinline", "");
    video.preload = "metadata";

    const badge = document.createElement("div");
    badge.className = "tile-badge";

    const unavail = document.createElement("div");
    unavail.className = "tile-unavail";
    unavail.hidden = true;

    wrap.append(video, badge, unavail);
    tilesContainer.append(wrap);

    const entry = { spec, wrap, video, badge, unavail, currentSrc: "", pendingSeek: null };
    const applyPendingSeek = () => {
      if (entry.pendingSeek != null && video.readyState >= 1) {
        const target = clamp(entry.pendingSeek, 0, Math.max(0, (video.duration || 60) - 0.02));
        try {
          if (Math.abs(video.currentTime - target) > 0.015) video.currentTime = target;
        } catch {}
        if (video.readyState >= 2) entry.pendingSeek = null;
      }
      if (state.playing) {
        video.playbackRate = state.playbackRate;
        video.play().catch(() => {});
      }
    };
    video.addEventListener("loadedmetadata", applyPendingSeek);
    video.addEventListener("loadeddata", applyPendingSeek);
    video.addEventListener("error", () => {
      unavail.textContent = `Could not decode ${CAM_LABELS[spec.cam] || spec.cam}`;
      unavail.hidden = false;
    });
    tileEntries.push(entry);
  }

  // Toggle compare sync selector visibility
  const cmpWrap = document.getElementById("compareSyncWrap");
  if (cmpWrap) cmpWrap.hidden = state.videoLayout !== "compare";
  const angleSel = document.getElementById("videoAngleSelect");
  if (angleSel) angleSel.hidden = !["single", "compare"].includes(state.videoLayout);

  syncVideosToCursor(true);
  scheduleHudDraw();
}

function targetRunTimeForTile(tile, baseDist) {
  const { run, tag } = resolveRunForSide(tile.spec.runSide);
  if (!run) return { run: null, tag, runT: null };

  // In Ghost Race mode, lock Video B to the exact same elapsed time from the chosen sync gate!
  if (tag === "B") {
    const runA = getRunA();
    const matchB = getRunBMatchState(runA, run, baseDist);
    if (matchB && Number.isFinite(matchB.tB)) {
      return { run, tag, runT: matchB.tB };
    }
  }

  const s = sampleAtDist(run, baseDist);
  return { run, tag, runT: s && Number.isFinite(s.t) ? s.t : null };
}

function syncVideosToCursor(forceSeek = false) {
  if (!tileEntries.length) return;
  const now = performance.now();
  if (!forceSeek && !state.playing && now - seekThrottleTs < 65) {
    scheduleHudDraw();
    return;
  }
  seekThrottleTs = now;

  let anyVideoAvailable = false;
  let metaText = "—";

  for (const entry of tileEntries) {
    const { run, summary, tag } = resolveRunForSide(entry.spec.runSide);
    const { runT } = targetRunTimeForTile(entry, state.cursorDist);
    const camLabel = CAM_LABELS[entry.spec.cam] || entry.spec.cam.toUpperCase();
    const runLbl = summary?.label || (tag === "A" ? "Run A" : "Run B");

    entry.badge.className = `tile-badge badge-${tag.toLowerCase()}`;
    entry.badge.textContent = state.videoLayout === "compare" ? `${tag}: ${runLbl} · ${camLabel}` : `${camLabel}${tag === "B" ? ` (${runLbl})` : ""}`;

    if (state.offline) {
      entry.unavail.textContent = "Offline snapshot · run local server for native MP4 playback";
      entry.unavail.hidden = false;
      continue;
    }

    if (!run || !Number.isFinite(runT)) {
      entry.unavail.textContent = run ? "Outside run coverage" : (state.runBId === OPTIMAL_ID && tag === "B" ? "Select a real Run B for video compare" : "No run loaded");
      entry.unavail.hidden = false;
      entry.video.pause();
      continue;
    }

    const loc = videoLocationAtRunTime(run, runT, entry.spec.cam);
    if (!loc || !loc.available || !loc.relpath) {
      entry.unavail.textContent = `${camLabel} clip unavailable`;
      entry.unavail.hidden = false;
      entry.video.pause();
      if (entry.currentSrc) {
        entry.currentSrc = "";
        entry.pendingSeek = null;
        entry.video.removeAttribute("src");
        entry.video.load();
      }
      continue;
    }

    anyVideoAvailable = true;
    entry.unavail.hidden = true;
    const url = mediaUrl(loc.relpath);

    if (entry.currentSrc !== url) {
      entry.currentSrc = url;
      entry.pendingSeek = loc.pts_s;
      entry.video.src = url;
      entry.video.load();
    } else if (entry.video.readyState >= 1) {
      const drift = Math.abs(entry.video.currentTime - loc.pts_s);
      const thresh = state.playing ? 0.24 : 0.025;
      if (forceSeek || drift > thresh) {
        if (!entry.video.seeking || forceSeek) {
          try {
            entry.video.currentTime = clamp(loc.pts_s, 0, Math.max(0, (entry.video.duration || 60) - 0.02));
          } catch {}
        }
      }
      if (state.playing) {
        if (entry.video.playbackRate !== state.playbackRate) entry.video.playbackRate = state.playbackRate;
        if (entry.video.paused) entry.video.play().catch(() => {});
      } else if (!entry.video.paused) {
        entry.video.pause();
      }
    } else {
      entry.pendingSeek = loc.pts_s;
    }

    if (entry === tileEntries[0]) {
      const seqStr = loc.seq != null ? `seq ${loc.seq}` : "";
      metaText = `${loc.clip.stamp || ""} · PTS ${loc.pts_s.toFixed(2)}s ${seqStr}`.trim();
    }
  }

  if (emptyEl) emptyEl.hidden = anyVideoAvailable || state.offline;

  // Update clock badge & scrubber
  const masterRun = resolveRunForSide("blink").run || getRunA();
  const curS = masterRun ? sampleAtDist(masterRun, state.cursorDist) : null;
  const clockEl = document.getElementById("videoClockBadge");
  if (clockEl) clockEl.textContent = Number.isFinite(curS?.t) ? `${curS.t.toFixed(2)} s` : `${fmtDist(state.cursorDist)}`;
  const metaEl = document.getElementById("videoMetaInfo");
  if (metaEl) metaEl.textContent = metaText;
  if (scrubberEl) {
    scrubberEl.max = String(Math.max(10, getCourseLength()));
    scrubberEl.value = String(state.cursorDist);
  }
  scheduleHudDraw();
}

// ---------- Playback Engine ----------
function playbackEnd() {
  return replayEnd ?? getActiveSegment()?.end_m ?? getCourseLength();
}

function startPlayback() {
  const master = resolveRunForSide(state.videoLayout === "compare" ? "A" : "blink").run;
  if (!master) return;
  if (state.cursorDist >= playbackEnd() - 1.0) {
    setCursorDist(getActiveSegment()?.start_m ?? 0, "video");
  }
  const s0 = sampleAtDist(master, state.cursorDist);
  playRunT = Number.isFinite(s0?.t) ? s0.t : 0;
  state.playing = true;

  const btn = document.getElementById("btnPlay");
  if (btn) btn.textContent = "❚❚ Pause";

  syncVideosToCursor(true);
  for (const e of tileEntries) {
    if (e.video.readyState >= 1 && e.unavail.hidden) {
      e.video.playbackRate = state.playbackRate;
      e.video.play().catch(() => {});
    }
  }

  const tick = (now) => {
    if (!state.playing) return;
    const dt = Math.min(0.1, (now - lastFrameTs) / 1000) * state.playbackRate;
    lastFrameTs = now;
    playRunT += dt;

    const nextDist = distAtRunTime(master, playRunT);
    const stopDist = playbackEnd();

    if (!Number.isFinite(nextDist) || nextDist >= stopDist - 0.15) {
      setCursorDist(stopDist, "video");
      pausePlayback();
      return;
    }

    setCursorDist(nextDist, "video");
    syncVideosToCursor(false);
    playRaf = requestAnimationFrame(tick);
  };
  // The clock starts at the first frame. Its time can lie before the present moment.
  playRaf = requestAnimationFrame((now) => {
    lastFrameTs = now;
    playRaf = requestAnimationFrame(tick);
  });
}

export function pausePlayback() {
  state.playing = false;
  hudGBlend.ts = 0;
  cancelAnimationFrame(playRaf);
  playRaf = 0;
  for (const e of tileEntries) {
    try { e.video.pause(); } catch {}
  }
  const btn = document.getElementById("btnPlay");
  if (btn) btn.textContent = "▶ Play";
  scheduleHudDraw();
}

/** Play one section from its entry, or play on to `endM` when a stretch joins several sections. */
export function replaySegment(segmentId, endM = null) {
  pausePlayback();
  setSegment(segmentId, { jumpToEntry: true });
  replayEnd = endM;
  startPlayback();
}

/**
 * Load another run as Run B and start both cars together at the entry of one section.
 * The answer is false when the run did not load or the driver has chosen something else meanwhile.
 */
export async function ghostRace(runId, segmentId) {
  const asked = getSegments().find((s) => s.id === segmentId);
  // Run A cannot race itself. It keeps the present Run B when the caller names Run A.
  if (runId !== state.runAId && !await setRuns(state.runAId, runId)) return false;
  const section = sameSection(asked, getSegments()); // A newer analysis can come with the run.
  if (!section) return false;
  setSegment(section.id, { jumpToEntry: true });
  setSyncOption(`seg:${section.id}`, { autoCompareVideo: true });
  return true;
}

/** Play a rear-camera sighting at half speed, from one second before it to one second after it. */
export function playSighting(player, cue, onMissing) {
  player.onerror = onMissing;
  player.onloadedmetadata = () => {
    player.currentTime = Math.max(0, cue.pts_s - 1);
    player.playbackRate = 0.5;
    player.play().catch(() => {});
  };
  player.ontimeupdate = () => {
    if (!player.paused && player.currentTime >= cue.pts_s + 1) player.pause();
  };
  player.src = mediaUrl(cue.relpath);
  player.preload = "metadata";
  player.load();
}

export function togglePlayback() {
  if (state.playing) pausePlayback();
  else startPlayback();
}

export function stepFrame(dir) {
  pausePlayback();
  const master = resolveRunForSide("blink").run || getRunA();
  if (!master) return;
  const s = sampleAtDist(master, state.cursorDist);
  if (Number.isFinite(s?.t)) {
    const nextT = Math.max(0, s.t + dir * (1 / 36));
    const nextD = distAtRunTime(master, nextT);
    if (Number.isFinite(nextD) && Math.abs(nextD - state.cursorDist) > 0.05) {
      setCursorDist(nextD, "step");
      syncVideosToCursor(true);
      return;
    }
  }
  setCursorDist(state.cursorDist + dir * 1.0, "step");
  syncVideosToCursor(true);
}

export function toggleBlinkRun() {
  if (!state.runBId || state.runBId === OPTIMAL_ID) return;
  state.blinkTarget = state.blinkTarget === "A" ? "B" : "A";
  const btn = document.getElementById("btnBlinkToggle");
  if (btn) {
    btn.textContent = state.blinkTarget === "A" ? "Run A" : "Run B";
    btn.classList.toggle("active-amber", state.blinkTarget === "B");
  }
  syncVideosToCursor(true);
}

// ---------- Live Crisp Canvas Telemetry HUD ----------
function drawWheel(cx, cy, steerDeg) {
  const r = 17;
  hudCtx.save();
  hudCtx.translate(cx, cy);
  hudCtx.rotate((steerDeg * Math.PI) / 180);
  hudCtx.strokeStyle = "#c084fc";
  hudCtx.lineWidth = 3;
  hudCtx.beginPath();
  hudCtx.arc(0, 0, r, 0, Math.PI * 2);
  hudCtx.stroke();
  hudCtx.beginPath();
  hudCtx.moveTo(-r + 2, 0);
  hudCtx.lineTo(r - 2, 0);
  hudCtx.moveTo(0, 0);
  hudCtx.lineTo(0, r - 2);
  hudCtx.stroke();
  // Top center marker
  hudCtx.fillStyle = "#fde047";
  hudCtx.beginPath();
  hudCtx.arc(0, -r, 2.8, 0, Math.PI * 2);
  hudCtx.fill();
  hudCtx.restore();
}

function drawGCircle(cx, cy, latG, lonG) {
  const r = 19;
  hudCtx.strokeStyle = "rgba(255,255,255,0.28)";
  hudCtx.lineWidth = 1;
  hudCtx.beginPath();
  hudCtx.arc(cx, cy, r, 0, Math.PI * 2);
  hudCtx.arc(cx, cy, r * 0.66, 0, Math.PI * 2);
  hudCtx.stroke();
  hudCtx.beginPath();
  hudCtx.moveTo(cx - r, cy); hudCtx.lineTo(cx + r, cy);
  hudCtx.moveTo(cx, cy - r); hudCtx.lineTo(cx, cy + r);
  hudCtx.stroke();
  hudCtx.fillStyle = "#f43f5e";
  hudCtx.beginPath();
  hudCtx.arc(cx + clamp(latG / 1.5, -1, 1) * r, cy + clamp(lonG / 1.5, -1, 1) * r, 3.6, 0, Math.PI * 2);
  hudCtx.fill();
}

function drawHud() {
  hudRaf = 0;
  if (!hudCanvas || !hudCtx) return;
  const W = hudCanvas.clientWidth;
  const H = hudCanvas.clientHeight;
  if (W < 40 || H < 40) return;

  const dpr = window.devicePixelRatio || 1;
  if (hudCanvas.width !== Math.round(W * dpr) || hudCanvas.height !== Math.round(H * dpr)) {
    hudCanvas.width = Math.round(W * dpr);
    hudCanvas.height = Math.round(H * dpr);
  }
  hudCtx.setTransform(dpr, 0, 0, dpr, 0, 0);
  hudCtx.clearRect(0, 0, W, H);

  if (!state.videoHud) return;
  const { run, tag } = resolveRunForSide(state.videoLayout === "compare" ? "A" : "blink");
  const runB = getRunB();
  if (!run) return;
  const s = sampleAtDist(run, state.cursorDist);
  if (!s) return;

  // Compact bottom motorsport HUD bar (does not obscure cones/apex in center of frame!)
  const barH = 54;
  const barY = H - barH - 8;
  const barW = Math.min(W - 16, 470);
  const barX = (W - barW) / 2;

  hudCtx.save();
  hudCtx.fillStyle = "rgba(8, 13, 19, 0.78)";
  hudCtx.strokeStyle = tag === "A" ? "rgba(56, 189, 248, 0.45)" : "rgba(245, 158, 11, 0.55)";
  hudCtx.lineWidth = 1;
  hudCtx.beginPath();
  hudCtx.roundRect(barX, barY, barW, barH, 8);
  hudCtx.fill();
  hudCtx.stroke();

  // 1. Digital Speed
  hudCtx.fillStyle = "#ffffff";
  hudCtx.font = "800 24px Consolas, monospace";
  hudCtx.textAlign = "right";
  hudCtx.fillText(fmtSpeed(s.speed_mps, 0), barX + 60, barY + 32);
  hudCtx.fillStyle = "#38bdf8";
  hudCtx.font = "700 12px Consolas, monospace";
  hudCtx.fillText(speedUnit().toUpperCase(), barX + 60, barY + 45);

  // A narrow deck has no room for the wheel and the G-circle.
  const wide = barW >= 440;
  if (wide) drawWheel(barX + 94, barY + barH / 2, s.steer_deg || 0);

  // 3. Throttle & Brake / Regen Bars
  const pX = barX + (wide ? 126 : 72);
  const pW = 92;
  const throttle = clamp(s.throttle_pct || 0, 0, 100);
  hudCtx.fillStyle = "rgba(255,255,255,0.12)";
  hudCtx.fillRect(pX, barY + 14, pW, 9);
  hudCtx.fillStyle = "#10b981";
  hudCtx.fillRect(pX, barY + 14, (pW * throttle) / 100, 9);
  hudCtx.fillStyle = "#eef4f8";
  hudCtx.font = "700 12px Consolas, monospace";
  hudCtx.textAlign = "left";
  hudCtx.fillText(`THR ${throttle.toFixed(0)}%`, pX, barY + 11);

  // Brake / Regen Pill (only flag EV REGEN when off throttle or explicit lift_regen!)
  const isBrake = Boolean(s.brake) || s.brake_state === "mech_brake" || s.brake_state === "trail_brake";
  const isRegen = !isBrake && (
    s.brake_state === "lift_regen" ||
    s.brake_state === "regen" ||
    (throttle < 8 && (s.lon_g ?? 0) < -0.12)
  );
  hudCtx.fillStyle = isBrake ? "#f43f5e" : isRegen ? "#fb923c" : "rgba(255,255,255,0.10)";
  hudCtx.beginPath();
  hudCtx.roundRect(pX, barY + 29, pW, 16, 4);
  hudCtx.fill();
  hudCtx.fillStyle = isBrake || isRegen ? "#090d12" : "#94a3b8";
  hudCtx.textAlign = "center";
  hudCtx.fillText(isBrake ? "BRAKE ON" : isRegen ? "EV REGEN" : "BRAKE OFF", pX + pW / 2, barY + 41);

  // 4. G-Circle & Full-Rate Smooth G Readout (braking lon_g < 0 => UP; accelerating lon_g > 0 => DOWN)
  const rawLat = Number.isFinite(s.lat_g) ? s.lat_g : 0;
  const rawLon = Number.isFinite(s.lon_g) ? s.lon_g : 0;
  const nowHud = performance.now();
  let dispLat = rawLat;
  let dispLon = rawLon;
  let dispComb = Number.isFinite(s.combined_g) ? s.combined_g : Math.hypot(rawLat, rawLon);
  if (state.playing && hudGBlend.runId === run.id && hudGBlend.ts > 0 && hudGBlend.lat != null && hudGBlend.lon != null) {
    const dtS = clamp((nowHud - hudGBlend.ts) / 1000, 0, 0.25);
    const alpha = 1 - Math.exp(-dtS / HUD_G_BLEND_TAU_S);
    dispLat = hudGBlend.lat + alpha * (rawLat - hudGBlend.lat);
    dispLon = hudGBlend.lon + alpha * (rawLon - hudGBlend.lon);
    dispComb = Math.hypot(dispLat, dispLon);
  }
  hudGBlend = { ts: nowHud, runId: run.id, lat: dispLat, lon: dispLon };

  if (wide) drawGCircle(barX + 252, barY + barH / 2, dispLat, dispLon);

  // 5. G Readout (full 60 fps smooth update), Delta & Cone Clearance
  const infoX = barX + (wide ? 284 : 174);
  hudCtx.textAlign = "left";
  hudCtx.fillStyle = "#eef4f8";
  hudCtx.font = "700 12px Consolas, monospace";
  hudCtx.fillText(`${fmtNum(dispComb, 2)}G  (L ${fmtSigned(dispLat, 2)})`, infoX, barY + 17);

  const matchB = runB && tag === "A" ? getRunBMatchState(run, runB, state.cursorDist) : null;
  const dt = matchB?.dtFromSync;
  if (Number.isFinite(dt)) {
    hudCtx.fillStyle = dt <= 0 ? "#10b981" : "#f43f5e";
    const syncTag = matchB.isMidCourse ? ` (${matchB.anchorLabel})` : "";
    hudCtx.fillText(`Δt ${fmtSigned(dt, 2, "s")}${syncTag}`, infoX, barY + 32);
  }
  if (Number.isFinite(s.clearance_min_m)) {
    hudCtx.fillStyle = s.clearance_min_m < 0.30 ? "#f43f5e" : "#fbbf24";
    hudCtx.fillText(`Room ${fmtRoom(s.clearance_min_m)}`, infoX, barY + 47);
  }
  hudCtx.restore();
}

function scheduleHudDraw() {
  if (!hudRaf) hudRaf = requestAnimationFrame(drawHud);
}

export function initVideoDeck() {
  stageEl = document.getElementById("videoStage");
  tilesContainer = document.getElementById("videoTiles");
  hudCanvas = document.getElementById("videoHudCanvas");
  emptyEl = document.getElementById("videoEmptyOverlay");
  scrubberEl = document.getElementById("courseScrubber");
  if (!stageEl || !tilesContainer) return;
  hudCtx = hudCanvas?.getContext("2d");

  // Layout switcher
  document.querySelectorAll("#videoLayoutPills .pill-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      setVideoLayout(btn.dataset.layout);
    });
  });

  const angleSel = document.getElementById("videoAngleSelect");
  angleSel?.addEventListener("change", () => {
    state.videoAngle = angleSel.value;
    rebuildTiles();
  });

  document.getElementById("btnBlinkToggle")?.addEventListener("click", toggleBlinkRun);

  const hudBtn = document.getElementById("btnVideoHud");
  hudBtn?.addEventListener("click", () => {
    state.videoHud = !state.videoHud;
    hudBtn.classList.toggle("active", state.videoHud);
    scheduleHudDraw();
  });

  document.getElementById("btnPlay")?.addEventListener("click", togglePlayback);
  document.getElementById("btnStepBack")?.addEventListener("click", () => stepFrame(-1));
  document.getElementById("btnStepFwd")?.addEventListener("click", () => stepFrame(1));

  const rateSel = document.getElementById("playbackRate");
  rateSel?.addEventListener("change", () => {
    state.playbackRate = Number(rateSel.value) || 1.0;
    for (const e of tileEntries) e.video.playbackRate = state.playbackRate;
  });

  scrubberEl?.addEventListener("input", () => {
    pausePlayback();
    setCursorDist(Number(scrubberEl.value), "scrubber");
    syncVideosToCursor(true);
  });

  // Jump buttons
  const jumpTo = (kind) => {
    pausePlayback();
    const seg = getActiveSegment();
    const runA = getRunA();
    if (!seg) {
      if (kind === "entry") setCursorDist(0, "jump");
      else if (kind === "exit") setCursorDist(getCourseLength(), "jump");
      else if (kind === "brake" && runA?.braking_zones?.length) setCursorDist(runA.braking_zones[0].start_m, "jump");
      else setCursorDist(getCourseLength() / 2, "jump");
    } else {
      const segA = runA?.segmentMap?.get(String(seg.id));
      if (kind === "entry") setCursorDist(seg.start_m, "jump");
      else if (kind === "apex") setCursorDist(seg.apex_m ?? (seg.start_m + seg.end_m) / 2, "jump");
      else if (kind === "exit") setCursorDist(seg.end_m, "jump");
      else if (kind === "brake") {
        const bm = segA?.brake_start_m ?? seg.braking_zone?.start_m ?? seg.start_m;
        setCursorDist(bm, "jump");
      }
    }
    syncVideosToCursor(true);
  };
  document.getElementById("btnJumpEntry")?.addEventListener("click", () => jumpTo("entry"));
  document.getElementById("btnJumpApex")?.addEventListener("click", () => jumpTo("apex"));
  document.getElementById("btnJumpExit")?.addEventListener("click", () => jumpTo("exit"));
  document.getElementById("btnJumpBrake")?.addEventListener("click", () => jumpTo("brake"));

  new ResizeObserver(scheduleHudDraw).observe(stageEl);

  const showRuns = () => {
    const runs = [state.eventId, state.runAId, state.runBId].join("/");
    if (runs === loadedRuns) {
      syncVideosToCursor(true); // A newer analysis of the same runs. The playback goes on.
      return;
    }
    loadedRuns = runs;
    replayEnd = null;
    state.blinkTarget = "A";
    const blinkBtn = document.getElementById("btnBlinkToggle");
    if (blinkBtn) { blinkBtn.textContent = "Run A"; blinkBtn.classList.remove("active-amber"); }
    rebuildTiles();
  };
  bus.on("bundle:loaded", showRuns);
  bus.on("runs:changed", showRuns);
  bus.on("segment:changed", () => { replayEnd = null; });
  bus.on("cursor:changed", ({ source }) => {
    if (source === "video") {
      scheduleHudDraw();
      if (scrubberEl) scrubberEl.value = String(state.cursorDist);
      const master = resolveRunForSide("blink").run || getRunA();
      const s = master ? sampleAtDist(master, state.cursorDist) : null;
      const clockEl = document.getElementById("videoClockBadge");
      if (clockEl && Number.isFinite(s?.t)) clockEl.textContent = `${s.t.toFixed(2)} s`;
      return;
    }
    syncVideosToCursor(source !== "hover");
  });
  bus.on("video:focus", ({ camera }) => {
    if (camera && CAM_LABELS[camera]) {
      state.videoAngle = camera;
      if (angleSel) angleSel.value = camera;
      rebuildTiles();
    }
  });
  bus.on("units:changed", scheduleHudDraw);
  bus.on("sync:changed", (ev) => {
    if (ev?.autoCompareVideo) {
      if (hasComparableVideoRunB()) {
        if (state.videoLayout !== "compare") {
          setVideoLayout("compare");
          return;
        }
      } else if (state.runBId === OPTIMAL_ID) {
        showToast("Gate synced on Map & Telemetry (pick a recorded Run B for A vs B video).", "info", 2800);
      }
    }
    syncVideosToCursor(true);
  });
  bus.on("view:changed", () => setTimeout(scheduleHudDraw, 30));

  rebuildTiles();
}
