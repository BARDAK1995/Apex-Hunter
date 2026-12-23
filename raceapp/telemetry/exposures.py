"""One clock for recorded exposures, vision observations and replay frames."""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np

from .ingest import _cache_filename
from .mp4_sei import CorruptMp4Error, EncryptedTTVError, extract_mp4_sei


@lru_cache(maxsize=12)
def _alignment(index, mtime, size):
    doc = json.loads(index.read_bytes())
    return {
        (k.rsplit("|", 1)[0], k.rsplit("|", 1)[1]): int(item["used_sh"])
        for k, item in doc.get("pair_sync_cache", {}).items()
        if "used_sh" in item and "|" in k
    }


@lru_cache(maxsize=96)
def _samples(path, mtime, size, cache):
    """Load just the full presentation times and exposure counters."""
    try:
        if cache.is_file():
            with np.load(cache, allow_pickle=False) as a:
                pts, seq = a["t_s"], a["seq"]
        else:
            packet = extract_mp4_sei(path)
            if not packet.get("has_sei"):
                return None
            a = packet["arrays"]
            pts, seq = a["t_s"], a["seq"]
        if len(seq) > 1 and np.all(np.diff(pts) > 0.0) and np.all(np.diff(seq) > 0):
            return pts, seq
    except (OSError, KeyError, ValueError, CorruptMp4Error, EncryptedTTVError):
        pass
    return None


def _table(root, rel):
    if not rel:
        return None
    path = root / rel
    if not path.is_file():
        return None
    st = path.stat()
    return _samples(
        path,
        st.st_mtime_ns,
        st.st_size,
        root / "processed" / "raceapp" / "cache" / _cache_filename(rel, st.st_size, st.st_mtime_ns),
    )


def _translate(t, xs, ys):
    # Extend only the clock offset for padding. Never invent video frames.
    return t + np.interp(t, xs, ys - xs)


@dataclass(frozen=True)
class ExposureClock:
    pts: np.ndarray
    seconds: np.ndarray
    counter_aligned: bool

    def to_run(self, pts):
        return _translate(pts, self.pts, self.seconds)

    def to_media(self, seconds):
        return _translate(seconds, self.seconds, self.pts)


def camera_clock(event_dir, clip, camera, trajectory=None):
    """Match SEI counters to the primary trajectory, retaining PTS as file addresses.

    A camera lacking validated counter alignment can still use a measured
    time offset. It does not inherit a different camera's sequence number.
    """
    root = Path(event_dir)
    offset = float(clip.get("cam_offsets_s", {}).get(camera, 0.0))
    start = float(clip.get("start_run_t", 0.0))
    lo = float(clip.get("clip_pts_start", 0.0))
    pts, times = np.array([lo]), np.array([start])
    seq = None
    if trajectory is not None:
        take = trajectory["clip_idx"] == clip["clip_idx"]
        if take.any():
            pts, times = trajectory["clip_pts_s"][take], trajectory["t_s"][take]
            if "seq" in trajectory:
                seq = trajectory["seq"][take]
    else:
        ref = _table(root, clip.get("relpath"))
        if ref is not None:
            pts, seq = ref
            hi = float(clip.get("clip_pts_end", lo))
            end = float(clip.get("end_run_t", start))
            i, j = [int(np.argmin(abs(pts - t))) for t in (lo, hi)]
            times = start + pts - lo
            if j > i and end > start:
                hz = round((seq[j] - seq[i]) / (end - start))
                if (
                    10 <= hz <= 120
                    and abs((seq[j] - seq[i]) / hz - (end - start)) < 2.0e-6
                    and np.ptp(pts[i : j + 1] - ((seq[i : j + 1] - seq[i]) / hz)) < 1.0 / hz
                ):
                    times = start + (seq - seq[i]) / hz
    fallback = ExposureClock(pts + offset, times, False)
    rel = clip.get("files", {}).get(camera)
    if rel == clip.get("relpath") and rel:
        return ExposureClock(pts, times, seq is not None)
    index = root / "processed" / "raceapp" / "telemetry_index.json"
    if not rel or seq is None or len(seq) < 2 or not index.is_file():
        return fallback
    stat = index.stat()
    shift = _alignment(index, stat.st_mtime_ns, stat.st_size).get((clip.get("stamp"), camera))
    if shift is None:
        return fallback
    cam = _table(root, rel)
    if cam is None:
        return fallback
    cam_pts, cam_seq = cam
    src = cam_seq - shift
    use = (src >= seq[0]) & (src <= seq[-1])
    if use.sum() < 2:
        return fallback
    return ExposureClock(cam_pts[use], np.interp(src[use], seq, times), True)


def measured_frames(event, clip, camera, trajectory, counters):
    """Return exact primary indices and native PTS for camera SEI counters.

    Unlike playback, a measurement needs both the actual image and its own
    retained pose. Reject interpolation across a break in either recording.
    """
    idx = np.flatnonzero(trajectory["clip_idx"] == clip["clip_idx"])
    table = _table(event, clip["files"].get(camera))
    if not len(idx) or not table:
        return
    clock = camera_clock(event, clip, camera, trajectory)
    if not clock.counter_aligned:
        return
    pts, seq = table
    i = np.searchsorted(seq, counters)
    if (i >= len(seq)).any() or not np.array_equal(seq[i], counters):
        return
    if (pts[i] < clock.pts[0]).any() or (pts[i] > clock.pts[-1]).any():
        return
    times = clock.to_run(pts[i])
    primary = trajectory["t_s"][idx]
    j = np.searchsorted(primary, times - 1e-6)
    if (j >= len(idx)).any() or (abs(primary[j] - times) > 1e-6).any():
        return
    return idx[j], pts[i]
