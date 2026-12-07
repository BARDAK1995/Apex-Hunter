"""Event discovery, ZIP handling, pure-Python SEI caching, cross-camera sync & stream chaining."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import tempfile
import zipfile
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import numpy as np

from .mp4_sei import (
    CorruptMp4Error,
    EncryptedTTVError,
    extract_mp4_sei,
    extract_mp4_sei_sync_window,
    is_encrypted_ttv_header,
)

CLIP_RE = re.compile(r"^(\d{4}-\d\d-\d\d_\d\d-\d\d-\d\d)-([a-zA-Z0-9_]+)\.mp4$", re.IGNORECASE)
IGNORED_AUX_MP4S = {"event.mp4"}
STAMP_FMT = "%Y-%m-%d_%H-%M-%S"
CAMERA_PREFERENCE = ("front", "left_pillar", "right_pillar", "left_repeater", "right_repeater", "back")
METRES_PER_DEGREE = 111320.0
MAX_JOIN_GAP_S = 2.2
MAX_JOIN_SEQ = 85
INTERNAL_SPLIT_GAP_S = 2.0


def atomic_write_json(path: Path, obj: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=2, allow_nan=False), encoding="utf-8")
    tmp.replace(path)


def _camera_rank(cam: str) -> Tuple[int, str]:
    try:
        return (CAMERA_PREFERENCE.index(cam), cam)
    except ValueError:
        return (len(CAMERA_PREFERENCE), cam)


def _cache_filename(relpath: str) -> str:
    h = hashlib.sha1(relpath.encode("utf-8")).hexdigest()[:12]
    stem = Path(relpath).stem
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", stem)
    return f"{safe}__{h}.npz"


@dataclass
class ClipRecord:
    relpath: str
    abs_path: Path
    stamp: str
    stamp_epoch: float
    camera: str
    size: int
    mtime_ns: int
    duration_s: float
    frame_count: int
    seq_start: int
    seq_end: int
    has_sei: bool
    status: str  # "ok" | "no_sei" | "encrypted_ttv" | "corrupt" | "parked_skipped"
    cache_path: Optional[Path] = None
    arrays: Optional[Dict[str, np.ndarray]] = None
    sync_only: bool = False


@dataclass
class StreamPiece:
    clip: ClipRecord
    files_by_cam: Dict[str, str]
    cam_offsets_s: Dict[str, float]
    data: Dict[str, np.ndarray]
    time_offset_s: float = 0.0


@dataclass
class ChainedStream:
    stream_id: int
    pieces: List[StreamPiece]
    origin_lat: float
    origin_lon: float
    t_s: np.ndarray
    seq: np.ndarray
    clip_idx: np.ndarray
    clip_pts_s: np.ndarray
    raw_east_m: np.ndarray
    raw_north_m: np.ndarray
    lat: np.ndarray
    lon: np.ndarray
    heading_deg: np.ndarray
    speed_mps: np.ndarray
    pedal_pct: np.ndarray
    brake_flag: np.ndarray
    steer_deg: np.ndarray
    ax: np.ndarray
    ay: np.ndarray
    az: np.ndarray
    is_gap_after: np.ndarray
    join_gaps: List[Dict[str, float]] = field(default_factory=list)

    def wall_epoch(self, idx: int) -> float:
        p = self.pieces[int(self.clip_idx[idx])]
        return p.clip.stamp_epoch + float(self.clip_pts_s[idx])


def _is_macos_junk_path(rel_posix: str) -> bool:
    """Ignore macOS AppleDouble (`._*`), hidden dotfiles, and `__MACOSX/` archive/USB metadata."""
    parts = [pt for pt in rel_posix.replace("\\", "/").split("/") if pt]
    if not parts:
        return True
    if any(pt == "__MACOSX" or pt.startswith(".") for pt in parts[:-1]):
        return True
    name = parts[-1]
    return name.startswith("._") or name.startswith(".")


def _unpack_new_zips(
    raw_dir: Path,
    extracted_root: Path,
    existing_basenames: set,
    issues: List[Dict[str, str]],
) -> List[Path]:
    """Extract MP4 members from ZIP archives in raw/ into processed/raceapp/extracted/ when not already present."""
    extracted_paths: List[Path] = []
    zip_files = []
    for parent, dirs, entries in os.walk(raw_dir):
        dirs[:] = [d for d in dirs if d.casefold() not in {"restofit", "__macosx"} and not d.startswith(".")]
        for f in entries:
            if not f.startswith(".") and not f.startswith("._") and f.lower().endswith(".zip"):
                zip_files.append(Path(parent) / f)
    zip_files.sort()

    for zp in zip_files:
        rel_zip = zp.relative_to(raw_dir).as_posix()
        try:
            with zipfile.ZipFile(zp, "r") as zf:
                mp4_infos = [
                    info
                    for info in zf.infolist()
                    if not info.is_dir()
                    and not _is_macos_junk_path(info.filename)
                    and info.filename.lower().endswith(".mp4")
                ]
                if not mp4_infos:
                    issues.append({"relpath": f"raw/{rel_zip}", "code": "empty_zip", "message": "ZIP contains no MP4 recordings"})
                    continue
                dest_dir = extracted_root / re.sub(r"[^A-Za-z0-9_.-]+", "_", zp.stem)
                for info in mp4_infos:
                    base = Path(info.filename.replace("\\", "/")).name
                    if not base or base.casefold() in IGNORED_AUX_MP4S:
                        continue
                    if base.casefold() in existing_basenames:
                        continue
                    dest_dir.mkdir(parents=True, exist_ok=True)
                    target = dest_dir / base
                    if not target.exists():
                        with tempfile.NamedTemporaryFile(dir=dest_dir, delete=False, suffix=".partial") as tmp:
                            tmp_path = Path(tmp.name)
                            try:
                                with zf.open(info, "r") as src:
                                    shutil.copyfileobj(src, tmp, 1024 * 1024)
                            except BaseException:
                                tmp.close()
                                tmp_path.unlink(missing_ok=True)
                                raise
                        tmp_path.replace(target)
                    existing_basenames.add(base.casefold())
                    extracted_paths.append(target)
        except (zipfile.BadZipFile, OSError, ValueError) as exc:
            issues.append({"relpath": f"raw/{rel_zip}", "code": "corrupt", "message": f"Failed reading ZIP archive: {exc}"})
    return extracted_paths


def _discover_mp4s(
    event_dir: Path,
    issues: List[Dict[str, str]],
) -> List[Tuple[Path, str, str, float, str, int, int, bool]]:
    """Find all TeslaCam MP4s under raw/ (ignoring excluded/, raw/restofit/, and macOS metadata).

    Returns list of (abs_path, relpath, stamp_str, stamp_epoch, camera, size, mtime_ns, is_encrypted_ttv).
    """
    raw_dir = event_dir / "raw"
    if not raw_dir.is_dir():
        raw_dir.mkdir(parents=True, exist_ok=True)
        return []

    loose_mp4s: List[Path] = []
    for parent, dirs, entries in os.walk(raw_dir):
        dirs[:] = sorted(d for d in dirs if d.casefold() not in {"restofit", "__macosx"} and not d.startswith("."))
        for f in sorted(entries):
            if not f.startswith(".") and not f.startswith("._") and f.lower().endswith(".mp4"):
                loose_mp4s.append(Path(parent) / f)

    # Also skip ZIP members explicitly moved into event/excluded/
    excluded_names: set = set()
    excluded_dir = event_dir / "excluded"
    if excluded_dir.is_dir():
        for parent, _, entries in os.walk(excluded_dir):
            for f in entries:
                if f.lower().endswith(".mp4"):
                    excluded_names.add(f.casefold())

    existing_names = {p.name.casefold() for p in loose_mp4s} | excluded_names
    extracted_root = event_dir / "processed" / "raceapp" / "extracted"
    extracted = _unpack_new_zips(raw_dir, extracted_root, existing_names, issues)
    all_mp4s = loose_mp4s + extracted

    # Deduplicate identical (stamp, camera) clips across overlapping SavedClips folders / ZIPs:
    # prefer valid non-encrypted ftyp MP4 > largest (most complete) file > loose raw/ copy > path order.
    seen: Dict[Tuple[str, str], Tuple[Tuple[int, int, int], Tuple[Path, str, str, float, str, int, int, bool]]] = {}
    extracted_prefix = "processed/raceapp/extracted/"
    for p in sorted(all_mp4s):
        if p.name.casefold() in IGNORED_AUX_MP4S:
            continue
        rel = p.relative_to(event_dir).as_posix()
        m = CLIP_RE.fullmatch(p.name)
        if not m:
            # Still detect encrypted TTV even if renamed
            try:
                with p.open("rb") as fp:
                    hdr = fp.read(16)
                if is_encrypted_ttv_header(hdr):
                    issues.append({"relpath": rel, "code": "encrypted_ttv", "message": "Encrypted Tesla clip — decrypt before upload"})
                else:
                    issues.append({"relpath": rel, "code": "unrecognized_name", "message": "Filename does not match TeslaCam YYYY-MM-DD_HH-MM-SS-camera.mp4"})
            except OSError as exc:
                issues.append({"relpath": rel, "code": "corrupt", "message": str(exc)})
            continue
        stamp_str = m.group(1)
        cam = m.group(2).lower()
        try:
            dt = datetime.strptime(stamp_str, STAMP_FMT)
        except ValueError:
            issues.append({"relpath": rel, "code": "unrecognized_name", "message": f"Invalid timestamp in filename: {stamp_str}"})
            continue
        epoch = (dt - datetime(1970, 1, 1)).total_seconds()
        key = (stamp_str, cam)
        try:
            st = p.stat()
            st_size = int(st.st_size)
            st_mtime_ns = int(st.st_mtime_ns)
            with p.open("rb") as fp:
                hdr = fp.read(16)
            is_valid_ftyp = 1 if (len(hdr) >= 8 and hdr[4:8] == b"ftyp") else 0
            is_ttv = is_encrypted_ttv_header(hdr)
        except OSError:
            st_size = -1
            st_mtime_ns = 0
            is_valid_ftyp = 0
            is_ttv = False
        is_loose = 0 if rel.startswith(extracted_prefix) else 1
        rank = (is_valid_ftyp, st_size, is_loose)
        entry = (p, rel, stamp_str, epoch, cam, st_size, st_mtime_ns, is_ttv)
        if key not in seen or rank > seen[key][0]:
            seen[key] = (rank, entry)

    return sorted((v[1] for v in seen.values()), key=lambda x: (x[2], _camera_rank(x[4]), x[1]))


def _ensure_arrays(rec: ClipRecord, full_required: bool = False) -> Optional[Dict[str, np.ndarray]]:
    """Lazily load cached .npz arrays (or re-extract sync window) for a ClipRecord when needed."""
    if rec.arrays is not None and (not full_required or not rec.sync_only):
        return rec.arrays
    if rec.cache_path is not None and rec.cache_path.is_file():
        try:
            with np.load(rec.cache_path) as npz:
                rec.arrays = {k: npz[k] for k in npz.files}
            rec.sync_only = False
            return rec.arrays
        except Exception:
            pass
    if rec.status == "ok" and rec.abs_path.is_file():
        try:
            res = extract_mp4_sei(rec.abs_path) if full_required else extract_mp4_sei_sync_window(rec.abs_path)
            if res.get("has_sei"):
                rec.arrays = res["arrays"]
                rec.sync_only = bool(res.get("sync_only", False))
                return rec.arrays
        except Exception:
            return None
    return None


def _best_sync_window_center_t(arr: Dict[str, np.ndarray], window_s: float = 11.0) -> float:
    """Find presentation timestamp (s) of the highest-activity ~11s window for cross-camera sync."""
    t = arr["t_s"]
    n = len(t)
    if n < 60:
        return float(t[n // 2]) if n else 0.0
    t0 = float(t[0])
    t1 = float(t[-1])
    if t1 - t0 <= window_s + 2.0:
        return 0.5 * (t0 + t1)

    steer = arr["steer_deg"]
    spd = arr["speed_mps"]
    ax = arr["ax"]
    best_score = -1.0
    best_t = 0.5 * (t0 + t1)
    step_s = 4.0
    cur = t0
    while cur + window_s <= t1 + 0.5:
        lo = int(np.searchsorted(t, cur))
        hi = int(np.searchsorted(t, cur + window_s))
        if hi - lo >= 40:
            sc = (
                float(np.std(steer[lo:hi])) / 5.0
                + float(np.std(spd[lo:hi])) / 1.5
                + float(np.std(ax[lo:hi])) / 1.0
            )
            if sc > best_score:
                best_score = sc
                best_t = cur + 0.5 * window_s
        cur += step_s
    return float(best_t)


def _load_or_extract_clip(
    item: Tuple[Path, str, str, float, str, int, int, bool],
    prev_clips: Dict[str, dict],
    cache_dir: Path,
    load_arrays: bool = True,
    sync_target_t_s: Optional[float] = None,
) -> Tuple[ClipRecord, Optional[Dict[str, str]], bool]:
    """Load clip metadata/arrays from cache or extract fresh SEI. Returns (record, issue, was_cache_hit)."""
    p, rel, stamp_str, epoch, cam, size, mtime_ns, is_ttv = item
    if size < 0:
        try:
            st = p.stat()
            size, mtime_ns = int(st.st_size), int(st.st_mtime_ns)
        except OSError as exc:
            rec = ClipRecord(
                relpath=rel, abs_path=p, stamp=stamp_str, stamp_epoch=epoch, camera=cam,
                size=0, mtime_ns=0, duration_s=0.0, frame_count=0,
                seq_start=-1, seq_end=-1, has_sei=False, status="corrupt",
            )
            return rec, {"relpath": rel, "code": "corrupt", "message": str(exc)}, False

    if is_ttv:
        rec = ClipRecord(
            relpath=rel, abs_path=p, stamp=stamp_str, stamp_epoch=epoch, camera=cam,
            size=size, mtime_ns=mtime_ns, duration_s=0.0, frame_count=0,
            seq_start=-1, seq_end=-1, has_sei=False, status="encrypted_ttv",
        )
        return rec, {"relpath": rel, "code": "encrypted_ttv", "message": "Encrypted Tesla TTV clip — decrypt before upload"}, False

    cache_path = cache_dir / _cache_filename(rel)
    prev = prev_clips.get(rel)
    if prev is not None and prev.get("size") == size and prev.get("mtime_ns") == mtime_ns:
        prev_status = prev.get("status")
        if prev_status == "ok":
            prev_sync_only = bool(prev.get("sync_only", False))
            if not load_arrays and (prev_sync_only or cache_path.is_file()):
                rec = ClipRecord(
                    relpath=rel,
                    abs_path=p,
                    stamp=stamp_str,
                    stamp_epoch=epoch,
                    camera=cam,
                    size=size,
                    mtime_ns=mtime_ns,
                    duration_s=float(prev["duration_s"]),
                    frame_count=int(prev["frame_count"]),
                    seq_start=int(prev["seq_start"]),
                    seq_end=int(prev["seq_end"]),
                    has_sei=True,
                    status="ok",
                    cache_path=cache_path if cache_path.is_file() else None,
                    arrays=None,
                    sync_only=prev_sync_only,
                )
                return rec, None, True
            if cache_path.is_file():
                try:
                    with np.load(cache_path) as npz:
                        arrays = {k: npz[k] for k in npz.files}
                    rec = ClipRecord(
                        relpath=rel,
                        abs_path=p,
                        stamp=stamp_str,
                        stamp_epoch=epoch,
                        camera=cam,
                        size=size,
                        mtime_ns=mtime_ns,
                        duration_s=float(prev["duration_s"]),
                        frame_count=int(prev["frame_count"]),
                        seq_start=int(prev["seq_start"]),
                        seq_end=int(prev["seq_end"]),
                        has_sei=True,
                        status="ok",
                        cache_path=cache_path,
                        arrays=arrays,
                        sync_only=False,
                    )
                    return rec, None, True
                except Exception:
                    pass  # Fall through to fresh extraction
        elif prev_status == "no_sei":
            rec = ClipRecord(
                relpath=rel,
                abs_path=p,
                stamp=stamp_str,
                stamp_epoch=epoch,
                camera=cam,
                size=size,
                mtime_ns=mtime_ns,
                duration_s=float(prev.get("duration_s", 0.0)),
                frame_count=int(prev.get("frame_count", 0)),
                seq_start=-1,
                seq_end=-1,
                has_sei=False,
                status="no_sei",
            )
            return rec, {"relpath": rel, "code": "no_sei", "message": "Valid MP4 but no Tesla SEI metadata found"}, True

    try:
        if sync_target_t_s is not None:
            res = extract_mp4_sei_sync_window(p, target_t_s=sync_target_t_s)
        else:
            res = extract_mp4_sei(p)
    except EncryptedTTVError as exc:
        rec = ClipRecord(
            relpath=rel, abs_path=p, stamp=stamp_str, stamp_epoch=epoch, camera=cam,
            size=size, mtime_ns=mtime_ns, duration_s=0.0, frame_count=0,
            seq_start=-1, seq_end=-1, has_sei=False, status="encrypted_ttv",
        )
        return rec, {"relpath": rel, "code": "encrypted_ttv", "message": str(exc)}, False
    except (CorruptMp4Error, OSError, ValueError) as exc:
        rec = ClipRecord(
            relpath=rel, abs_path=p, stamp=stamp_str, stamp_epoch=epoch, camera=cam,
            size=size, mtime_ns=mtime_ns, duration_s=0.0, frame_count=0,
            seq_start=-1, seq_end=-1, has_sei=False, status="corrupt",
        )
        return rec, {"relpath": rel, "code": "corrupt", "message": str(exc)}, False

    if not res["has_sei"]:
        rec = ClipRecord(
            relpath=rel, abs_path=p, stamp=stamp_str, stamp_epoch=epoch, camera=cam,
            size=size, mtime_ns=mtime_ns, duration_s=float(res["duration_s"]),
            frame_count=int(res["packet_count"]), seq_start=-1, seq_end=-1,
            has_sei=False, status="no_sei",
        )
        return rec, {"relpath": rel, "code": "no_sei", "message": "Valid MP4 but no Tesla SEI metadata found"}, False

    arrays = res["arrays"]
    is_sync_only = bool(res.get("sync_only", False))
    saved_cache: Optional[Path] = None
    if not is_sync_only:
        cache_dir.mkdir(parents=True, exist_ok=True)
        # Write atomically using uncompressed .npz (~5x faster write than zlib deflate; ~75 KB/clip)
        tmp_npz = cache_path.with_name(cache_path.stem + ".tmp.npz")
        np.savez(tmp_npz, **arrays)
        tmp_npz.replace(cache_path)
        saved_cache = cache_path

    seq = arrays["seq"]
    rec = ClipRecord(
        relpath=rel,
        abs_path=p,
        stamp=stamp_str,
        stamp_epoch=epoch,
        camera=cam,
        size=size,
        mtime_ns=mtime_ns,
        duration_s=float(res["duration_s"]),
        frame_count=int(res["sei_packet_count"]),
        seq_start=int(seq[0]),
        seq_end=int(seq[-1]),
        has_sei=True,
        status="ok",
        cache_path=saved_cache,
        arrays=arrays,
        sync_only=is_sync_only,
    )
    return rec, None, False


def _estimate_pair_shift(a: Dict[str, np.ndarray], b: Dict[str, np.ndarray], max_shift: int = 30) -> Optional[Tuple[int, float, float]]:
    """Find integer seq_offset such that b[seq + seq_offset] matches a[seq].

    Returns (seq_offset, confidence, pts_offset_s) where
    pts_offset_s = median(b.t_s[seq + seq_offset] - a.t_s[seq]).
    """
    a_seq = a["seq"]
    b_seq = b["seq"]
    if len(a_seq) < 40 or len(b_seq) < 40:
        return None
    # Build fast lookup via sorted arrays / searchsorted
    b_order = np.argsort(b_seq)
    b_seq_s = b_seq[b_order]
    b_t_s = b["t_s"][b_order]
    b_sw_s = b["steer_deg"][b_order]
    b_v_s = b["speed_mps"][b_order]
    b_ax_s = b["ax"][b_order]

    # Restrict `a` to the dense seq range of `b` (handles both full clips and ~12s sync windows cleanly)
    if len(b_seq_s) > 10:
        b_lo = int(b_seq_s[2]) - max_shift
        b_hi = int(b_seq_s[-3]) + max_shift
    else:
        b_lo = int(b_seq_s[0]) - max_shift
        b_hi = int(b_seq_s[-1]) + max_shift
    ov_mask = (a_seq >= b_lo) & (a_seq <= b_hi)
    if int(ov_mask.sum()) >= 40:
        a_ov_seq = a_seq[ov_mask]
        a_ov_sw = a["steer_deg"][ov_mask]
        a_ov_v = a["speed_mps"][ov_mask]
        a_ov_ax = a["ax"][ov_mask]
        a_ov_t = a["t_s"][ov_mask]
    else:
        a_ov_seq = a_seq
        a_ov_sw = a["steer_deg"]
        a_ov_v = a["speed_mps"]
        a_ov_ax = a["ax"]
        a_ov_t = a["t_s"]

    # Require enough dynamic range inside the overlap window so shift is identifiable
    sw_std = float(np.std(a_ov_sw))
    v_std = float(np.std(a_ov_v))
    ax_std = float(np.std(a_ov_ax))
    if sw_std < 1.5 and v_std < 0.8 and ax_std < 0.5:
        return None

    # Subsample overlapping region for fast scoring (~300 frames)
    step = max(1, len(a_ov_seq) // 300)
    a_sub_seq = a_ov_seq[::step]
    a_sub_sw = a_ov_sw[::step]
    a_sub_v = a_ov_v[::step]
    a_sub_ax = a_ov_ax[::step]

    # Normalization scales for dimensionless combined residual
    s_sw = max(sw_std, 5.0)
    s_v = max(v_std, 1.5)
    s_ax = max(ax_std, 1.0)

    best_shift = 0
    best_err = float("inf")
    second_err = float("inf")

    for sh in range(-max_shift, max_shift + 1):
        target = a_sub_seq + sh
        idx = np.searchsorted(b_seq_s, target)
        valid = (idx < len(b_seq_s))
        idx_c = np.minimum(idx, len(b_seq_s) - 1)
        valid &= (b_seq_s[idx_c] == target)
        n_match = int(valid.sum())
        if n_match < 25:
            continue
        mi = idx_c[valid]
        err = (
            np.mean(np.abs(a_sub_sw[valid] - b_sw_s[mi])) / s_sw
            + np.mean(np.abs(a_sub_v[valid] - b_v_s[mi])) / s_v
            + np.mean(np.abs(a_sub_ax[valid] - b_ax_s[mi])) / s_ax
        ) / 3.0
        if err < best_err:
            second_err = best_err
            best_err = float(err)
            best_shift = sh
        elif err < second_err:
            second_err = float(err)

    if not math.isfinite(best_err):
        return None

    # Compute exact PTS offset across ALL matching frames at best_shift
    target = a_ov_seq + best_shift
    idx = np.searchsorted(b_seq_s, target)
    idx_c = np.minimum(idx, len(b_seq_s) - 1)
    valid = (idx < len(b_seq_s)) & (b_seq_s[idx_c] == target)
    if int(valid.sum()) < 20:
        return None
    dpts = float(np.median(b_t_s[idx_c[valid]] - a_ov_t[valid]))
    # Confidence: high when best_err is tiny and clearly separated from runner-up
    conf = float(np.clip(1.0 - best_err / max(second_err, 0.25), 0.0, 1.0)) * float(np.clip(1.0 - best_err, 0.0, 1.0))
    return best_shift, conf, dpts


def _pts_offset_for_shift(a: Dict[str, np.ndarray], b: Dict[str, np.ndarray], seq_offset: int) -> float:
    """Compute exact median(b.t_s[s + seq_offset] - a.t_s[s]) for a known seq_offset."""
    a_seq = a["seq"]
    b_seq = b["seq"]
    if len(a_seq) == 0 or len(b_seq) == 0:
        return 0.0
    b_order = np.argsort(b_seq)
    b_seq_s = b_seq[b_order]
    b_t_s = b["t_s"][b_order]
    target = a_seq + seq_offset
    idx = np.searchsorted(b_seq_s, target)
    idx_c = np.minimum(idx, len(b_seq_s) - 1)
    valid = (idx < len(b_seq_s)) & (b_seq_s[idx_c] == target)
    if int(valid.sum()) >= 5:
        return float(np.median(b_t_s[idx_c[valid]] - a["t_s"][valid]))
    # Fallback via start sequence difference and nominal 36 Hz cadence
    return float((int(a_seq[0]) + seq_offset - int(b_seq[0])) / 36.0)


def _pair_sig(ref: ClipRecord, other: ClipRecord) -> str:
    return f"{ref.relpath}|{ref.size}|{ref.mtime_ns}|{other.relpath}|{other.size}|{other.mtime_ns}"


def _compute_camera_sync_cached(
    clips: List[ClipRecord],
    prev_pair_cache: Optional[Dict[str, dict]] = None,
) -> Tuple[str, Dict[str, Dict[str, object]], Dict[str, Dict[str, float]], Dict[str, dict]]:
    """Discover primary camera, session-wide per-camera seq_offset, and exact per-stamp cam_offsets_s.

    Uses incremental per-pair sync cache so warm/Heat-2+ runs avoid reloading unchanged non-primary .npz files
    or recomputing unchanged cross-camera shift votes while remaining 100% bit-exact.
    """
    ok_clips = [c for c in clips if c.status == "ok"]
    if not ok_clips:
        return "front", {}, {}, {}

    prev_cache = prev_pair_cache or {}
    cam_counts = Counter(c.camera for c in ok_clips)
    # Prefer camera with most valid SEI clips, breaking ties by CAMERA_PREFERENCE
    primary_cam = max(cam_counts.keys(), key=lambda c: (cam_counts[c], -_camera_rank(c)[0]))

    by_stamp: Dict[str, Dict[str, ClipRecord]] = defaultdict(dict)
    for c in ok_clips:
        by_stamp[c.stamp][c.camera] = c

    # Gather shift votes per camera against primary_cam (and remember high-confidence per-stamp shifts
    # because Tesla's back camera seq_offset can shift by +-1 across sleep/reboot cycles, e.g. +16 AM -> +17 PM!)
    votes: Dict[str, List[Tuple[int, float, float]]] = defaultdict(list)
    per_stamp_shift: Dict[Tuple[str, str], int] = {}
    computed_est: Dict[str, Optional[List[float]]] = {}
    all_cams = sorted(cam_counts.keys(), key=_camera_rank)

    for stamp, views in sorted(by_stamp.items()):
        if primary_cam not in views:
            continue
        p_rec = views[primary_cam]
        p_arr: Optional[Dict[str, np.ndarray]] = None
        for cam, rec in views.items():
            if cam == primary_cam:
                continue
            pkey = f"{stamp}|{cam}"
            sig = _pair_sig(p_rec, rec)
            cached = prev_cache.get(pkey)
            if isinstance(cached, dict) and cached.get("sig") == sig and "est" in cached:
                est_raw = cached["est"]
                est = (int(est_raw[0]), float(est_raw[1]), float(est_raw[2])) if est_raw is not None else None
            else:
                if p_arr is None:
                    p_arr = _ensure_arrays(p_rec)
                c_arr = _ensure_arrays(rec)
                est = _estimate_pair_shift(p_arr, c_arr) if (p_arr is not None and c_arr is not None) else None
            computed_est[pkey] = [int(est[0]), round(float(est[1]), 6), round(float(est[2]), 6)] if est is not None else None
            if est is not None:
                votes[cam].append(est)
                if est[1] >= 0.70:
                    per_stamp_shift[(stamp, cam)] = int(est[0])

    camera_sync: Dict[str, Dict[str, object]] = {
        primary_cam: {"seq_offset": 0, "pts_offset_s": 0.0, "confidence": 1.0, "pairs": cam_counts[primary_cam]}
    }
    seq_offsets: Dict[str, int] = {primary_cam: 0}

    for cam in all_cams:
        if cam == primary_cam:
            continue
        vlist = votes.get(cam, [])
        if vlist:
            # Weighted mode of integer seq_offset as fallback for stationary clips
            w_by_sh: Dict[int, float] = defaultdict(float)
            for sh, conf, _ in vlist:
                w_by_sh[sh] += max(conf, 0.05)
            best_sh = max(w_by_sh.keys(), key=lambda k: w_by_sh[k])
            agree = [x for x in vlist if x[0] == best_sh]
            med_pts = float(np.median([x[2] for x in agree]))
            # Report true per-clip sync confidence (high-conf per-stamp shifts handle AM/PM reboot +16->+17 cleanly)
            high_conf = [x[1] for x in vlist if x[1] >= 0.70]
            if high_conf:
                mean_conf = float(np.mean(high_conf))
            else:
                mean_conf = float(np.mean([x[1] for x in agree])) * (len(agree) / len(vlist))
            seq_offsets[cam] = int(best_sh)
            camera_sync[cam] = {
                "seq_offset": int(best_sh),
                "pts_offset_s": round(med_pts, 6),
                "confidence": round(float(np.clip(mean_conf, 0.0, 1.0)), 4),
                "pairs": len(vlist),
            }
        else:
            seq_offsets[cam] = 0
            camera_sync[cam] = {
                "seq_offset": 0,
                "pts_offset_s": 0.0,
                "confidence": 0.0,
                "pairs": 0,
            }

    # Exact per-timestamp cam_offsets_s using high-confidence per-clip shift (fallback to session mode)
    per_stamp_offsets: Dict[str, Dict[str, float]] = {}
    new_pair_cache: Dict[str, dict] = {}
    for stamp, views in sorted(by_stamp.items()):
        ref_cam = primary_cam if primary_cam in views else min(views.keys(), key=_camera_rank)
        ref_rec = views[ref_cam]
        ref_arr: Optional[Dict[str, np.ndarray]] = None
        ref_sh = per_stamp_shift.get((stamp, ref_cam), seq_offsets.get(ref_cam, 0))
        offsets: Dict[str, float] = {}
        for cam, rec in views.items():
            if cam == ref_cam:
                offsets[cam] = 0.0
            else:
                cam_sh = per_stamp_shift.get((stamp, cam), seq_offsets.get(cam, 0))
                rel_sh = int(cam_sh - ref_sh)
                pkey = f"{stamp}|{cam}"
                sig = _pair_sig(ref_rec, rec)
                cached = prev_cache.get(pkey)
                if (
                    isinstance(cached, dict)
                    and cached.get("sig") == sig
                    and cached.get("used_sh") == rel_sh
                    and "pts_offset_s" in cached
                ):
                    pts_off = float(cached["pts_offset_s"])
                else:
                    if ref_arr is None:
                        ref_arr = _ensure_arrays(ref_rec)
                    c_arr = _ensure_arrays(rec)
                    if ref_arr is not None and c_arr is not None:
                        pts_off = round(_pts_offset_for_shift(ref_arr, c_arr, rel_sh), 6)
                    else:
                        pts_off = 0.0
                offsets[cam] = pts_off
                if ref_cam == primary_cam:
                    new_pair_cache[pkey] = {
                        "sig": sig,
                        "est": computed_est.get(pkey),
                        "used_sh": rel_sh,
                        "pts_offset_s": pts_off,
                    }
        per_stamp_offsets[stamp] = offsets

    return primary_cam, camera_sync, per_stamp_offsets, new_pair_cache


def compute_camera_sync(
    clips: List[ClipRecord],
) -> Tuple[str, Dict[str, Dict[str, object]], Dict[str, Dict[str, float]]]:
    """Discover primary camera, session-wide per-camera seq_offset, and exact per-stamp cam_offsets_s."""
    primary_cam, camera_sync, per_stamp_offsets, _ = _compute_camera_sync_cached(clips, prev_pair_cache=None)
    return primary_cam, camera_sync, per_stamp_offsets


def _valid_gps_mask(arr: Dict[str, np.ndarray]) -> np.ndarray:
    lat = arr["lat"]
    lon = arr["lon"]
    good = (
        np.isfinite(arr["t_s"])
        & np.isfinite(lat)
        & np.isfinite(lon)
        & np.isfinite(arr["heading_deg"])
        & np.isfinite(arr["speed_mps"])
        & np.isfinite(arr["ax"])
        & np.isfinite(arr["ay"])
        & np.isfinite(arr["steer_deg"])
        & (np.abs(lat) <= 90.0)
        & (np.abs(lon) <= 180.0)
        & ~((lat == 0.0) & (lon == 0.0))
    )
    return good


def _slice_dict(arr: Dict[str, np.ndarray], sl: slice) -> Dict[str, np.ndarray]:
    return {k: v[sl] for k, v in arr.items()}


def _filter_dict(arr: Dict[str, np.ndarray], mask: np.ndarray) -> Dict[str, np.ndarray]:
    return {k: v[mask] for k, v in arr.items()}


def _cadence_hz(data: Dict[str, np.ndarray]) -> Optional[float]:
    dt = float(data["t_s"][-1] - data["t_s"][0])
    dseq = int(data["seq"][-1] - data["seq"][0])
    if dt <= 0.1 or dseq <= 2:
        return None
    hz = dseq / dt
    return hz if 10.0 <= hz <= 120.0 else None


def _join_gap_s(a: StreamPiece, b: StreamPiece) -> Optional[Tuple[float, int]]:
    """Estimate physical time gap (s) and seq_delta between consecutive clips a -> b."""
    if a.clip.relpath == b.clip.relpath:
        return None
    seq_delta = int(b.data["seq"][0] - a.data["seq"][-1])
    if not (0 < seq_delta <= MAX_JOIN_SEQ):
        return None
    hz_a = _cadence_hz(a.data)
    hz_b = _cadence_hz(b.data)
    if hz_a is None and hz_b is None:
        return None
    if hz_a is not None and hz_b is not None:
        if max(hz_a, hz_b) / min(hz_a, hz_b) > 1.08:
            return None
        hz = 0.5 * (hz_a + hz_b)
    else:
        hz = hz_a if hz_a is not None else hz_b
    gap = seq_delta / hz
    if not (0.0 < gap <= MAX_JOIN_GAP_S):
        return None

    # Cross-check against filename wall clock (allows 1s filename rounding + small drift)
    fn_gap = (b.clip.stamp_epoch + float(b.data["t_s"][0])) - (a.clip.stamp_epoch + float(a.data["t_s"][-1]))
    if abs(fn_gap - gap) > 2.5:
        return None

    # Loose kinematic sanity check (wide enough to tolerate a 10m Tesla GPS jump at the boundary!)
    lat_a, lon_a = float(a.data["lat"][-1]), float(a.data["lon"][-1])
    lat_b, lon_b = float(b.data["lat"][0]), float(b.data["lon"][0])
    east = (lon_b - lon_a) * METRES_PER_DEGREE * math.cos(math.radians(lat_a))
    north = (lat_b - lat_a) * METRES_PER_DEGREE
    h_a, h_b = math.radians(float(a.data["heading_deg"][-1])), math.radians(float(b.data["heading_deg"][0]))
    v_a, v_b = float(a.data["speed_mps"][-1]), float(b.data["speed_mps"][0])
    pred_e = gap * 0.5 * (v_a * math.sin(h_a) + v_b * math.sin(h_b))
    pred_n = gap * 0.5 * (v_a * math.cos(h_a) + v_b * math.cos(h_b))
    if math.hypot(east - pred_e, north - pred_n) > 28.0:
        return None
    return float(gap), seq_delta


def build_streams(
    clips: List[ClipRecord],
    primary_cam: str,
    camera_sync: Dict[str, Dict[str, object]],
    per_stamp_offsets: Dict[str, Dict[str, float]],
) -> Tuple[List[ChainedStream], Tuple[float, float]]:
    """Build chronologically ordered, sequence-chained continuous telemetry streams."""
    by_stamp: Dict[str, Dict[str, ClipRecord]] = defaultdict(dict)
    for c in clips:
        if c.status == "ok":
            by_stamp[c.stamp][c.camera] = c

    pieces: List[StreamPiece] = []
    for stamp in sorted(by_stamp.keys()):
        views = by_stamp[stamp]
        ref_cam = primary_cam if primary_cam in views else min(views.keys(), key=_camera_rank)
        rec = views[ref_cam]
        arr = _ensure_arrays(rec, full_required=True)
        if arr is None:
            continue
        good = _valid_gps_mask(arr)
        if int(good.sum()) < 2:
            continue
        clean = _filter_dict(arr, good)
        # Normalize seq to primary camera domain if fallback camera was used
        cam_sh = int(camera_sync.get(ref_cam, {}).get("seq_offset", 0))
        if cam_sh != 0:
            clean = dict(clean)
            clean["seq"] = clean["seq"] - cam_sh

        # Split only on severe internal breaks (non-increasing time/seq or > 2s gap)
        dt = np.diff(clean["t_s"])
        dseq = np.diff(clean["seq"])
        cuts = np.flatnonzero((dt <= 0.0) | (dt > INTERNAL_SPLIT_GAP_S) | (dseq <= 0)) + 1
        files_map = {cam: r.relpath for cam, r in sorted(views.items(), key=lambda kv: _camera_rank(kv[0]))}
        offsets_map = dict(per_stamp_offsets.get(stamp, {ref_cam: 0.0}))

        starts = [0] + cuts.tolist()
        ends = cuts.tolist() + [len(clean["t_s"])]
        for s_i, e_i in zip(starts, ends):
            if e_i - s_i >= 2:
                pieces.append(StreamPiece(clip=rec, files_by_cam=files_map, cam_offsets_s=offsets_map, data=_slice_dict(clean, slice(s_i, e_i))))

    if not pieces:
        return [], (0.0, 0.0)

    # Event origin: first valid coordinate of earliest piece
    origin_lat = float(pieces[0].data["lat"][0])
    origin_lon = float(pieces[0].data["lon"][0])
    kx = METRES_PER_DEGREE * math.cos(math.radians(origin_lat))
    ky = METRES_PER_DEGREE

    # Chain consecutive pieces
    chains: List[Tuple[List[StreamPiece], List[Dict[str, float]]]] = []
    for p in pieces:
        joined = _join_gap_s(chains[-1][0][-1], p) if chains else None
        if joined is None:
            p.time_offset_s = -float(p.data["t_s"][0])
            chains.append(([p], []))
        else:
            gap_s, seq_delta = joined
            prev = chains[-1][0][-1]
            prev_end_t = prev.time_offset_s + float(prev.data["t_s"][-1])
            p.time_offset_s = prev_end_t + gap_s - float(p.data["t_s"][0])
            chains[-1][0].append(p)
            chains[-1][1].append({"stream_t": prev_end_t + 0.5 * gap_s, "gap_s": round(gap_s, 6), "seq_delta": int(seq_delta)})

    streams: List[ChainedStream] = []
    for sid, (chain, jgaps) in enumerate(chains):
        t_s = np.concatenate([p.time_offset_s + p.data["t_s"] for p in chain])
        seq = np.concatenate([p.data["seq"] for p in chain]).astype(np.int64)
        clip_idx = np.repeat(np.arange(len(chain), dtype=np.int32), [len(p.data["t_s"]) for p in chain])
        clip_pts_s = np.concatenate([p.data["t_s"] for p in chain])
        lat = np.concatenate([p.data["lat"] for p in chain])
        lon = np.concatenate([p.data["lon"] for p in chain])
        raw_east = (lon - origin_lon) * kx
        raw_north = (lat - origin_lat) * ky
        heading_deg = np.concatenate([p.data["heading_deg"] for p in chain])
        speed_mps = np.concatenate([p.data["speed_mps"] for p in chain])
        pedal_pct = np.concatenate([p.data["pedal_pct"] for p in chain])
        brake_flag = np.concatenate([p.data["brake_flag"] for p in chain]).astype(np.uint8)
        steer_deg = np.concatenate([p.data["steer_deg"] for p in chain])
        ax = np.concatenate([p.data["ax"] for p in chain])
        ay = np.concatenate([p.data["ay"] for p in chain])
        az = np.concatenate([p.data["az"] for p in chain])

        dt = np.diff(t_s)
        dseq = np.diff(seq)
        gap_after = np.zeros(len(t_s), dtype=np.uint8)
        gap_after[:-1] = ((dt >= 0.12) | (dseq != 1) | (clip_idx[1:] != clip_idx[:-1])).astype(np.uint8)

        streams.append(
            ChainedStream(
                stream_id=sid,
                pieces=chain,
                origin_lat=origin_lat,
                origin_lon=origin_lon,
                t_s=t_s,
                seq=seq,
                clip_idx=clip_idx,
                clip_pts_s=clip_pts_s,
                raw_east_m=raw_east,
                raw_north_m=raw_north,
                lat=lat,
                lon=lon,
                heading_deg=heading_deg,
                speed_mps=speed_mps,
                pedal_pct=pedal_pct,
                brake_flag=brake_flag,
                steer_deg=steer_deg,
                ax=ax,
                ay=ay,
                az=az,
                is_gap_after=gap_after,
                join_gaps=jgaps,
            )
        )

    return streams, (origin_lat, origin_lon)


def ingest_event(
    event_dir: Path,
    progress_cb: Optional[Callable[[str, float, str], None]] = None,
) -> Tuple[dict, List[ChainedStream]]:
    """Two-Pass Primary-First Fast Ingest: discover, cache SEI, sync cameras, chain streams."""
    event_dir = Path(event_dir).resolve()
    out_dir = event_dir / "processed" / "raceapp"
    cache_dir = out_dir / "cache"
    index_path = out_dir / "telemetry_index.json"

    prev_clips: Dict[str, dict] = {}
    prev_pair_cache: Dict[str, dict] = {}
    if index_path.is_file():
        try:
            prev_idx = json.loads(index_path.read_text(encoding="utf-8"))
            prev_clips = {c["relpath"]: c for c in prev_idx.get("clips", []) if "relpath" in c}
            raw_pc = prev_idx.get("pair_sync_cache")
            if isinstance(raw_pc, dict):
                prev_pair_cache = raw_pc
        except Exception:
            prev_clips = {}
            prev_pair_cache = {}

    if progress_cb:
        progress_cb("telemetry", 0.05, "Scanning raw dashcam clips & ZIP archives")

    issues: List[Dict[str, str]] = []
    discovered = _discover_mp4s(event_dir, issues)
    if not discovered:
        index_obj = {
            "event_name": event_dir.name,
            "event_dir": str(event_dir),
            "origin": {"lat": 0.0, "lon": 0.0},
            "primary_camera": "front",
            "camera_sync": {},
            "clips": [],
            "issues": issues + [{"relpath": "raw/", "code": "no_clips", "message": "No TeslaCam MP4 clips found in raw/"}],
        }
        atomic_write_json(index_path, index_obj)
        return index_obj, []

    # Group clips chronologically by timestamp to run Two-Pass Primary-First Smart Ingest
    by_stamp_items: Dict[str, List[Tuple[Path, str, str, float, str, int, int, bool]]] = defaultdict(list)
    non_ttv_cam_counts: Counter = Counter()
    for item in discovered:
        by_stamp_items[item[2]].append(item)
        if not item[7]:
            non_ttv_cam_counts[item[4]] += 1

    stamps_sorted = sorted(by_stamp_items.keys(), key=lambda st: (by_stamp_items[st][0][3], st))
    stamp_epochs = [by_stamp_items[st][0][3] for st in stamps_sorted]

    if non_ttv_cam_counts:
        provisional_primary = max(non_ttv_cam_counts.keys(), key=lambda c: (non_ttv_cam_counts[c], -_camera_rank(c)[0]))
    else:
        provisional_primary = "front"

    pass1_items: List[Tuple[Path, str, str, float, str, int, int, bool]] = []
    pass2_candidates_by_stamp: Dict[str, List[Tuple[Path, str, str, float, str, int, int, bool]]] = {}
    for st in stamps_sorted:
        st_items = by_stamp_items[st]
        p1_item = next((it for it in st_items if it[4] == provisional_primary), None)
        if p1_item is None:
            p1_item = min(st_items, key=lambda it: _camera_rank(it[4]))
        pass1_items.append(p1_item)
        pass2_candidates_by_stamp[st] = [it for it in st_items if it is not p1_item]

    if progress_cb:
        progress_cb("telemetry", 0.12, f"Pass 1: extracting {provisional_primary} SEI ({len(pass1_items)} timestamps)")

    max_workers = min(12, max(4, (os.cpu_count() or 8) // 2))
    records: List[ClipRecord] = []
    pass1_by_stamp: Dict[str, ClipRecord] = {}
    cache_hits = 0
    pass2_extracted = 0
    parked_skipped = 0

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futs1 = [pool.submit(_load_or_extract_clip, it, prev_clips, cache_dir, True, None) for it in pass1_items]
        for idx_i, fut in enumerate(futs1, 1):
            rec, iss, was_hit = fut.result()
            records.append(rec)
            pass1_by_stamp[rec.stamp] = rec
            if was_hit:
                cache_hits += 1
            if iss is not None:
                issues.append(iss)
            if progress_cb and (idx_i % 12 == 0 or idx_i == len(futs1)):
                progress_cb("telemetry", 0.12 + 0.18 * (idx_i / len(futs1)), f"Pass 1: {idx_i}/{len(futs1)} primary clips")

        # Identify active timestamps: max speed >= 3.0 m/s, contiguous +-1 neighbor clips (<=95s),
        # plus up to 6 best moving/dynamic clips for camera_sync, plus fallback when primary failed.
        moving_stamps: set = set()
        fallback_stamps: set = set()
        dyn_scores: List[Tuple[float, str]] = []
        sync_center_by_stamp: Dict[str, float] = {}
        for st in stamps_sorted:
            rec = pass1_by_stamp[st]
            if rec.status == "ok" and rec.arrays is not None:
                spd = rec.arrays["speed_mps"]
                max_v = float(np.max(spd)) if len(spd) else 0.0
                if max_v >= 3.0:
                    moving_stamps.add(st)
                sw_std = float(np.std(rec.arrays["steer_deg"])) if len(spd) else 0.0
                dyn_scores.append((max_v + 0.05 * sw_std, st))
                sync_center_by_stamp[st] = _best_sync_window_center_t(rec.arrays)
            elif rec.status in ("corrupt", "encrypted_ttv"):
                fallback_stamps.add(st)

        active_stamps: set = set(moving_stamps)
        for i, st in enumerate(stamps_sorted):
            if st in moving_stamps:
                if i > 0 and abs(stamp_epochs[i] - stamp_epochs[i - 1]) <= 95.0:
                    if pass1_by_stamp[stamps_sorted[i - 1]].status == "ok":
                        active_stamps.add(stamps_sorted[i - 1])
                if i + 1 < len(stamps_sorted) and abs(stamp_epochs[i + 1] - stamp_epochs[i]) <= 95.0:
                    if pass1_by_stamp[stamps_sorted[i + 1]].status == "ok":
                        active_stamps.add(stamps_sorted[i + 1])

        # Ensure camera_sync always has up to 6 moving/dynamic stamps even on sparse/slow events
        if len(active_stamps) < 6 and dyn_scores:
            for _, st in sorted(dyn_scores, reverse=True):
                active_stamps.add(st)
                if len(active_stamps) >= 6:
                    break

        # Pass 2: extract non-primary cameras ONLY on active/fallback timestamps; skip parked non-primary cleanly.
        # When primary succeeded on a timestamp, use fast ~12s peak-activity sync-window extraction (~6x faster!).
        pass2_tasks: List[Tuple[Tuple[Path, str, str, float, str, int, int, bool], bool, Optional[float]]] = []
        for st in stamps_sorted:
            p1_rec = pass1_by_stamp[st]
            is_active = (st in active_stamps) or (st in fallback_stamps)
            for it in pass2_candidates_by_stamp[st]:
                p, rel, stamp_str, epoch, cam, size, mtime_ns, is_ttv = it
                if is_ttv:
                    records.append(
                        ClipRecord(
                            relpath=rel, abs_path=p, stamp=stamp_str, stamp_epoch=epoch, camera=cam,
                            size=max(0, size), mtime_ns=mtime_ns, duration_s=0.0, frame_count=0,
                            seq_start=-1, seq_end=-1, has_sei=False, status="encrypted_ttv",
                        )
                    )
                    issues.append({"relpath": rel, "code": "encrypted_ttv", "message": "Encrypted Tesla TTV clip — decrypt before upload"})
                    continue
                if not is_active:
                    parked_skipped += 1
                    records.append(
                        ClipRecord(
                            relpath=rel, abs_path=p, stamp=stamp_str, stamp_epoch=epoch, camera=cam,
                            size=max(0, size), mtime_ns=mtime_ns, duration_s=0.0, frame_count=0,
                            seq_start=-1, seq_end=-1, has_sei=False, status="parked_skipped",
                        )
                    )
                    continue

                # Warm fast path: if pair sync is already cached with matching file sig, skip loading/scanning!
                can_lazy = False
                sync_t: Optional[float] = None
                if st not in fallback_stamps and p1_rec.status == "ok":
                    sync_t = sync_center_by_stamp.get(st)
                    if p1_rec.camera == provisional_primary:
                        pkey = f"{st}|{cam}"
                        cached_p = prev_pair_cache.get(pkey)
                        expected_sig = f"{p1_rec.relpath}|{p1_rec.size}|{p1_rec.mtime_ns}|{rel}|{size}|{mtime_ns}"
                        if isinstance(cached_p, dict) and cached_p.get("sig") == expected_sig and "est" in cached_p:
                            can_lazy = True
                pass2_tasks.append((it, not can_lazy, sync_t))

        if progress_cb:
            progress_cb(
                "telemetry",
                0.30,
                f"Pass 2: syncing {len(pass2_tasks)} active clips ({parked_skipped} parked skipped)",
            )

        if pass2_tasks:
            futs2 = [
                pool.submit(_load_or_extract_clip, it, prev_clips, cache_dir, load_arr, sync_t)
                for it, load_arr, sync_t in pass2_tasks
            ]
            for idx_j, fut in enumerate(futs2, 1):
                rec, iss, was_hit = fut.result()
                records.append(rec)
                if was_hit:
                    cache_hits += 1
                else:
                    pass2_extracted += 1
                if iss is not None:
                    issues.append(iss)
                if progress_cb and (idx_j % 16 == 0 or idx_j == len(futs2)):
                    progress_cb("telemetry", 0.30 + 0.18 * (idx_j / len(futs2)), f"Pass 2: {idx_j}/{len(futs2)} active clips")

    # Restore deterministic canonical order matching _discover_mp4s
    records.sort(key=lambda r: (r.stamp, _camera_rank(r.camera), r.relpath))

    if progress_cb:
        progress_cb("telemetry", 0.50, "Computing cross-camera sequence & PTS sync")

    primary_cam, camera_sync, per_stamp_offsets, new_pair_cache = _compute_camera_sync_cached(records, prev_pair_cache)
    streams, (origin_lat, origin_lon) = build_streams(records, primary_cam, camera_sync, per_stamp_offsets)

    index_obj = {
        "event_name": event_dir.name,
        "event_dir": str(event_dir),
        "origin": {"lat": origin_lat, "lon": origin_lon},
        "primary_camera": primary_cam,
        "camera_sync": camera_sync,
        "pair_sync_cache": new_pair_cache,
        "ingest_stats": {
            "total_clips": len(records),
            "pass1_clips": len(pass1_items),
            "pass2_active_clips": len(pass2_tasks),
            "pass2_extracted": pass2_extracted,
            "parked_skipped": parked_skipped,
            "cache_hits": cache_hits,
        },
        "clips": [
            {
                "relpath": r.relpath,
                "stamp": r.stamp,
                "camera": r.camera,
                "size": r.size,
                "mtime_ns": r.mtime_ns,
                "duration_s": round(r.duration_s, 6),
                "frame_count": r.frame_count,
                "seq_start": r.seq_start,
                "seq_end": r.seq_end,
                "has_sei": r.has_sei,
                "status": r.status,
                **({"sync_only": True} if r.sync_only else {}),
            }
            for r in records
        ],
        "issues": issues,
    }
    atomic_write_json(index_path, index_obj)
    return index_obj, streams
