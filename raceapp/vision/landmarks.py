"""Reviewed upright identities in camera pixels, never fixed map coordinates."""

from __future__ import annotations

import json
import math
from collections import defaultdict

import numpy as np

from raceapp.telemetry.exposures import measured_frames

from .calibration import MODEL3_SPECS, level_mount, level_ray


def rear_base(mount, u, v, roll, pitch):
    """Intersect a native rear-camera ray with the road relative to the car."""
    width, height = mount["image_size_px"]
    if not (0 <= u < width and 0 <= v < height):
        raise ValueError("Rear landmark contact is outside the source frame.")
    xf, yr, down = level_ray(mount, u, v, roll, pitch)
    pivot = MODEL3_SPECS["roll_center_m"]
    cam = MODEL3_SPECS["cameras"]["back"]
    x0, y0, z0 = level_mount(cam["x_m"], cam["y_m"], pivot - mount["z_m"], roll, pitch)
    if not (down > 0 and np.isfinite(down) and z0 < pivot):
        raise ValueError("Rear landmark ray does not intersect the road.")
    scale = (pivot - z0) / down
    distance = scale * math.hypot(xf, yr)
    return float(x0 + scale * xf), float(y0 + scale * yr), math.atan2(yr, xf), float(distance)


def _vote(tr, rid, clip, mount, idx, pts, mark):
    seq, label, u, v, *pointer = mark
    width, height = mount["image_size_px"]
    xb, yb, ray, d = rear_base(mount, u, v, tr["roll_rad"][idx], tr["pitch_rad"][idx])
    heading, t = float(tr["heading_rad"][idx]), float(tr["t_s"][idx])
    # Uncertainty along a shallow ground ray grows quadratically with range.
    # Keep a floor for the contact point, lever arm and local pavement slope.
    radial, transverse = math.hypot(.12, .024 * d**2), math.hypot(.08, .018 * d)
    h = mount["focal_px"] * MODEL3_SPECS["cone_height_m"] / max(d, 1.)
    bounds = [(u - .55*h) / width, (v - 1.25*h) / height, (u + .55*h) / width, (v + .25*h) / height]
    evidence = dict(run_id=rid, camera="back", relpath=clip["files"]["back"],
                    pts_s=float(pts), seq=seq, uv=[u, v], label=label,
                    bbox_norm=np.clip(bounds, 0, 1).round(5).tolist())
    direction = None
    if pointer:
        if len(pointer) != 2:
            raise ValueError("A pointer needs the u,v of its broad end.")
        xp, yp, _, _ = rear_base(mount, *pointer, tr["roll_rad"][idx], tr["pitch_rad"][idx])
        if math.hypot(xp - xb, yp - yb) < MODEL3_SPECS["cone_height_m"] / 2:
            raise ValueError(f"Pointer and upright coincide at {seq}.")
        direction = heading + math.atan2(yp - yb, xp - xb)
        evidence["pointer_uv"] = pointer
    ob = dict(sample_idx=int(idx), t_s=t, cam="back", is_side_cam=False, x_b_m=xb,
              y_b_m=yb, ray_rad=ray, sigma_x_m=radial, sigma_y_m=transverse, weight=1.)
    s, c = math.sin(heading), math.cos(heading)
    return dict(run_id=rid, camera="back", x=float(tr["east_m"][idx] + s*xb + c*yb),
                y=float(tr["north_m"][idx] + c*xb - s*yb), heading_rad=heading,
                n=1, min_range_m=d, drift_m=radial,
                has_pointer=bool(pointer), pointer_dir_rad=direction, is_gate_pair=False,
                obs_points=[ob], weight=1/(radial*transverse), evidence=evidence)


def reviewed_bases(event, runs, trajectories, lens):
    """Resolve the whole review against actual exposures before replacing any tracks."""
    path = event / "configs" / "landmark_sightings.json"
    if not path.is_file():
        return
    doc = json.loads(path.read_text(encoding="utf-8-sig"))
    if "mount" not in lens or lens.get("projection") != "equidistant" or lens["focal_length_px"] <= 0:
        raise ValueError("Marked rear bases need an equidistant rear lens with its mount in configs/rear-lens.json.")
    mount = dict(lens["mount"])
    mount["focal_px"] = lens["focal_length_px"] * mount["image_size_px"][0] / lens["image_size_px"][0]
    mount["k"] = 0.
    sources = {c["stamp"]: (r["run_id"], c) for r in runs for c in r["clips"]}
    votes = defaultdict(list)
    front = {}
    for key, cam in (("rear_bases", "back"), ("front_tracks", "front")):
        for stamp, marks in doc[key].items():
            if stamp not in sources:
                raise ValueError(f"Cannot resolve reviewed landmarks without the clip {stamp}.")
            rid, clip = sources[stamp]
            tr = trajectories[rid]
            match = measured_frames(event, clip, cam, tr, [row[0] for row in marks])
            if match is None:
                raise ValueError(f"Missing calibrated exposure for {stamp} {cam} in landmark_sightings.json.")
            seen = set()
            pixels = set()
            for idx, pts, row in zip(*match, marks):
                if cam == "front":
                    seq, *bbox, label = row
                    contact = clip["files"][cam], round(float(pts), 4), tuple(bbox)
                    if len(bbox) != 4 or contact in front or (label is not None and label not in votes):
                        raise ValueError(f"Invalid or duplicate front review at {stamp} {seq}.")
                    front[contact] = label
                    continue
                seq, label, u, v, *_ = row
                if not label or (seq, label) in seen or (seq, u, v) in pixels:
                    raise ValueError(f"Duplicate or missing rear identity at {stamp} {seq}.")
                seen.add((seq, label))
                pixels.add((seq, u, v))
                votes[label].append(_vote(tr, rid, clip, mount, idx, pts, row))
    for label, group in votes.items():
        if len({v["run_id"] for v in group}) < 2:
            raise ValueError(f"Landmark {label} requires independent runs.")
    if not votes:
        raise ValueError("An empty review cannot replace front tracks.")
    return votes, front


def combine_review(clusters, review, hints, shifts, qa):
    """Replace exact inspected front fragments only. Keep neighbours in the same frame."""
    votes, front = review
    unmatched = front.copy()
    linked = defaultdict(list)
    kept = []
    for group in clusters:
        others = []
        for vote in group:
            ev = vote["evidence"]
            key = ev["relpath"], ev["pts_s"], tuple(ev["bbox_norm"])
            if key in unmatched:
                label = unmatched.pop(key)
                if label is not None:
                    linked[label].append(vote)
            else:
                others.append(vote)
        if others:
            kept.append(others)
    if unmatched:
        raise ValueError(f"{len(unmatched)} reviewed front tracks changed. Recheck the affected frames.")
    for label in sorted(votes):
        group = []
        for v in votes[label]:
            rid = v["run_id"]
            obs = v["obs_points"][0]
            at = hints[rid][obs["sample_idx"]]
            x, y = v["x"], v["y"]
            if rid in shifts:
                shift = shifts[rid]
                x += np.interp(at, shift["s_m"], shift["de_m"])
                y += np.interp(at, shift["s_m"], shift["dn_m"])
            group.append(dict(v, x=x, y=y, station=at + obs["x_b_m"]))
        kept.append(group + linked[label])
    qa["reviewed_bases"] = dict(
        identities=len(votes), exposures=sum(map(len, votes.values())),
        replaced_tracks=sum(v is None for v in front.values()), linked_tracks=sum(map(len, linked.values())),
    )
    return kept
