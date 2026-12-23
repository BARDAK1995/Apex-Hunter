"""Check slalom geometry from repeated, long-baseline front views.

At road resolution a far upright and its horizontal pointer often touch.
Find the upper taper at full resolution, where the two are separable.
The rows only select audit frames. No straightness or spacing residual is
ever imposed on the reconstruction.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

import cv2
import numpy as np
from scipy.optimize import linear_sum_assignment

from raceapp.media import native_frames

from .calibration import FRONT_LENS, HW4_ASPECT, MODEL3_SPECS


def chains(cones):
    """Find alternating pointer approaches and collapse the reverse traversal."""
    seen = set()
    entries = []
    for c in cones:
        if c.get("pointer_dir_rad") is None or "row" in c:
            continue
        for a in c["approaches"]:
            if abs(a["d_m"]) < 4.0:
                entries.append((a["s_m"], a["d_m"], a["heading_rad"], c))
    entries.sort(key=lambda p: p[0])
    groups = []
    for i, (s, side, angle, c) in enumerate(entries):
        group = [c]
        for t, d, h, b in entries[i + 1 :]:
            if t - s > 32.0 or t - s < 11.0 or d * side >= 0.0 or np.cos(h - angle) < 0.75:
                break
            if np.cos(b["pointer_dir_rad"] - group[-1]["pointer_dir_rad"]) > -0.48:
                break
            trial = group + [b]
            xy = np.array([(v["x"], v["y"]) for v in trial])
            diff = xy[-1] - xy[0]
            span = np.linalg.norm(diff)
            if span < 1.0 or abs((xy - xy[0]) @ [diff[1], -diff[0]]).max() > 2.4 * span:
                break
            group = trial
            s, side, angle = t, d, h
        if len(group) >= 3:
            groups.append(group)
    for group in sorted(groups, key=len, reverse=True):
        ids = {c["id"] for c in group}
        if len(seen & ids) < 2:
            seen.update(ids)
            yield group


def _tips(bgr):
    """Centre the cone on the top half of its orange silhouette."""
    blue, green, red = cv2.split(bgr)
    mask = cv2.subtract(red, cv2.max(green, blue)) > 28
    stats = cv2.connectedComponentsWithStats(mask.astype("uint8"), 8)[2]
    tips = []
    for x, y, w, h, area in stats[1:]:
        if w < 3 or h < 9 or h > 390 or area < 21:
            continue
        _, columns = np.nonzero(mask[y + int(0.07 * h) : y + int(0.48 * h), x : x + w])
        if len(columns) and 0.05 * h < np.ptp(columns) < 0.62 * h:
            tips.append(((x + np.median(columns) + 0.5) / 2896, (704 + y + h - 1.0) / 1876, h / 1876))
    return tips


def _scan(event, cache, stride, item):
    """Use exact matching exposure timestamps, on the same decimation phase."""
    path, times = item
    file = event / path
    stat = file.stat()
    keys = sorted(times)
    name = f"tips1|{path}|{stat.st_size}|{stat.st_mtime_ns}|{stride}|{keys}"
    target = cache / ("tips_" + hashlib.sha256(name.encode()).hexdigest()[:24] + ".json")
    if target.is_file():
        return path, {float(t): v for t, v in json.loads(target.read_bytes()).items()}
    spans = np.split(keys, 1 + np.flatnonzero(np.diff(keys) > 0.32))
    where = "+".join(f"between(t,{v[0] - 0.001:.5f},{v[-1] + 0.001:.5f})" for v in spans)
    # Canonical HW4 geometry. Decode only the useful central band to Python.
    vf = f"select='not(mod(n,{stride}))*({where})',scale=2896:1876,crop=2896:810:0:704"
    found = {}
    for time, frame in native_frames(file, 0.0, keys[-1] + 0.25, vf, (810, 2896, 3), "bgr24", 3):
        stamp = round(time, 5)
        if stamp in times:
            found[stamp] = _tips(frame)
    if set(found) != times:
        raise ValueError(f"Missing native slalom exposures in {path}")
    temp = target.with_suffix(f".{os.getpid()}.tmp")
    temp.write_text(json.dumps(found, separators=(",", ":")), encoding="utf-8")
    temp.replace(target)
    return path, found


def _frames(group, poses, front):
    """A single photograph must cover at least three stations down the line."""
    xy = np.array([[c["x"], c["y"]] for c in group])
    axis = xy[-1] - xy[0]
    axis /= np.linalg.norm(axis)
    st = xy @ axis
    for rid, frames in front.items():
        pose = poses[rid]
        h = pose["heading_rad"]
        fwd = np.column_stack([np.sin(h), np.cos(h)])
        right = fwd[:, ::-1] * [1.0, -1.0]
        pos = np.column_stack([pose["east_m"], pose["north_m"]])
        for fr in frames:
            i = fr["sample_idx"]
            if abs(fr["dt_to_sample"]) > 0.005 or abs(fwd[i] @ axis) < 0.8:
                continue
            d = xy - pos[i]
            x, y = d @ fwd[i], d @ right[i]
            ok = (x > 5.0) & (x < 85.0) & (abs(y) < 0.335 * x)
            if np.any(ok[2:] & ok[1:-1] & ok[:-2]):
                yield rid, fr, st, axis, fwd[i], right[i], d, x, y


def _matches(lens, x, y, tips, roll, pitch):
    """Associate by position and apparent height, resolving occlusions one to one."""
    if len(tips) < 2:
        return None
    a, b, h = np.asarray(tips).T
    u, v, _ = lens.project_body_to_image(x, y, roll, pitch)
    focal = FRONT_LENS["focal_widths"]
    du = (a - u[:, None]) * x[:, None] / focal
    dv = (b - v[:, None]) * x[:, None] / (focal * HW4_ASPECT)
    dh = h * x[:, None] / (focal * HW4_ASPECT)
    cost = (du / 0.55) ** 2 + (dv / 0.22) ** 2 + ((dh - MODEL3_SPECS["cone_height_m"]) / 0.108) ** 2
    cost[(x < 5.0) | (x > 85.0)] = 1.0e5
    i, j = linear_sum_assignment(cost)
    ok = cost[i, j] < 8.0
    i, j = i[ok], j[ok]
    if len(i) < 2:
        return None
    bx, by, _ = lens.ground(a[j], b[j], roll, pitch)
    return i, bx, by


def _rays(lens, poses, rows, boxes, group, observations):
    """Replace an existing low-resolution sighting on the same exposure at most once."""
    triples = defaultdict(lambda: defaultdict(list))
    for rid, fr, st, axis, fwd, right, d, x, y in rows:
        k = fr["sample_idx"]
        pose = poses[rid]
        roll, pitch = pose["roll_rad"][k], pose["pitch_rad"][k]
        result = _matches(lens, x, y, boxes[fr["relpath"]][fr["pts_s"]], roll, pitch)
        if result is None:
            continue
        i, bx, by = result
        cx, cy, _ = lens.frame(roll, pitch)
        ray = np.outer(bx - cx, fwd) + np.outer(by - cy, right)
        # The chord estimate uses relative bearings from ONE picture.
        # Project onto planes at the measured station intervals. Taking
        # the second difference removes camera offset and a common slope.
        depth = (d[i] - cx * fwd - cy * right) @ axis
        lat = depth * (ray @ [axis[1], -axis[0]]) / (ray @ axis)
        for l, j in enumerate(i):
            if l >= 2 and i[l - 2] == j - 2:
                frac = (st[j - 1] - st[j - 2]) / (st[j] - st[j - 2])
                offset = lat[l - 1] - (1.0 - frac) * lat[l - 2] - frac * lat[l]
                triples[j - 1][rid].append(offset)
            if not (6.0 < x[j] and 0.5 * x[j] < bx[l] < 1.8 * x[j]):
                continue
            # Keep the measured range, even though its uncertainty is
            # large at distance. The line of sight is much better resolved.
            cid = group[j]["id"]
            observations[rid][cid, k, "front"] = dict(
                cone_id=cid,
                sample_idx=k,
                t_s=round(float(pose["t_s"][k]), 4),
                cam="front",
                is_side_cam=False,
                native_tip=True,
                weight=1.0,
                x_b_m=round(float(bx[l]), 4),
                y_b_m=round(float(by[l]), 4),
                ray_rad=float(np.arctan2(by[l] - cy, bx[l] - cx)),
                sigma_x_m=round(0.12 + 0.003 * float(bx[l]) ** 2, 4),
                sigma_y_m=round(0.023 + 0.00067 * float(bx[l]), 4),
            )
    return triples


def evaluate(cones, reports):
    """Update geometry diagnostics after BA without redecoding any video."""
    coords = {c["id"]: np.array([c["x"], c["y"]]) for c in cones}
    for row in reports:
        xy = np.array([coords[i] for i in row["ids"]])
        center = xy - xy.mean(0)
        axis = np.linalg.svd(center, full_matrices=False)[2][0]
        row["max_line_deviation_m"] = round(float(abs(center @ [axis[1], -axis[0]]).max()), 3)
        for check in row["chords"]:
            a, b, c = [coords[i] for i in check["ids"]]
            diff = c - a
            value = (b - a) @ [diff[1], -diff[0]] / max(0.01, np.linalg.norm(diff))
            check["map_m"] = round(float(value), 3)
            measured = check.get("camera_m")
            if measured is not None:
                err = abs(value - measured)
                check["disagreement_m"] = round(float(err), 3)
                check["review"] = bool(err > max(0.20, 3 * check["run_mad_m"]))


def refine(event, cache, stride, front, lens, poses, cones, observations):
    """Audit long slaloms and attach the actual high-resolution image rays."""
    groups = [(group, list(_frames(group, poses, front))) for group in chains(cones)]
    by_file = defaultdict(set)
    for _, rows in groups:
        for _, fr, *_ in rows:
            by_file[fr["relpath"]].add(fr["pts_s"])
    if not by_file:
        return []
    cache.mkdir(parents=True, exist_ok=True)
    prev = cv2.getNumThreads()
    try:
        cv2.setNumThreads(1)
        with ThreadPoolExecutor(max_workers=min(5, len(by_file))) as pool:
            boxes = dict(pool.map(lambda t: _scan(event, cache, stride, t), by_file.items()))
    finally:
        cv2.setNumThreads(prev)
    index = {
        rid: {(o["cone_id"], o["sample_idx"], o["cam"]): o for o in records}
        for rid, records in observations["runs"].items()
    }
    reports = []
    for group, rows in groups:
        triples = _rays(lens, poses, rows, boxes, group, index)
        ids = [c["id"] for c in group]
        report = dict(ids=ids, frames=len(rows), chords=[])
        for i in range(1, len(ids) - 1):
            values = [np.median(v) for v in triples[i].values()]
            chord = dict(
                ids=ids[i - 1 : i + 2], runs=len(values), exposures=sum(len(a) for a in triples[i].values())
            )
            if len(values) >= 3:
                mid = np.median(values)
                mad = np.median(abs(np.asarray(values) - mid))
                if mad < 0.15:
                    chord.update(camera_m=round(float(mid), 3), run_mad_m=round(float(mad), 3))
            report["chords"].append(chord)
        reports.append(report)
    for rid, slot in index.items():
        observations["runs"][rid] = sorted(
            slot.values(), key=lambda o: (o["sample_idx"], o["cone_id"], o["cam"])
        )
    evaluate(cones, reports)
    return reports
