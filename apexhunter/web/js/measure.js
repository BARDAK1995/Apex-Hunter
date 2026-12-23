/** Units and the rules for comparing runs. This module reads no page state, so every page can use it. */

export const MPS_TO_MPH = 2.236936292;
export const MPS_TO_KMH = 3.6;
export const M_TO_FT = 3.280839895;

/** A speed without its unit. */
export function speedIn(metric, mps, digits = 1) {
  if (!Number.isFinite(mps)) return "—";
  return (mps * (metric ? MPS_TO_KMH : MPS_TO_MPH)).toFixed(digits);
}

/** A distance with its unit. */
export function distanceIn(metric, meters, digits = 0) {
  if (!Number.isFinite(meters)) return "—";
  return metric ? `${meters.toFixed(digits)} m` : `${(meters * M_TO_FT).toFixed(digits)} ft`;
}

export function conePenalty(r) {
  return 2 * Number(r.cone_penalties || 0);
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

/** The row of the same recording in another analysis. A recording key is a moment well inside its run. */
export function sameRecording(run, rows) {
  if (!run) return null;
  const [stamp, pts] = run.recording_key.split("@");
  return rows.find((r) => r.video_clips.some((c) => c.stamp === stamp && c.clip_pts_start <= pts && pts <= c.clip_pts_end));
}
