"""Associate static landmarks while keeping adjacent, simultaneous detections distinct."""

from __future__ import annotations

import numpy as np
from scipy.spatial import cKDTree


def register(tracks, stations, grid, anchors=None):
    """Smooth each pass's registration error against *all* other runs.

    Use symmetric match weights: several close candidates cannot give a run
    several votes. Recompute at decreasing scale so dense rows stop pulling
    adjacent markers towards their midpoint. This only seeds association.
    """
    xy = np.array([(t["x"], t["y"]) for t in tracks])
    ids, rid = np.unique([t["run_id"] for t in tracks], return_inverse=True)
    if len(ids) < 2:
        return xy, {}
    st = np.asarray(stations)
    n = len(tracks)
    quality = np.array([min(1.0, t["weight"] / 7.0) for t in tracks])
    direction = np.array([t["heading_rad"] for t in tracks])
    pointer = np.array([t["pointer_dir_rad"] for t in tracks], float)
    i, j = cKDTree(xy).query_pairs(6.0, output_type="ndarray").T
    same_pass = (
        (rid[i] != rid[j]) & (abs(st[i] - st[j]) < 15.0) & (np.cos(direction[i] - direction[j]) > 0.25)
    )
    i, j = i[same_pass], j[same_pass]
    if not len(i):
        return xy, {}
    compat = np.where(np.cos(pointer[i] - pointer[j]) < 0.0, 0.15, 1.0)
    pairs = np.r_[i * len(ids) + rid[j], j * len(ids) + rid[i]]
    groups = [np.flatnonzero(rid == r) for r in range(len(ids))]
    kernels = [np.exp(-0.5 * ((grid[:, None] - st[g]) / 23.0) ** 2) for g in groups]
    fields = np.zeros((len(groups), len(grid), 2))
    aligned = xy.copy()
    influence = np.zeros_like(fields[:, :, :1])
    for k, (rid_key, g) in enumerate(zip(ids, groups)):
        for station, offset in (anchors or {}).get(str(rid_key), []):
            proximity = np.exp(-0.5 * ((grid[:, None] - station) / 29.0) ** 2)
            fields[k] += proximity * offset
            influence[k] += proximity * len(ids) * 5.0
        for axis in (0, 1):
            aligned[g, axis] += np.interp(st[g], grid, fields[k, :, axis])
    target = fields.copy()
    for radius in (1.6, 1.15, 0.82, 0.60, 0.46, 0.38, 0.34):
        residual = aligned[j] - aligned[i]
        score = compat * np.exp(-0.5 * np.sum(residual**2, axis=1) / radius**2)
        mass = np.bincount(pairs, np.tile(score, 2))[pairs].reshape(2, -1)
        wt = score * quality[i] * quality[j] / (0.17 + mass.max(axis=0))
        num = np.zeros((n, 2))
        np.add.at(num, i, wt[:, None] * residual)
        np.add.at(num, j, -wt[:, None] * residual)
        den = np.bincount(np.r_[i, j], np.tile(wt, 2), minlength=n)
        for k, (g, kernel) in enumerate(zip(groups, kernels)):
            delta = kernel @ num[g] + influence[k] * (target[k] - fields[k])
            fields[k] += 0.94 * delta / ((1.2 + kernel @ den[g])[:, None] + influence[k])
            for dim in (0, 1):
                aligned[g, dim] = xy[g, dim] + np.interp(st[g], grid, fields[k, :, dim])
    shifts = {str(r): dict(s_m=grid, de_m=f[:, 0], dn_m=f[:, 1]) for r, f in zip(ids, fields)}
    return aligned, shifts


def group_tracks(tracks, xy, stations, loop=None):
    """Bound the full cluster diameter. A frame cannot see one marker twice."""
    from scipy.cluster.hierarchy import fcluster, linkage
    from scipy.spatial.distance import pdist

    st = np.asarray(stations)
    directions = np.array([t["heading_rad"] for t in tracks])
    if len(xy) < 2:
        return [[0]] if len(xy) else []
    cost = pdist(xy)
    rid = np.unique([t["run_id"] for t in tracks], return_inverse=True)[1]
    i, j = cKDTree(xy).query_pairs(1.65, output_type="ndarray").T
    bad = (abs(st[i] - st[j]) > 14.0) | (np.cos(directions[i] - directions[j]) < 0.15)
    if loop is not None:
        shared = (
            loop[i] & loop[j] & (abs(st[i] - st[j]) > 45.0) & (np.cos(directions[i] - directions[j]) < -0.30)
        )
        bad &= ~shared
    seen = [{o["sample_idx"] for o in t["obs_points"]} for t in tracks]
    for k in np.flatnonzero(rid[i] == rid[j]):
        bad[k] |= bool(seen[i[k]] & seen[j[k]])
    z = i * len(xy) - i * (i + 1) // 2 + j - i - 1
    cost[z[bad]] = 1.0e4
    labels = fcluster(linkage(cost, method="complete"), t=1.65, criterion="distance")
    return [np.flatnonzero(labels == i) for i in range(1, 1 + labels.max())]


