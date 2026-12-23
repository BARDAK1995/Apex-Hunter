"""Repeated side-camera sightings of closely spaced rows.

A sequence of uniformly spaced bases is ambiguous under nearest-neighbour
matching. Recover its order independently looking left and looking right,
then require the reverse traversal to agree in count and relative spacing.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.spatial import cKDTree


@dataclass
class Sighting:
    rid: str
    camera: str
    detection: dict
    xy: np.ndarray
    heading: float
    station: float

    @property
    def close(self):
        x, y = self.detection["body"]
        return abs(x) < 8.0 and abs(y) < 6.5 and self.detection["hn"] > 0.032


@dataclass
class Peak:
    xy: np.ndarray
    hits: list[Sighting]

    @property
    def station(self):
        return np.median([p.station for p in self.hits])


def survey(side_detections, trajectories, stations, shifts):
    """Register the short-range measurements using the same priors as the front."""
    result = []
    for cam, by_run in (side_detections or {}).items():
        for rid, dets in by_run.items():
            if rid not in stations:
                continue
            z = trajectories[rid]
            xy = np.column_stack([z["east_m"], z["north_m"]])
            st = stations[rid]
            if rid in shifts:
                shift = shifts[rid]
                for i, key in enumerate(("de_m", "dn_m")):
                    xy[:, i] += np.interp(st, shift["s_m"], shift[key])
            hd = z["heading_rad"]
            c, s = np.cos(hd), np.sin(hd)
            for det in dets:
                if "body" not in det:
                    continue
                x, y = det["body"]
                k = det["sample_idx"]
                point = xy[k] + (x * s[k] + y * c[k], x * c[k] - y * s[k])
                result.append(Sighting(rid, cam, det, point, hd[k], st[k] + x))
    return result


def _peaks(samples):
    """Seek modes with votes from different runs and compatible headings."""
    if not samples:
        return []
    xy = np.array([p.xy for p in samples])
    headings = np.array([p.heading for p in samples])
    ids = np.array([p.rid for p in samples])
    features = np.column_stack([xy, 1.3 * np.sin(headings), 1.3 * np.cos(headings)])
    tree = cKDTree(features)
    i, j = tree.query_pairs(1.1, output_type="ndarray").T
    width = 0.395
    strength = np.exp(-0.5 * np.sum(((features[i] - features[j]) / width) ** 2, axis=1)) * (ids[i] != ids[j])
    density = np.bincount(np.r_[i, j], np.tile(strength, 2), minlength=len(xy))
    peaks = []
    taken = np.zeros(len(samples), bool)
    for idx in np.argsort(-density, kind="stable"):
        if density[idx] < 2.0:
            break
        if taken[idx]:
            continue
        local = np.asarray(tree.query_ball_point(features[idx], 1.45))
        center = xy[idx]
        for _ in range(5):
            err2 = np.sum((xy[local] - center) ** 2, axis=1)
            w = np.exp(-0.5 * err2 / width**2)
            center = w @ xy[local] / w.sum()
        err2 = np.sum((xy[local] - center) ** 2, axis=1)
        taken[local[err2 < 0.99**2]] = True
        if peaks and np.min(np.linalg.norm(np.array([p.xy for p in peaks]) - center, axis=1)) < 1.02:
            continue
        good = local[err2 < 0.60**2]
        if len(good) >= 5 and len(set(ids[good])) >= 3:
            peaks.append(Peak(center, [samples[k] for k in good]))
    return peaks


def _axis(points):
    return np.linalg.svd(points - points.mean(0), full_matrices=False)[2][0]


def _normal(axis):
    return np.array([axis[1], -axis[0]])


def _chains(peaks):
    """Fit contiguous near-collinear groups. Never fill in an absent base."""
    if len(peaks) < 5:
        return []
    points = np.array([p.xy for p in peaks])
    candidates = {}
    for i, j in sorted(cKDTree(points).query_pairs(12.0)):
        d = points[j] - points[i]
        if np.linalg.norm(d) < 4.0:
            continue
        d /= np.linalg.norm(d)
        along = (points - points[i]) @ d
        across = (points - points[i]) @ _normal(d)
        subset = np.flatnonzero(abs(across) < 0.765)
        subset = subset[np.argsort(along[subset])]
        for group in np.split(subset, 1 + np.flatnonzero(np.diff(along[subset]) > 4.1)):
            if len(group) < 5 or np.min(np.diff(along[group])) < 1.0:
                continue
            block = points[group]
            dev = abs((block - block.mean(0)) @ _normal(_axis(block)))
            if dev.max() <= 0.51:
                candidates[tuple(group)] = len(group) - np.sqrt(np.mean(dev**2))
    out, used = [], set()
    for indices in sorted(candidates, key=candidates.get, reverse=True):
        if not used.intersection(indices):
            used.update(indices)
            out.append([peaks[i] for i in indices])
    return out


def paired_rows(samples):
    """Match the full common span. A one-sided end must still be observed."""
    left, right = [
        _chains(_peaks([p for p in samples if p.camera.startswith(side)])) for side in ("left", "right")
    ]
    matches = []
    for a in left:
        p = np.array([v.xy for v in a])
        side_a = np.mean([np.exp(1j * v.heading) for k in a for v in k.hits])
        for b in right:
            if abs(len(a) - len(b)) > 1 or abs(a[0].station - b[0].station) < 40.0:
                continue
            side_b = np.mean([np.exp(1j * v.heading) for k in b for v in k.hits])
            if np.real(side_a * side_b.conjugate()) > -0.55:
                continue
            q = np.array([v.xy for v in b])
            row = b
            if (q[-1] - q[0]) @ (p[-1] - p[0]) < 0:
                q, row = q[::-1], b[::-1]
            n = min(len(a), len(b))
            plausible = []
            for i in range(len(a) - n + 1):
                for j in range(len(b) - n + 1):
                    delta = p[i : i + n] - q[j : j + n]
                    shift = np.median(delta, axis=0)
                    residual = np.linalg.norm(delta - shift, axis=1)
                    if (
                        np.linalg.norm(shift) < 2.5
                        and abs(shift @ _normal(_axis(p))) < 0.9
                        and np.median(residual) < 0.42
                        and residual.max() < 0.88
                    ):
                        plausible.append((i, j))
            if len(plausible) == 1:
                i, j = plausible[0]
                matches.append((a, row, i - j))
    return matches


def _vote(mode, **attributes):
    """One metric vote per pass, retaining the source pixels for every detection."""
    from collections import defaultdict

    groups = defaultdict(list)
    for p in mode.hits:
        groups[p.rid, p.camera].append(p)
    for (rid, cam), group in groups.items():
        peak = min(group, key=lambda s: np.linalg.norm(s.xy - mode.xy))
        det = peak.detection
        x, y = det["body"]
        yield dict(
            run_id=rid,
            camera=cam,
            x=peak.xy[0],
            y=peak.xy[1],
            station=peak.station,
            heading_rad=peak.heading,
            y_b_med=y,
            weight=7.0,
            min_range_m=np.hypot(x, y),
            drift_m=np.linalg.norm(peak.xy - mode.xy),
            n=len(group),
            has_pointer=False,
            pointer_dir_rad=None,
            is_gate_pair=False,
            obs_points=[],
            side_hits=group,
            **attributes,
            evidence=dict(
                run_id=rid, camera=cam, relpath=det["relpath"], pts_s=det["pts_s"], bbox_norm=det["bbox_norm"]
            ),
        )


def recover_rows(clusters, samples):
    """Associate by ordinal *before* fitting the positions. No spacing is imposed."""
    recovered, descriptions = [], []
    for number, (a, b, offset) in enumerate(paired_rows(samples)):
        n = max(len(a), len(b))
        slots = [[] for _ in range(n)]
        for chain, start in [(a, max(0, -offset)), (b, max(0, offset))]:
            for i, peak in enumerate(chain, start):
                slots[i].extend(_vote(peak, row=number, ordinal=i))
        # A ray from the return trip belongs to the corresponding return
        # peak, which may still be a full cone spacing away from the other pass.
        for chain, start in [(a, max(0, -offset)), (b, max(0, offset))]:
            coords = np.array([peak.xy for peak in chain])
            stations = np.array([peak.station for peak in chain])
            axis = _axis(coords)
            origin = coords.mean(0)
            dist = (coords - origin) @ axis
            keep = []
            for group in clusters:
                other = []
                for track in group:
                    pos = np.array([track["x"], track["y"]])
                    along = (pos - origin) @ axis
                    lateral = abs((pos - origin) @ _normal(axis))
                    delta = np.linalg.norm(coords - pos, axis=1)
                    idx = np.argmin(delta)
                    if (
                        abs(track["station"] - stations[idx]) > 32.0
                        or lateral > 1.10
                        or along < dist.min() - 2.2
                        or along > dist.max() + 2.2
                    ):
                        other.append(track)
                        continue
                    if delta[idx] < 1.2:
                        slots[idx + start].append(track)
                if other:
                    keep.append(other)
            clusters = keep
        recovered.extend(slots)
        descriptions.append(dict(left_peaks=len(a), right_peaks=len(b), count=n))
    return clusters + recovered, descriptions


def assign_side(samples, cones, votes):
    """Give each sighting one ID, shared by the fit and the clearance report."""
    if not samples or not cones:
        return
    from collections import defaultdict

    local = defaultdict(list)
    for j, cone in enumerate(cones):
        for vote in votes[cone["id"]]:
            for hit in vote.get("side_hits", []):
                hit.detection["cone_id"] = cone["id"]
            if "row" not in cone:
                local[vote["run_id"]].append((vote["x"], vote["y"], vote["station"], j))

    # At handoff the front and repeater share the same local odometry.
    # Absolute GPS drift can exceed a metre. Compare a near sighting with
    # its own pass before comparing it with a multi-run consensus.
    anchors = np.array([(c["x"], c["y"], a["s_m"], i) for i, c in enumerate(cones) for a in c["approaches"]])
    hits = defaultdict(list)
    for hit in samples:
        if "cone_id" not in hit.detection:
            hits[hit.rid].append(hit)
    for rid, group in hits.items():
        pts = np.array([p.xy for p in group])
        st = np.array([p.station for p in group])
        for targets in (np.asarray(local[rid]), anchors):
            if len(targets) == 0:
                continue
            distances, indices = cKDTree(targets[:, :2]).query(
                pts, k=min(6, len(targets)), distance_upper_bound=1.05
            )
            for hit, s, d, i in zip(group, st, distances.reshape(len(st), -1), indices.reshape(len(st), -1)):
                if "cone_id" in hit.detection or i[0] >= len(targets):
                    continue
                use = i < len(targets)
                rows = targets[i[use]]
                near = d[use]
                select = np.flatnonzero(abs(rows[:, 2] - s) < 32.0)
                if not len(select):
                    continue
                k = select[0]
                idx = int(rows[k, 3])
                ambiguous = (rows[select, 3] != idx) & (near[select] - near[k] < 0.18)
                if "row" not in cones[idx] and not ambiguous.any():
                    hit.detection["cone_id"] = cones[idx]["id"]


def low_sightings(side, registered):
    """Project short silhouettes separately. They never anchor a vehicle pose."""
    records = []
    for camera, by_run in side.items():
        for rid, dets in by_run.items():
            if rid not in registered:
                continue
            z = registered[rid]
            for d in dets:
                if "low_body" in d:
                    i = d["sample_idx"]
                    x, y = d["low_body"]
                    s, c = np.sin(z["heading_rad"][i]), np.cos(z["heading_rad"][i])
                    records.append(
                        (z["east_m"][i] + x * s + y * c, z["north_m"][i] + x * c - y * s, rid, camera, i)
                    )
    return records


def _consensus(samples, low):
    """Require repeated, compatible upright bases in two different cameras."""
    if not samples:
        return []
    tree = cKDTree([s.xy for s in samples])
    short = cKDTree(np.asarray([r[:2] for r in low]).reshape(-1, 2))
    peaks = []
    for p in _peaks(samples):
        hits = [samples[i] for i in tree.query_ball_point(p.xy, 0.66)]
        runs = {s.rid for s in hits}
        cameras = {s.camera for s in hits}
        if len(runs) < 3 or sum(len({s.rid for s in hits if s.camera == c}) >= 3 for c in cameras) < 2:
            continue
        # A short, lying cone can occasionally be detected as upright
        # when its base is edge-on. Test the entire set of views.
        if np.median([s.detection["rise_m"] for s in hits]) < 0.38:
            continue
        center = np.median([s.xy for s in hits], axis=0)
        if len(short.query_ball_point(center, 0.66)) > 1.8 * len(hits):
            continue
        peaks.append(Peak(center, hits))
    # An oblique view with a large range error can form a second mode.
    # Co-visibility distinguishes that tail from two nearby uprights.
    kept, seen = [], []
    for p in sorted(peaks, key=lambda p: -len(p.hits)):
        # At grazing angles the same distant base can move by an
        # entire spacing along a row. Require distinct detections in
        # repeated abeam views before accepting that second candidate.
        visible = {
            (s.rid, s.camera, s.detection["sample_idx"]): s
            for s in p.hits
            if abs(s.detection["body"][0]) < 5.0
        }
        for q, frames in zip(kept, seen):
            if np.linalg.norm(p.xy - q.xy) >= 1.65:
                continue
            together = {k[0] for k in frames.keys() & visible.keys() if frames[k] is not visible[k]}
            if len(together) < 2:
                break
        else:
            kept.append(p)
            seen.append(visible)
    return kept


def _front_exposures(c):
    return {(v["run_id"], o["sample_idx"]) for v in c["_votes"] for o in v["obs_points"]}


def reconcile(cones, xy, samples, low):
    """Resolve ambiguous front tracks against independent side-camera modes.

    Never join two bases visible in one front frame or separate members
    of an ordered row. Require both fragments to pick the same isolated
    side peak with at least one tight match. Also admit repeated side
    landmarks invisible to the forward camera, e.g. inside a hairpin.
    """
    modes = _consensus(samples, low)
    qa = dict(merged=[], recovered=[], withheld=[])
    groups = {i: c["_votes"].copy() for i, c in enumerate(cones)}
    positions = xy.copy()
    if not modes:
        return list(groups.values()), qa
    match = cKDTree([p.xy for p in modes])
    d, idx = match.query(xy, k=2)
    exposures = [_front_exposures(c) for c in cones]
    raw = cKDTree([s.xy for s in samples])
    for k, p in enumerate(modes):
        members = np.flatnonzero((idx[:, 0] == k) & (d[:, 0] < 1.60) & (d[:, 1] > d[:, 0] + 0.35))
        members = sorted(members, key=lambda i: d[i, 0])
        if not members or d[members[0], 0] > 0.55:
            continue
        i = members[0]
        for j in members[1:]:
            if any("row" in cones[k] or cones[k]["evidence"].get("label") for k in (i, j)):
                continue
            if exposures[i] & exposures[j]:
                continue
            if np.linalg.norm(xy[i] - xy[j]) > 1.60:
                continue
            groups[i].extend(groups.pop(j))
            exposures[i].update(exposures[j])
            qa["merged"].append([xy[i].round(2).tolist(), xy[j].round(2).tolist()])
        positions[i] = p.xy

    # A distant front fragment next to a line of uprights can be a
    # split track of its first member. Withhold only if several passes
    # go right beside that spot, two cameras observe the neighbouring
    # row, and no side base at all supports the fragment.
    row_tree = cKDTree(xy[[i for i, c in enumerate(cones) if "row" in c]])
    for i in list(groups):
        if (
            not cones[i]["evidence"].get("label")
            and abs(cones[i]["d_m"]) < 3.0
            and min(t["min_range_m"] for t in groups[i]) > 13.0
            and row_tree.query(xy[i])[0] < 4.0
            and d[i, 0] < 4.0
            and not raw.query_ball_point(xy[i], 1.2)
        ):
            qa["withheld"].append(xy[i].round(2).tolist())
            del groups[i]
    result = [[dict(v, registered_xy=positions[i]) for v in group] for i, group in groups.items()]
    known = cKDTree(positions[list(groups)])
    run_count = len({s.rid for s in samples})
    for p in modes:
        if known.query(p.xy)[0] < 1.8 or len(p.hits) < 12:
            continue
        if len({s.rid for s in p.hits}) < max(3, 0.45 * run_count):
            continue
        result.append(list(_vote(p)))
        qa["recovered"].append(p.xy.round(2).tolist())
    return result, qa


def assign_registered(samples, cones):
    """One unambiguous base per camera and exposure, including reverse passes."""
    if not samples or not cones:
        return
    tree = cKDTree([(c["x"], c["y"]) for c in cones])
    distance, index = tree.query([s.xy for s in samples], k=2)
    used = set()
    for i in np.argsort(distance[:, 0], kind="stable"):
        s = samples[i]
        det = s.detection
        det.pop("cone_id", None)
        a, b = distance[i]
        if a > 0.92 or b - a < 0.18:
            continue
        cid = cones[index[i, 0]]["id"]
        key = s.rid, s.camera, det["sample_idx"], cid
        if key in used:
            continue
        det["cone_id"] = cid
        used.add(key)
