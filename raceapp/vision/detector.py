"""Fast CPU FFmpeg decoding, Tesla HW4 Lab+HSV cone detection, and on-demand thumbnail extraction."""
from __future__ import annotations

import gzip
import hashlib
import json
import math
import re
import shutil
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from .calibration import is_car_body_pixel


DETECTOR_VERSION = "v2.3"
FRONT_WORK_SIZE = (768, 498)
SIDE_WORK_SIZE = (576, 374)

_PTS_RE = re.compile(r"pts_time:([-\d\.]+)")


@lru_cache(maxsize=1)
def get_ffmpeg_exe() -> str:
    try:
        import imageio_ffmpeg

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and Path(exe).is_file():
            return exe
    except Exception:
        pass
    found = shutil.which("ffmpeg")
    if found:
        return found
    raise RuntimeError("FFmpeg executable not found (checked imageio_ffmpeg and PATH)")


@lru_cache(maxsize=16)
def _body_roi_mask(camera: str, w: int, h: int) -> np.ndarray:
    """Boolean mask (H, W) where True = valid road/horizon region (not Tesla body/sky/hood)."""
    yy, xx = np.indices((h, w), dtype=np.float32)
    un = (xx + 0.5) / float(w)
    vn = (yy + 0.5) / float(h)
    valid = np.ones((h, w), dtype=bool)
    if camera == "front":
        valid &= (vn >= 0.30) & (vn <= 0.875)
    elif camera == "left_repeater":
        body_u = 0.08 + np.maximum(0.0, vn - 0.35) * 0.36
        valid &= (un >= body_u) & (vn >= 0.36) & (vn <= 0.96)
    elif camera == "right_repeater":
        body_u = 0.92 - np.maximum(0.0, vn - 0.35) * 0.36
        valid &= (un <= body_u) & (vn >= 0.36) & (vn <= 0.96)
    elif camera == "left_pillar":
        corner = (vn > 0.78) & (un > 0.72 + (1.0 - vn) * 0.65)
        valid &= (~corner) & (vn >= 0.36) & (vn <= 0.985)
    elif camera == "right_pillar":
        corner = (vn > 0.78) & (un < 0.28 - (1.0 - vn) * 0.65)
        valid &= (~corner) & (vn >= 0.36) & (vn <= 0.985)
    elif camera == "back":
        valid &= (vn >= 0.22) & (vn <= 0.82)
    return valid


@lru_cache(maxsize=16)
def _body_roi_u8(camera: str, w: int, h: int) -> tuple[int, int, np.ndarray]:
    """Return (y_off, y_end, roi_u8) vertically cropped to active road rows for GIL-free OpenCV SIMD."""
    roi_full = _body_roi_mask(camera, w, h)
    row_any = np.flatnonzero(roi_full.any(axis=1))
    if len(row_any) == 0:
        return 0, 0, np.zeros((0, w), dtype=np.uint8)
    y_off = int(row_any[0])
    y_end = int(row_any[-1]) + 1
    roi_u8 = np.ascontiguousarray(roi_full[y_off:y_end, :], dtype=np.uint8) * np.uint8(255)
    return y_off, y_end, roi_u8


def _read_exact(stream: Any, n: int) -> bytes:
    """Read exactly n bytes from a binary pipe (handling partial reads cleanly across OSes)."""
    buf = stream.read(n)
    if not buf or len(buf) == n:
        return buf
    chunks = [buf]
    got = len(buf)
    while got < n:
        more = stream.read(n - got)
        if not more:
            break
        chunks.append(more)
        got += len(more)
    return b"".join(chunks)