def _loop_offsets(tracks, xy, stations, groups, grid):
    """Find repeated, oppositely traversed sections without station labels.

    Match strong direction markers by their *world* side. Require a sequence
    travelling in reverse order with locally consistent displacement. Two
    nearby parallel lanes or a single coincident pair are insufficient.
    """
    anchors = []
    for g in groups:
        votes = [tracks[i] for i in g]
        pointers = [t["pointer_dir_rad"] for t in votes if t["has_pointer"]]
        if (
            len({t["run_id"] for t in votes}) < 3
            or len(pointers) < 0.55 * len(g)
            or np.median([t["min_range_m"] for t in votes]) > 12.0
        ):
            continue
        heading = np.angle(np.mean(np.exp(1j * np.array([t["heading_rad"] for t in votes]))))
        ptr = np.mean(np.exp(1j * np.array(pointers)))
        if abs(ptr) > 0.72:
            anchors.append((np.median(stations[g]), *np.median(xy[g], axis=0), heading, np.angle(ptr)))
    if len(anchors) < 6:
        return None
    st, x, y, h, p = np.asarray(sorted(anchors)).T
    loc = np.column_stack([x, y])
    i, j = cKDTree(loc).query_pairs(6.5, output_type="ndarray").T
    ok = (st[j] - st[i] > 45.0) & (np.cos(h[i] - h[j]) < -0.62) & (np.cos(p[i] - p[j]) > 0.55)
    i, j = i[ok], j[ok]
    if len(i) < 3:
        return None
    delta = loc[j] - loc[i]
    # A one-to-one loop closure requires two independently spaced neighbours.
    ds = st[i, None] - st[i]
    dr = st[j, None] - st[j]
    dist = np.linalg.norm(delta[:, None, :] - delta[None, :, :], axis=2)
    consistent = (ds * dr < 0) & (abs(ds) > 9.0) & (abs(ds) < 110.0) & (abs(ds + dr) < 8.0)
    consistent &= dist < 0.90 + 0.010 * abs(ds)
    matched = np.zeros_like(st, dtype=bool)
    keep = []
    # Neighbouring wall cones may all have similar headings. Prefer the
    # candidate that also agrees with the displacement of the whole chain.
    agreement = (consistent / (1.0 + dist**2)).sum(axis=1)
    for k in np.argsort(-agreement, kind="stable"):
        if matched[i[k]] or matched[j[k]]:
            continue
        if consistent[k].sum() >= 2 and np.max(abs(ds[k, consistent[k]])) >= 23.0:
            matched[[i[k], j[k]]] = True
            keep.append(k)
    if len(keep) < 3:
        return None
    pairs = np.r_[st[i[keep]], st[j[keep]]]
    shift = np.vstack([delta[keep], -delta[keep]]) * 0.5
    separation = abs(grid[:, None] - pairs)
    w = np.exp(-0.5 * (separation / 24.0) ** 2)
    # Continue the measured displacement across sparse stretches as long as
    # consecutive matches remain geometrically plausible. The correction
    # decays to zero away from either approach to the shared pavement.
    taper = np.clip((138.0 - separation.min(axis=1)) / 40.0, 0.0, 1.0)
    predicted = (w @ shift) / np.maximum(1.0e-12, w.sum(axis=1))[:, None]
    return predicted * taper[:, None], taper > 0.98, len(keep)


def associate(tracks, stations, grid, anchors=None):
    stations = np.asarray(stations)
    aligned, shifts = register(tracks, stations, grid, anchors)
    groups = group_tracks(tracks, aligned, stations)
    loop = _loop_offsets(tracks, aligned, stations, groups, grid)
    if loop is not None:
        offsets, near, matched = loop
        for axis, key in enumerate(("de_m", "dn_m")):
            aligned[:, axis] += np.interp(stations, grid, offsets[:, axis])
            for field in shifts.values():
                field[key] += offsets[:, axis]
        groups = group_tracks(tracks, aligned, stations, np.interp(stations, grid, near) > 0.5)
    out = []
    for g in groups:
        members = []
        for i in sorted(g, key=lambda k: -tracks[k]["weight"]):
            members.append(
                dict(tracks[i], x=float(aligned[i, 0]), y=float(aligned[i, 1]), station=stations[i])
            )
        out.append(members)
    return out, shifts, 0 if loop is None else matched