def decode_video_slice(
    video_path: Path,
    t_start: float,
    t_end: float,
    width: int,
    height: int,
    stride: int = 4,
    threads: int = 2,
) -> list[tuple[float, np.ndarray]]:
    """Decode [t_start, t_end] from an MP4 via CPU FFmpeg pipe with exact native PTS timestamps.

    Drains stderr on a background thread so Windows pipes never deadlock.
    """
    if not video_path.is_file() or t_end <= t_start + 0.02:
        return []
    ff = get_ffmpeg_exe()
    seek = max(0.0, float(t_start) - 1.5)
    stop_ts = float(t_end) + 0.35
    vf = (
        f"select='gte(t,{t_start:.4f})*lte(t,{t_end:.4f})*not(mod(n,{max(1, int(stride))}))',"
        f"scale={width}:{height}:flags=fast_bilinear,showinfo"
    )
    cmd = [
        ff,
        "-hide_banner",
        "-loglevel",
        "info",
        "-threads",
        str(max(1, int(threads))),
        "-ss",
        f"{seek:.4f}",
        "-copyts",
        "-i",
        str(video_path),
        "-an",
        "-sn",
        "-to",
        f"{stop_ts:.4f}",
        "-vf",
        vf,
        "-fps_mode",
        "passthrough",
        "-pix_fmt",
        "bgr24",
        "-f",
        "rawvideo",
        "-",
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    err_chunks: list[bytes] = []

    def _drain_err() -> None:
        assert proc.stderr is not None
        err_chunks.append(proc.stderr.read())

    th = threading.Thread(target=_drain_err, daemon=True)
    th.start()

    frame_bytes = width * height * 3
    frames: list[np.ndarray] = []
    assert proc.stdout is not None
    try:
        while True:
            buf = _read_exact(proc.stdout, frame_bytes)
            if len(buf) < frame_bytes:
                break
            frames.append(np.frombuffer(buf, np.uint8).reshape(height, width, 3).copy())
    finally:
        proc.stdout.close()
        th.join(timeout=15.0)
        proc.wait(timeout=15.0)

    err_txt = b"".join(err_chunks).decode(errors="replace")
    pts_list = [float(m) for m in _PTS_RE.findall(err_txt)]
    n = min(len(frames), len(pts_list))
    return [(pts_list[i], frames[i]) for i in range(n)]


def _stream_scan_video_slice(
    video_path: Path,
    camera: str,
    t_start: float,
    t_end: float,
    width: int,
    height: int,
    stride: int = 4,
    threads: int = 2,
) -> list[dict[str, Any]]:
    """Stream-decode [t_start, t_end] via CPU FFmpeg and detect cones per frame as bytes arrive.

    Overlaps Python/OpenCV detection with FFmpeg H.264 decoding and keeps only 1 frame in RAM per worker.
    """
    if not video_path.is_file() or t_end <= t_start + 0.02:
        return []
    ff = get_ffmpeg_exe()
    seek = max(0.0, float(t_start) - 1.5)
    stop_ts = float(t_end) + 0.35
    vf = (
        f"select='gte(t,{t_start:.4f})*lte(t,{t_end:.4f})*not(mod(n,{max(1, int(stride))}))',"
        f"scale={width}:{height}:flags=fast_bilinear,showinfo"
    )
    cmd = [
        ff,
        "-hide_banner",
        "-loglevel",
        "info",
        "-threads",
        str(max(1, int(threads))),
        "-ss",
        f"{seek:.4f}",
        "-copyts",
        "-i",
        str(video_path),
        "-an",
        "-sn",
        "-to",
        f"{stop_ts:.4f}",
        "-vf",
        vf,
        "-fps_mode",
        "passthrough",
        "-pix_fmt",
        "bgr24",
        "-f",
        "rawvideo",
        "-",
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    err_chunks: list[bytes] = []

    def _drain_err() -> None:
        assert proc.stderr is not None
        err_chunks.append(proc.stderr.read())

    th = threading.Thread(target=_drain_err, daemon=True)
    th.start()

    frame_bytes = width * height * 3
    frame_boxes: list[list[dict[str, Any]]] = []
    assert proc.stdout is not None
    try:
        while True:
            buf = _read_exact(proc.stdout, frame_bytes)
            if len(buf) < frame_bytes:
                break
            bgr = np.frombuffer(buf, np.uint8).reshape(height, width, 3)
            frame_boxes.append(detect_cones_in_frame(bgr, camera=camera))
    finally:
        proc.stdout.close()
        th.join(timeout=15.0)
        proc.wait(timeout=15.0)

    err_txt = b"".join(err_chunks).decode(errors="replace")
    pts_list = [float(m) for m in _PTS_RE.findall(err_txt)]
    n = min(len(frame_boxes), len(pts_list))
    return [{"pts_s": round(float(pts_list[i]), 5), "boxes": frame_boxes[i]} for i in range(n)]


def extract_foe_pairs(
    video_path: Path,
    timestamps_s: list[float],
    width: int = 640,
    height: int = 415,
    max_pairs: int = 10,
) -> list[tuple[np.ndarray, np.ndarray]]:
    """Decode short 2-frame pairs (step=2 native frames, ~55 ms) at straight-driving timestamps in parallel."""
    if not video_path.is_file() or not timestamps_s:
        return []
    ff = get_ffmpeg_exe()
    # Pick well-spaced timestamps
    chosen = list(timestamps_s)
    if len(chosen) > max_pairs:
        idx = np.linspace(0, len(chosen) - 1, max_pairs).round().astype(int)
        chosen = [chosen[i] for i in idx]

    frame_bytes = width * height

    def _decode_one(ts: float) -> tuple[np.ndarray, np.ndarray] | None:
        seek = max(0.0, float(ts) - 0.8)
        vf = f"select='gte(t,{ts:.4f})',scale={width}:{height}:flags=fast_bilinear"
        cmd = [
            ff,
            "-hide_banner",
            "-loglevel",
            "error",
            "-threads",
            "1",
            "-ss",
            f"{seek:.4f}",
            "-copyts",
            "-i",
            str(video_path),
            "-an",
            "-sn",
            "-vf",
            vf,
            "-frames:v",
            "2",
            "-fps_mode",
            "passthrough",
            "-pix_fmt",
            "gray",
            "-f",
            "rawvideo",
            "-",
        ]
        try:
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=8)
            raw = res.stdout
            if len(raw) >= 2 * frame_bytes:
                g0 = np.frombuffer(raw[:frame_bytes], np.uint8).reshape(height, width).copy()
                g1 = np.frombuffer(raw[frame_bytes : 2 * frame_bytes], np.uint8).reshape(height, width).copy()
                return (g0, g1)
        except Exception:
            return None
        return None

    workers = min(6, max(1, len(chosen)))
    if workers <= 1:
        res_list = [_decode_one(ts) for ts in chosen]
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            res_list = list(pool.map(_decode_one, chosen))
    return [p for p in res_list if p is not None]


def _split_touching_double(sub_mask: np.ndarray, x0: int, y0: int, bw: int, bh: int) -> list[tuple[int, int, int, int]] | None:
    """Split two horizontally touching upright cones (SCCA gate pair) using upper-body valley."""
    if bh < 12 or not (0.85 <= bw / float(bh) <= 2.4):
        return None
    top_h = max(4, int(round(0.65 * bh)))
    col_sum = sub_mask[:top_h, :].sum(axis=0).astype(float)
    if len(col_sum) < 8:
        return None
    # Smooth slightly with 3-tap box
    if len(col_sum) >= 5:
        col_s = np.convolve(col_sum, np.array([0.25, 0.5, 0.25]), mode="same")
    else:
        col_s = col_sum
    mid_lo = max(2, int(0.25 * bw))
    mid_hi = min(bw - 2, int(0.75 * bw))
    if mid_hi <= mid_lo:
        return None
    valley_idx = mid_lo + int(np.argmin(col_s[mid_lo:mid_hi]))
    left_peak = float(np.max(col_s[:valley_idx]))
    right_peak = float(np.max(col_s[valley_idx + 1 :]))
    min_peak = min(left_peak, right_peak)
    if min_peak >= 4.0 and col_s[valley_idx] <= 0.25 * min_peak:
        # Compute exact sub-bboxes on left and right of valley
        out = []
        for s_lo, s_hi in ((0, valley_idx), (valley_idx + 1, bw)):
            part = sub_mask[:, s_lo:s_hi]
            ys, xs = np.nonzero(part)
            if len(ys) < 6:
                return None
            px0 = x0 + s_lo + int(xs.min())
            px1 = x0 + s_lo + int(xs.max()) + 1
            py0 = y0 + int(ys.min())
            py1 = y0 + int(ys.max()) + 1
            out.append((px0, py0, px1 - px0, py1 - py0))
        return out
    return None


def detect_cones_in_frame(bgr: np.ndarray, camera: str = "front") -> list[dict[str, Any]]:
    """Detect orange autocross cones in a Tesla HW4 BGR frame using Lab+HSV hysteresis + dark-base refinement."""
    h, w = bgr.shape[:2]
    y_off, y_end, roi_u8 = _body_roi_u8(camera, w, h)
    if y_end <= y_off:
        return []
    sub_bgr = bgr[y_off:y_end, :]

    # GIL-free SIMD Lab pre-filter: single pass finds the tiny ~0.2% warm-orange candidate pixels
    lab = cv2.cvtColor(sub_bgr, cv2.COLOR_BGR2Lab)
    soft_u8 = cv2.inRange(lab, (0, 137, 131), (255, 255, 255))
    cv2.bitwise_and(soft_u8, roi_u8, dst=soft_u8)

    ys_s, xs_s = np.nonzero(soft_u8)
    if len(ys_s) == 0:
        return []

    L_sub = lab[:, :, 0]
    A = lab[:, :, 1]
    B = lab[:, :, 2]

    # Exact bit-identical warm opponent score + HSV conversion ONLY on the ~0.2% surviving candidate pixels!
    a_c = A[ys_s, xs_s].astype(np.int16)
    b_c = B[ys_s, xs_s].astype(np.int16)
    warm_c = (a_c - 128) + ((b_c - 128) * 6 // 10)

    # Fast Lab-only core existence check before even converting candidate pixels to HSV
    if not np.any((a_c >= 146) & (b_c >= 134) & (warm_c >= 22)):
        return []

    cand_hsv = cv2.cvtColor(sub_bgr[ys_s, xs_s].reshape(1, -1, 3), cv2.COLOR_BGR2HSV)[0]
    h_c = cand_hsv[:, 0]
    s_c = cand_hsv[:, 1]
    v_c = cand_hsv[:, 2]
    hue_ok = (h_c <= 22) | (h_c >= 170)

    keep_soft = (warm_c >= 13) & hue_ok & (s_c >= 46) & (v_c >= 28)
    if not np.any(keep_soft):
        return []
    if not np.all(keep_soft):
        drop = ~keep_soft
        soft_u8[ys_s[drop], xs_s[drop]] = 0
        ys_s = ys_s[keep_soft]
        xs_s = xs_s[keep_soft]
        a_c = a_c[keep_soft]
        b_c = b_c[keep_soft]
        warm_c = warm_c[keep_soft]
        s_c = s_c[keep_soft]
        v_c = v_c[keep_soft]

    is_core = (a_c >= 146) & (b_c >= 134) & (warm_c >= 22) & (s_c >= 72) & (v_c >= 42)
    if not np.any(is_core):
        return []

    num, labels, stats, _ = cv2.connectedComponentsWithStats(soft_u8, connectivity=8)
    if num <= 1:
        return []

    keep_ids = set(np.unique(labels[ys_s[is_core], xs_s[is_core]]))
    keep_ids.discard(0)
    if not keep_ids:
        return []

    raw_blobs: list[dict[str, Any]] = []
    min_h = 4 if camera == "front" else 5
    max_h = int(0.32 * h) if camera == "front" else int(0.55 * h)
    max_w = int(0.20 * w) if camera == "front" else int(0.45 * w)

    for cid in keep_ids:
        x, y, bw, bh, area = [int(v) for v in stats[cid]]
        if not (min_h <= bh <= max_h and 2 <= bw <= max_w and area >= 7):
            continue
        fill = area / float(bw * bh)
        if fill < 0.13:
            continue

        sub_mask = labels[y : y + bh, x : x + bw] == cid
        # Check if this is a touching double-cone gate pair
        split = _split_touching_double(sub_mask, x, y, bw, bh)
        if split is not None:
            parts = [(px, py, pw, ph, True) for (px, py, pw, ph) in split]
        else:
            parts = [(x, y, bw, bh, False)]

        for px, py, pw, ph, was_split in parts:
            part_mask = labels[py : py + ph, px : px + pw] == cid
            p_area = int(part_mask.sum())
            if p_area < 6 or ph < min_h:
                continue

            # Check L-shape upright cone + touching pointer cone
            cx = px + pw * 0.5
            eff_w = float(pw)
            has_pointer = False
            pointer_img_dir = 0
            is_pointer = (pw / float(ph) >= 1.32) and (ph <= 0.085 * h)

            if not is_pointer and ph >= 10 and (pw / float(ph) >= 0.72) and not was_split:
                top_cut = max(3, int(round(0.50 * ph)))
                bot_cut = max(top_cut, int(round(0.55 * ph)))
                _, top_xs = np.nonzero(part_mask[:top_cut, :])
                _, bot_xs = np.nonzero(part_mask[bot_cut:, :])
                if len(top_xs) >= 4 and len(bot_xs) >= 4:
                    top_span = float(top_xs.max() - top_xs.min() + 1)
                    top_med = float(np.median(top_xs))
                    bot_med = float(np.median(bot_xs))
                    if top_span < 0.62 * pw and abs(bot_med - top_med) > 0.20 * pw:
                        cx = px + top_med
                        eff_w = max(top_span * 1.35, 3.0)
                        has_pointer = True
                        pointer_img_dir = 1 if bot_med > top_med else -1

            if not is_pointer and ph >= 14:
                q1 = max(2, int(0.30 * ph))
                q3 = max(q1 + 1, int(0.70 * ph))
                _, t_xs = np.nonzero(part_mask[:q1, :])
                _, b_xs = np.nonzero(part_mask[q3:, :])
                if len(t_xs) >= 2 and len(b_xs) >= 2:
                    tw = float(t_xs.max() - t_xs.min() + 1)
                    bw_bot = float(b_xs.max() - b_xs.min() + 1)
                    if pw > 1.75 * ph and tw > 0.85 * bw_bot and ph > 0.06 * h:
                        continue

            a_mean = float(A[py : py + ph, px : px + pw][part_mask].mean())
            orange_score = float(np.clip((a_mean - 135.0) / 45.0, 0.1, 1.0))

            raw_blobs.append(
                {
                    "cx": float(cx),
                    "top": float(py + y_off),
                    "bot": float(py + ph + y_off),
                    "w": float(eff_w),
                    "h": float(ph),
                    "x0": float(px),
                    "x1": float(px + pw),
                    "area": p_area,
                    "is_pointer": bool(is_pointer),
                    "has_pointer": bool(has_pointer),
                    "pointer_img_dir": int(pointer_img_dir),
                    "near_pair": bool(was_split),
                    "orange_score": orange_score,
                }
            )

    if not raw_blobs:
        return []

    # Vertically reunite split blobs (e.g., reflective white cone collar or shadow cut)
    raw_blobs.sort(key=lambda b: b["bot"])
    merged: list[dict[str, Any]] = []
    for b in raw_blobs:
        attached = False
        if not b["is_pointer"]:
            for m in merged:
                if m["is_pointer"]:
                    continue
                gap = b["top"] - m["bot"]
                max_w_pair = max(b["w"], m["w"])
                max_h_pair = max(b["h"], m["h"])
                if (
                    abs(b["cx"] - m["cx"]) < 0.45 * max_w_pair + 2.0
                    and -0.35 * min(b["h"], m["h"]) <= gap <= 0.55 * max_h_pair + 2.5
                    and b["bot"] > m["bot"]
                ):
                    total_a = m["area"] + b["area"]
                    m["cx"] = (m["cx"] * m["area"] + b["cx"] * b["area"]) / total_a
                    m["top"] = min(m["top"], b["top"])
                    m["bot"] = max(m["bot"], b["bot"])
                    m["x0"] = min(m["x0"], b["x0"])
                    m["x1"] = max(m["x1"], b["x1"])
                    m["w"] = max(m["w"], b["w"])
                    m["h"] = m["bot"] - m["top"]
                    m["area"] = total_a
                    m["has_pointer"] = m["has_pointer"] or b["has_pointer"]
                    if b["pointer_img_dir"] != 0 and m["pointer_img_dir"] == 0:
                        m["pointer_img_dir"] = b["pointer_img_dir"]
                    m["near_pair"] = m["near_pair"] or b["near_pair"]
                    m["orange_score"] = max(m["orange_score"], b["orange_score"])
                    attached = True
                    break
        if not attached:
            merged.append(b)

    # Dark rubber base refinement for upright cones: refine v_foot down to pavement contact
    sub_h = y_end - y_off
    for m in merged:
        v_foot = m["bot"]
        if not m["is_pointer"] and m["h"] >= 7.0:
            by_sub = int(round(m["bot"])) - y_off
            bh = m["h"]
            bw = m["w"]
            cx_i = int(round(m["cx"]))
            max_ext = min(max(2, int(round(0.15 * bh))), sub_h - 1 - by_sub)
            if max_ext >= 2 and 2 <= by_sub < sub_h - 2:
                pave_samples = []
                ry0, ry1 = max(0, by_sub - 2), min(sub_h, by_sub + 3)
                for sx0, sx1 in (
                    (max(0, int(cx_i - 1.5 * bw)), max(0, int(cx_i - 0.75 * bw))),
                    (min(w, int(cx_i + 0.75 * bw)), min(w, int(cx_i + 1.5 * bw))),
                ):
                    if sx1 > sx0 + 1:
                        pave_samples.append(L_sub[ry0:ry1, sx0:sx1].ravel())
                if pave_samples:
                    pave_L = float(np.median(np.concatenate(pave_samples)))
                    bx0 = max(0, int(cx_i - 0.38 * bw))
                    bx1 = min(w, int(cx_i + 0.38 * bw) + 1)
                    if bx1 > bx0:
                        ext_px = 0
                        for dy in range(max_ext):
                            row_L = float(np.median(L_sub[by_sub + dy, bx0:bx1]))
                            if row_L < pave_L - 16.0:
                                ext_px = dy + 1
                            elif dy >= 1:
                                break
                        if ext_px > 0:
                            v_foot = y_off + by_sub + float(ext_px)
                        else:
                            v_foot = m["bot"] + min(2.0, 0.04 * bh)
        m["v_foot"] = min(float(h - 1), float(v_foot))

    # Pair separate lying-down pointer blobs with nearby upright cones
    uprights = [m for m in merged if not m["is_pointer"]]
    pointers = [m for m in merged if m["is_pointer"]]
    for ptr in pointers:
        best_u = None
        best_d = 999.0
        for u in uprights:
            mh = max(u["h"], 6.0)
            dv = abs(ptr["v_foot"] - u["v_foot"])
            du = abs(ptr["cx"] - u["cx"])
            if dv <= 0.55 * mh + 3.0 and 0.25 * mh <= du <= 2.8 * mh + 6.0:
                if du < best_d:
                    best_d = du
                    best_u = u
        if best_u is not None:
            best_u["has_pointer"] = True
            best_u["pointer_img_dir"] = 1 if ptr["cx"] > best_u["cx"] else -1

    # Tag adjacent upright pairs (double-stacked SCCA gate markers)
    for i in range(len(uprights)):
        a = uprights[i]
        for j in range(i + 1, len(uprights)):
            b = uprights[j]
            mh = max(a["h"], b["h"])
            if min(a["h"], b["h"]) < 0.55 * mh or mh < 8.0:
                continue
            if abs(a["v_foot"] - b["v_foot"]) > 0.35 * mh + 2.0:
                continue
            sep = abs(a["cx"] - b["cx"]) / mh
            if 0.38 <= sep <= 2.35:
                a["near_pair"] = True
                b["near_pair"] = True

    # Convert to compact normalized format
    out: list[dict[str, Any]] = []
    inv_w = 1.0 / float(w)
    inv_h = 1.0 / float(h)
    for m in merged:
        un = m["cx"] * inv_w
        vn = m["v_foot"] * inv_h
        if is_car_body_pixel(camera, un, vn):
            continue
        # Aspect ratio guard for standalone blobs
        ar = m["w"] / max(1.0, m["h"])
        if not m["is_pointer"] and not (0.14 <= ar <= 1.65):
            continue
        out.append(
            {
                "un": round(float(un), 5),
                "vn": round(float(vn), 5),
                "wn": round(float(m["w"] * inv_w), 5),
                "hn": round(float((m["v_foot"] - m["top"]) * inv_h), 5),
                "bbox_norm": [
                    round(float(m["x0"] * inv_w), 4),
                    round(float(m["top"] * inv_h), 4),
                    round(float(m["x1"] * inv_w), 4),
                    round(float(m["v_foot"] * inv_h), 4),
                ],
                "area": int(m["area"]),
                "is_pointer": bool(m["is_pointer"]),
                "has_pointer": bool(m["has_pointer"]),
                "pointer_img_dir": int(m["pointer_img_dir"]),
                "near_pair": bool(m["near_pair"]),
                "orange_score": round(float(m["orange_score"]), 3),
            }
        )
    return out


FOE_CACHE_VERSION = "foe_v1"


def _clip_cache_key(
    relpath: str,
    stat_size: int,
    stat_mtime_ns: int,
    camera: str,
    w: int,
    h: int,
    stride: int,
) -> str:
    payload = f"{DETECTOR_VERSION}|{relpath}|{stat_size}|{stat_mtime_ns}|{camera}|{w}x{h}|s{stride}"
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:20]


def _foe_cache_path(cache_dir: Path, relpath: str, stat_size: int, stat_mtime_ns: int) -> Path:
    payload = f"{FOE_CACHE_VERSION}|{relpath}|{stat_size}|{stat_mtime_ns}"
    key = hashlib.sha1(payload.encode("utf-8")).hexdigest()[:20]
    return cache_dir / f"foe_{key}.json"


def load_cached_foe(
    event_dir: Path,
    relpath: str,
    cache_dir: Path | None,
) -> tuple[bool, tuple[float, float, int] | None]:
    """Return (cache_hit, foe_tuple_or_None) for a front clip keyed by (relpath, size, mtime_ns)."""
    if cache_dir is None:
        return False, None
    video_path = (event_dir / relpath).resolve()
    if not video_path.is_file():
        return False, None
    st = video_path.stat()
    cpath = _foe_cache_path(cache_dir, relpath, st.st_size, st.st_mtime_ns)
    if not cpath.is_file():
        return False, None
    try:
        data = json.loads(cpath.read_text(encoding="utf-8"))
        val = data.get("foe")
        if val is None:
            return True, None
        if isinstance(val, list) and len(val) == 3:
            return True, (float(val[0]), float(val[1]), int(val[2]))
    except Exception:
        return False, None
    return False, None


def save_cached_foe(
    event_dir: Path,
    relpath: str,
    cache_dir: Path | None,
    foe_prior: tuple[float, float, int] | None,
) -> None:
    """Persist computed FOE prior for a front clip atomically in vision_cache/."""
    if cache_dir is None:
        return
    video_path = (event_dir / relpath).resolve()
    if not video_path.is_file():
        return
    st = video_path.stat()
    cache_dir.mkdir(parents=True, exist_ok=True)
    cpath = _foe_cache_path(cache_dir, relpath, st.st_size, st.st_mtime_ns)
    tmp = cpath.with_suffix(f".{threading.get_ident()}.tmp")
    payload = {
        "version": FOE_CACHE_VERSION,
        "foe": None if foe_prior is None else [round(float(foe_prior[0]), 6), round(float(foe_prior[1]), 6), int(foe_prior[2])],
    }
    try:
        tmp.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
        tmp.replace(cpath)
    except Exception:
        tmp.unlink(missing_ok=True)


def scan_clip_interval(
    event_dir: Path,
    relpath: str,
    camera: str,
    t_start: float,
    t_end: float,
    stride: int = 4,
    cache_dir: Path | None = None,
    threads: int = 2,
) -> list[dict[str, Any]]:
    """Scan [t_start, t_end] of one camera clip for cone detections, using incremental-safe disk cache.

    Cache entries are keyed by (relpath, size, mtime_ns, camera, size, stride) with +-1.0s padding
    around the scanned interval so minor Heat 2+ start/finish shifts remain 100% cache hits.
    """
    video_path = (event_dir / relpath).resolve()
    if not video_path.is_file() or t_end <= t_start + 0.02:
        return []
    w, h = FRONT_WORK_SIZE if camera == "front" else SIDE_WORK_SIZE
    st = video_path.stat()
    cpath: Path | None = None
    existing_data: dict[str, Any] | None = None

    if cache_dir is not None:
        cache_dir.mkdir(parents=True, exist_ok=True)
        ck = _clip_cache_key(relpath, st.st_size, st.st_mtime_ns, camera, w, h, stride)
        cpath = cache_dir / f"{ck}.json.gz"
        if cpath.is_file():
            try:
                with gzip.open(cpath, "rt", encoding="utf-8") as fh:
                    loaded = json.load(fh)
                if isinstance(loaded, dict) and isinstance(loaded.get("frames"), list):
                    existing_data = loaded
                    intervals = loaded.get("intervals") or []
                    if any(a <= t_start + 0.05 and b >= t_end - 0.05 for a, b in intervals):
                        return [
                            fr
                            for fr in loaded["frames"]
                            if (t_start - 0.05) <= fr["pts_s"] <= (t_end + 0.05)
                        ]
            except Exception:
                existing_data = None

    # Pad slightly (+/- 0.25 s) on cold decode so minor Heat 2+ course_reference shifts stay cache hits
    req_lo = max(0.0, float(t_start) - 0.25)
    req_hi = float(t_end) + 0.25
    results = _stream_scan_video_slice(
        video_path,
        camera=camera,
        t_start=req_lo,
        t_end=req_hi,
        width=w,
        height=h,
        stride=stride,
        threads=threads,
    )

    if cpath is not None:
        merged_frames = results
        intervals = [[round(req_lo, 3), round(req_hi, 3)]]
        if existing_data is not None:
            by_pts: dict[float, dict[str, Any]] = {
                float(fr["pts_s"]): fr for fr in existing_data.get("frames", [])
            }
            for fr in results:
                by_pts[float(fr["pts_s"])] = fr
            merged_frames = [by_pts[k] for k in sorted(by_pts.keys())]
            intervals = list(existing_data.get("intervals") or []) + intervals

        tmp = cpath.with_suffix(f".{threading.get_ident()}.tmp")
        try:
            with gzip.open(tmp, "wt", encoding="utf-8", compresslevel=1) as fh:
                json.dump({"intervals": intervals, "frames": merged_frames}, fh, separators=(",", ":"))
            tmp.replace(cpath)
        except Exception:
            tmp.unlink(missing_ok=True)

    return [fr for fr in results if (t_start - 0.05) <= fr["pts_s"] <= (t_end + 0.05)]


def extract_cone_thumb(event_dir: Path | str, cone_evidence: dict[str, Any]) -> bytes:
    """Extract a crisp JPEG evidence crop with bounding box around a mapped cone (~100 ms).

    cone_evidence: {run_id, camera, relpath, pts_s, bbox_norm: [x0, y0, x1, y1]}
    """
    ev_dir = Path(event_dir).resolve()
    relpath = str(cone_evidence.get("relpath") or "")
    video_path = (ev_dir / relpath).resolve()
    # Confine strictly inside event_dir
    if not str(video_path).startswith(str(ev_dir)) or not video_path.is_file():
        raise FileNotFoundError(f"Evidence video not found: {relpath}")

    pts_s = float(cone_evidence.get("pts_s", 0.0))
    camera = str(cone_evidence.get("camera", "front"))
    bbox_norm = cone_evidence.get("bbox_norm") or [0.45, 0.45, 0.55, 0.55]

    w, h = (1152, 746) if camera == "front" else (960, 622)
    ff = get_ffmpeg_exe()
    seek = max(0.0, pts_s - 0.9)
    vf = f"select='gte(t,{max(0.0, pts_s - 0.02):.4f})',scale={w}:{h}:flags=bilinear"
    cmd = [
        ff,
        "-hide_banner",
        "-loglevel",
        "error",
        "-threads",
        "2",
        "-ss",
        f"{seek:.4f}",
        "-copyts",
        "-i",
        str(video_path),
        "-an",
        "-sn",
        "-vf",
        vf,
        "-frames:v",
        "1",
        "-fps_mode",
        "passthrough",
        "-pix_fmt",
        "bgr24",
        "-f",
        "rawvideo",
        "-",
    ]
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10)
    frame_bytes = w * h * 3
    if len(res.stdout) < frame_bytes:
        # Fallback: direct fast seek without copyts select
        cmd_fb = [
            ff,
            "-hide_banner",
            "-loglevel",
            "error",
            "-ss",
            f"{max(0.0, pts_s):.4f}",
            "-i",
            str(video_path),
            "-an",
            "-sn",
            "-vf",
            f"scale={w}:{h}:flags=bilinear",
            "-frames:v",
            "1",
            "-pix_fmt",
            "bgr24",
            "-f",
            "rawvideo",
            "-",
        ]
        res = subprocess.run(cmd_fb, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10)
        if len(res.stdout) < frame_bytes:
            raise RuntimeError(f"Could not decode evidence frame at {pts_s:.3f}s from {relpath}")

    img = np.frombuffer(res.stdout[:frame_bytes], np.uint8).reshape(h, w, 3).copy()
    x0 = int(round(float(bbox_norm[0]) * w))
    y0 = int(round(float(bbox_norm[1]) * h))
    x1 = int(round(float(bbox_norm[2]) * w))
    y1 = int(round(float(bbox_norm[3]) * h))
    cx = (x0 + x1) // 2
    cy = (y0 + y1) // 2
    bw = max(8, x1 - x0)
    bh = max(8, y1 - y0)

    # Draw crisp mint-green bounding box + pavement contact tick
    pad = 3
    cv2.rectangle(img, (x0 - pad, y0 - pad), (x1 + pad, y1 + pad), (20, 28, 24), 4, cv2.LINE_AA)
    cv2.rectangle(img, (x0 - pad, y0 - pad), (x1 + pad, y1 + pad), (196, 255, 113), 2, cv2.LINE_AA)
    cv2.circle(img, (cx, y1), 4, (50, 220, 255), -1, cv2.LINE_AA)

    # Crop generous contextual window (~380x250) around the cone so surroundings are legible
    crop_w = max(320, min(w, int(max(bw * 7.5, 360))))
    crop_h = int(round(crop_w * 0.66))
    crop_h = min(h, max(210, crop_h))
    left = max(0, min(w - crop_w, cx - crop_w // 2))
    top = max(0, min(h - crop_h, cy - int(crop_h * 0.52)))
    crop = img[top : top + crop_h, left : left + crop_w]
    out = cv2.resize(crop, (384, 254), interpolation=cv2.INTER_AREA)

    # Subtle bottom bar with camera & timestamp
    bar = np.full((26, 384, 3), (22, 27, 30), dtype=np.uint8)
    label = f"{camera.replace('_', ' ')}  |  {pts_s:.2f}s"
    run_id = cone_evidence.get("run_id")
    if run_id:
        label = f"{run_id}  |  " + label
    cv2.putText(bar, label[:46], (8, 18), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (230, 240, 238), 1, cv2.LINE_AA)
    final = np.vstack([out, bar])

    ok, enc = cv2.imencode(".jpg", final, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
    if not ok:
        raise RuntimeError("JPEG encoding failed")
    return enc.tobytes()
