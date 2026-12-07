"""Camera models, Model 3 HW4 priors, and automatic self-calibration for raceapp.vision."""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Callable

import cv2
import numpy as np
from scipy.optimize import least_squares


# 2024 Tesla Model 3 Long Range Highland dimensions (metres, body frame origin = longitudinal midpoint)
MODEL3_SPECS: dict[str, Any] = {
    "vehicle": "2024 Tesla Model 3 Long Range",
    "length_m": 4.720,
    "half_length_m": 2.360,
    "body_width_m": 1.849,
    "half_body_width_m": 0.9245,
    "mirror_width_m": 2.089,
    "half_mirror_width_m": 1.0445,
    "mirror_x_range_m": (0.45, 0.85),
    "wheelbase_m": 2.875,
    "front_overhang_m": 0.854,
    "rear_overhang_m": 0.991,
    "cone_base_half_m": 0.175,
    "cameras": {
        "front": {"x_m": 0.35, "y_m": 0.0, "z_m": 1.28, "hfov_deg": 48.5, "yaw_deg": 0.0, "pitch_deg": -0.5},
        "left_pillar": {"x_m": 0.05, "y_m": -0.76, "z_m": 1.25, "hfov_deg": 78.0, "yaw_deg": -68.0, "pitch_deg": -10.0},
        "right_pillar": {"x_m": 0.05, "y_m": 0.76, "z_m": 1.25, "hfov_deg": 78.0, "yaw_deg": 68.0, "pitch_deg": -10.0},
        "left_repeater": {"x_m": 0.95, "y_m": -0.92, "z_m": 0.84, "hfov_deg": 68.0, "yaw_deg": -155.0, "pitch_deg": -4.0},
        "right_repeater": {"x_m": 0.95, "y_m": 0.92, "z_m": 0.84, "hfov_deg": 68.0, "yaw_deg": 155.0, "pitch_deg": -4.0},
        "back": {"x_m": -2.32, "y_m": 0.0, "z_m": 0.95, "hfov_deg": 140.0, "yaw_deg": 180.0, "pitch_deg": -14.0},
    },
}

# HW4 equidistant fisheye rear lens calibration, verified on two events (1448x938 native)
BACK_LENS_DEFAULT: dict[str, Any] = {
    "camera": "back",
    "projection": "equidistant",
    "image_size_px": [1448, 938],
    "center_px": [724.0, 469.0],
    "focal_length_px": 459.027379,
    "rectified_horizontal_fov_deg": 120.0,
    "source": "HW4 Model 3 verified equidistant model (two events <0.56 px error)",
}

# Canonical aspect ratio of Tesla HW4 dashcam streams (2896/1876 = 1448/938 = 1.54371)
HW4_ASPECT = 2896.0 / 1876.0


@dataclass
class FrontGroundModel:
    """Resolution-independent flat-ground camera projection with dynamic pitch/roll compensation.

    Image coordinates are normalized: un = u / W in [0, 1], vn = v / H in [0, 1].
    Body coordinates: +x forward from vehicle longitudinal midpoint, +y right.
    """

    u0_n: float = 0.500
    vh0_n: float = 0.491
    depth_n: float = 2.36
    lateral_n: float = 1.98
    k_pitch: float = 0.0
    k_roll: float = 0.0
    x_cam_m: float = 0.35
    method: str = "hw4_prior"

    @property
    def cam_height_eff_m(self) -> float:
        return self.lateral_n / HW4_ASPECT

    def horizon_v(self, un: float | np.ndarray, lat_g: float = 0.0, lon_g: float = 0.0) -> float | np.ndarray:
        return self.vh0_n + self.k_pitch * lon_g + self.k_roll * lat_g * (un - self.u0_n)

    def project_to_body(
        self,
        un: float,
        vn: float,
        lat_g: float = 0.0,
        lon_g: float = 0.0,
        min_dv: float = 0.032,
        max_dv: float = 0.46,
    ) -> tuple[float, float] | None:
        dv = float(vn - self.horizon_v(un, lat_g, lon_g))
        if not (min_dv < dv < max_dv):
            return None
        x_b = self.x_cam_m + self.depth_n / dv
        y_b = self.lateral_n * (un - self.u0_n) / dv
        return x_b, y_b

    def project_to_body_vec(
        self,
        un: np.ndarray,
        vn: np.ndarray,
        lat_g: np.ndarray | float = 0.0,
        lon_g: np.ndarray | float = 0.0,
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        dv = vn - self.horizon_v(un, lat_g, lon_g)
        valid = (dv > 0.032) & (dv < 0.46)
        safe_dv = np.where(valid, dv, 1.0)
        x_b = self.x_cam_m + self.depth_n / safe_dv
        y_b = self.lateral_n * (un - self.u0_n) / safe_dv
        return x_b, y_b, valid

    def project_body_to_image(
        self,
        x_b: float,
        y_b: float,
        lat_g: float = 0.0,
        lon_g: float = 0.0,
    ) -> tuple[float, float] | None:
        fwd = x_b - self.x_cam_m
        if fwd <= 0.5:
            return None
        dv = self.depth_n / fwd
        un = self.u0_n + (y_b * dv) / self.lateral_n
        vn = float(self.horizon_v(un, lat_g, lon_g)) + dv
        if not (-0.05 <= un <= 1.05 and 0.0 <= vn <= 1.05):
            return None
        return float(un), float(vn)

    def est_height_m(self, h_n: float, un: float, vn: float, lat_g: float = 0.0, lon_g: float = 0.0) -> float:
        dv = float(vn - self.horizon_v(un, lat_g, lon_g))
        if dv <= 0.015:
            return 0.0
        return float((h_n / dv) * self.cam_height_eff_m)

    def to_dict(self) -> dict[str, Any]:
        return {
            "u0_n": round(float(self.u0_n), 5),
            "vh0_n": round(float(self.vh0_n), 5),
            "depth_n": round(float(self.depth_n), 4),
            "lateral_n": round(float(self.lateral_n), 4),
            "k_pitch": round(float(self.k_pitch), 5),
            "k_roll": round(float(self.k_roll), 5),
            "x_cam_m": round(float(self.x_cam_m), 3),
            "cam_height_eff_m": round(float(self.cam_height_eff_m), 3),
            "method": self.method,
        }


@dataclass
class SideGroundModel:
    """Planar ground homography mapping normalized side-camera pixels (un, vn) to body (x_b, y_b)."""

    camera: str
    side: str  # "left" or "right"
    H_img_to_body: np.ndarray  # 3x3 homography: [un, vn, 1]^T -> [x_b, y_b, 1]^T
    calibrated: bool = False
    method: str = "hw4_nominal_prior"
    inliers: int = 0
    total_pairs: int = 0
    median_err_m: float | None = None

    def project_to_body(self, un: float, vn: float) -> tuple[float, float] | None:
        H = self.H_img_to_body
        w = float(H[2, 0] * un + H[2, 1] * vn + H[2, 2])
        if abs(w) < 1e-8:
            return None
        inv_w = 1.0 / w
        x_b = float(H[0, 0] * un + H[0, 1] * vn + H[0, 2]) * inv_w
        y_b = float(H[1, 0] * un + H[1, 1] * vn + H[1, 2]) * inv_w
        # Strict physical ground bounds for side cameras
        if self.side == "left" and not (-12.0 <= y_b <= -0.70):
            return None
        if self.side == "right" and not (0.70 <= y_b <= 12.0):
            return None
        if "repeater" in self.camera and not (-14.0 <= x_b <= 2.5):
            return None
        if "pillar" in self.camera and not (-3.5 <= x_b <= 14.0):
            return None
        return x_b, y_b

    def to_dict(self) -> dict[str, Any]:
        return {
            "camera": self.camera,
            "side": self.side,
            "calibrated": bool(self.calibrated),
            "method": self.method,
            "inliers": int(self.inliers),
            "total_pairs": int(self.total_pairs),
            "median_err_m": None if self.median_err_m is None else round(float(self.median_err_m), 3),
            "H_img_to_body": [[round(float(v), 6) for v in row] for row in self.H_img_to_body],
        }


def build_nominal_side_model(camera: str) -> SideGroundModel:
    """Analytical pinhole-to-ground homography from Model 3 HW4 nominal mounting geometry."""
    spec = MODEL3_SPECS["cameras"][camera]
    side = "left" if camera.startswith("left") else "right"
    x_c, y_c, z_c = float(spec["x_m"]), float(spec["y_m"]), float(spec["z_m"])
    yaw = math.radians(float(spec["yaw_deg"]))  # 0=forward (+x), +CW right (+y)
    pitch = math.radians(float(spec["pitch_deg"]))  # negative = looking downward
    hfov = math.radians(float(spec["hfov_deg"]))

    # Normalized image intrinsics (un in [0,1], vn in [0,1])
    fx = 0.5 / math.tan(hfov / 2.0)
    fy = fx * HW4_ASPECT
    cx, cy = 0.5, 0.5
    K = np.array([[fx, 0.0, cx], [0.0, fy, cy], [0.0, 0.0, 1.0]], dtype=float)

    # Camera axes expressed in vehicle body frame (+x fwd, +y right, +z up)
    # Camera forward (Z_cam), camera right (X_cam), camera down (Y_cam)
    fwd = np.array([math.cos(pitch) * math.cos(yaw), math.cos(pitch) * math.sin(yaw), math.sin(pitch)])
    right = np.array([-math.sin(yaw), math.cos(yaw), 0.0])
    down = np.cross(fwd, right)
    # Ensure down points toward -z_body (ground)
    if down[2] > 0:
        down = -down
        right = np.cross(down, fwd)
    R_cam_from_body = np.vstack([right, down, fwd])  # rows are X_cam, Y_cam, Z_cam in body coords
    t_body = np.array([x_c, y_c, z_c])

    # Ground plane is z_body = 0: P_cam = R * ([x_b, y_b, 0]^T - t_body)
    H_body_to_img = K @ np.column_stack([R_cam_from_body[:, 0], R_cam_from_body[:, 1], -R_cam_from_body @ t_body])
    H_img_to_body = np.linalg.inv(H_body_to_img)
    H_img_to_body /= H_img_to_body[2, 2]
    return SideGroundModel(
        camera=camera,
        side=side,
        H_img_to_body=H_img_to_body,
        calibrated=False,
        method="hw4_nominal_prior",
    )


def is_car_body_pixel(camera: str, un: float, vn: float) -> bool:
    """Return True if normalized image point falls on the Tesla's own visible body panel / vignette."""
    if camera == "front":
        return vn > 0.875 or vn < 0.30
    if camera == "left_repeater":
        # Left door / rear quarter panel occupies left edge widening toward bottom-left
        body_u = 0.08 + max(0.0, vn - 0.35) * 0.36
        return un < body_u or vn < 0.36 or vn > 0.96
    if camera == "right_repeater":
        body_u = 0.92 - max(0.0, vn - 0.35) * 0.36
        return un > body_u or vn < 0.36 or vn > 0.96
    if camera == "left_pillar":
        # Bottom-right corner shows mirror/fender housing + dark B-pillar vignette
        if vn > 0.78 and un > 0.72 + (1.0 - vn) * 0.65:
            return True
        return vn < 0.36 or vn > 0.985
    if camera == "right_pillar":
        # Bottom-left corner shows mirror/fender housing + dark B-pillar vignette
        if vn > 0.78 and un < 0.28 - (1.0 - vn) * 0.65:
            return True
        return vn < 0.36 or vn > 0.985
    if camera == "back":
        return vn > 0.82 or vn < 0.22
    return False


def estimate_front_foe(frame_pairs: list[tuple[np.ndarray, np.ndarray]]) -> tuple[float, float, int] | None:
    """Estimate zero-load optical center / horizon (u0_n, vh0_n) from straight-driving optical flow.

    Estimates FOE independently per frame pair (rejecting any residual yaw/turning frames)
    and returns the median (u0_n, vh0_n, total_inliers) across clean straight pairs.
    """
    if not frame_pairs:
        return None
    h, w = frame_pairs[0][0].shape[:2]

    lk_opts = dict(
        winSize=(21, 21),
        maxLevel=3,
        criteria=(cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 20, 0.02),
    )

    pair_foes: list[tuple[float, float, int]] = []
    for g0, g1 in frame_pairs[:16]:
        y1, y2 = int(0.46 * h), int(0.84 * h)
        x1, x2 = int(0.06 * w), int(0.94 * w)
        roi = g0[y1:y2, x1:x2]
        pts = cv2.goodFeaturesToTrack(roi, maxCorners=140, qualityLevel=0.015, minDistance=14, blockSize=5)
        if pts is None or len(pts) < 14:
            continue
        p0 = pts[:, 0, :] + np.array([x1, y1], dtype=np.float32)
        p1, st1, _ = cv2.calcOpticalFlowPyrLK(g0, g1, p0, None, **lk_opts)
        pb, st2, _ = cv2.calcOpticalFlowPyrLK(g1, g0, p1, None, **lk_opts)
        ok = (st1.ravel() == 1) & (st2.ravel() == 1) & (np.linalg.norm(pb - p0, axis=1) < 0.9)
        if ok.sum() < 12:
            continue
        P = p0[ok].astype(float)
        D = (p1[ok] - p0[ok]).astype(float)
        mag = np.linalg.norm(D, axis=1)
        use = (mag > 1.8) & (mag < 0.14 * w) & (D[:, 1] > 0.25)
        if use.sum() < 10:
            continue
        P = P[use]
        D = D[use]
        mag = mag[use]
        N = np.column_stack([-D[:, 1] / mag, D[:, 0] / mag])
        rhs = np.sum(N * P, axis=1)

        foe = np.array([0.5 * w, 0.49 * h], dtype=float)
        ok_fit = True
        for _ in range(8):
            resid = np.abs(N @ foe - rhs)
            expanding = np.sum((P - foe) * D, axis=1) > 0
            weights = np.where(expanding, 1.0 / np.maximum(2.5, resid), 0.0)
            if np.count_nonzero(weights > 0) < 10:
                ok_fit = False
                break
            W_sqrt = np.sqrt(weights)
            sol, _, _, _ = np.linalg.lstsq(N * W_sqrt[:, None], rhs * W_sqrt, rcond=None)
            foe = sol
        if not ok_fit:
            continue
        inliers = int(np.sum((np.abs(N @ foe - rhs) < 8.0) & (np.sum((P - foe) * D, axis=1) > 0)))
        u0_n = float(foe[0] / w)
        vh0_n = float(foe[1] / h)
        if inliers >= 10 and inliers >= 0.55 * len(P) and 0.42 <= u0_n <= 0.58 and 0.42 <= vh0_n <= 0.56:
            pair_foes.append((u0_n, vh0_n, inliers))

    if not pair_foes:
        return None
    u0_med = float(np.median([x[0] for x in pair_foes]))
    vh0_med = float(np.median([x[1] for x in pair_foes]))
    tot_in = int(sum(x[2] for x in pair_foes))
    if not (0.44 <= u0_med <= 0.56 and 0.42 <= vh0_med <= 0.56):
        return None
    return u0_med, vh0_med, tot_in


def _build_local_odometry(traj: dict[str, np.ndarray]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Build smooth continuous local odometry (x_odom, y_odom) per sample without GPS jumps."""
    t = traj["t_s"]
    h = traj["heading_rad"]
    v = np.maximum(0.0, traj["speed_mps"])
    gap = traj["is_gap_after"]
    fwd = np.column_stack([np.sin(h), np.cos(h)])
    right = np.column_stack([np.cos(h), -np.sin(h)])
    odom = np.zeros((len(t), 2), dtype=float)
    seg_id = np.zeros(len(t), dtype=np.int32)
    cur_seg = 0
    for i in range(1, len(t)):
        dt = t[i] - t[i - 1]
        if gap[i - 1] or not (0.0 < dt < 0.25):
            cur_seg += 1
            odom[i] = odom[i - 1]
        else:
            vel0 = fwd[i - 1] * v[i - 1]
            vel1 = fwd[i] * v[i]
            odom[i] = odom[i - 1] + 0.5 * (vel0 + vel1) * dt
        seg_id[i] = cur_seg
    return odom, fwd, seg_id


def _track_for_calibration(
    samples: list[dict[str, Any]],
    model: FrontGroundModel,
) -> list[list[dict[str, Any]]]:
    """Track stationary front cone candidates in local odometry frame for calibration."""
    active: list[list[dict[str, Any]]] = []
    done: list[list[dict[str, Any]]] = []

    for s in samples:
        t = s["t_s"]
        seg = s["seg_id"]
        keep = []
        for tr in active:
            if t - tr[-1]["t_s"] <= 0.35 and tr[-1]["seg_id"] == seg:
                keep.append(tr)
            else:
                done.append(tr)
        active = keep

        fwd = s["fwd"]
        right = s["right"]
        odom = s["odom"]
        fx, fy = float(fwd[0]), float(fwd[1])
        rx, ry = float(right[0]), float(right[1])
        ox0, oy0 = float(odom[0]), float(odom[1])
        lat_g = s["lat_g"]
        lon_g = s["lon_g"]
        obs = []
        for b in s["boxes"]:
            if b.get("is_pointer"):
                continue
            un, vn, hn = b["un"], b["vn"], b["hn"]
            if not (0.02 < un < 0.98):
                continue
            proj = model.project_to_body(un, vn, lat_g=lat_g, lon_g=lon_g, min_dv=0.085, max_dv=0.42)
            if proj is None:
                continue
            x_b, y_b = proj
            if not (3.0 <= x_b <= 24.0 and abs(y_b) <= 15.0):
                continue
            h_est = model.est_height_m(hn, un, vn, lat_g=lat_g, lon_g=lon_g)
            if not (0.20 <= h_est <= 1.05):
                continue
            px = ox0 + fx * x_b + rx * y_b
            py = oy0 + fy * x_b + ry * y_b
            obs.append(
                {
                    "t_s": t,
                    "seg_id": seg,
                    "fwd": fwd,
                    "right": right,
                    "odom": odom,
                    "lat_g": lat_g,
                    "lon_g": lon_g,
                    "un": un,
                    "vn": vn,
                    "hn": hn,
                    "ox": px,
                    "oy": py,
                }
            )

        choices = []
        for i, tr in enumerate(active):
            last = tr[-1]
            lx, ly = last["ox"], last["oy"]
            for j, o in enumerate(obs):
                dx = lx - o["ox"]
                dy = ly - o["oy"]
                if abs(dx) < 1.65 and abs(dy) < 1.65:
                    dist = math.hypot(dx, dy)
                    if dist < 1.65:
                        choices.append((dist, i, j))
        used_tr, used_obs = set(), set()
        for _, i, j in sorted(choices):
            if i not in used_tr and j not in used_obs:
                active[i].append(obs[j])
                used_tr.add(i)
                used_obs.add(j)
        for j, o in enumerate(obs):
            if j not in used_obs:
                active.append([o])

    all_tracks = done + active
    good = []
    for tr in all_tracks:
        if len(tr) < 4:
            continue
        if tr[-1]["t_s"] - tr[0]["t_s"] < 0.28:
            continue
        o0 = tr[0]["odom"]
        o1 = tr[-1]["odom"]
        travel = math.hypot(float(o1[0] - o0[0]), float(o1[1] - o0[1]))
        vns = [o["vn"] for o in tr]
        if travel >= 3.0 and (max(vns) - min(vns)) >= 0.032:
            good.append(tr)
    return good


def _track_drift_m(tr: list[dict[str, Any]], model: FrontGroundModel, mirror_lateral: bool = False, car_only: bool = False) -> float:
    pts = []
    for o in tr:
        if car_only:
            pts.append(o["odom"])
            continue
        dv = float(o["vn"] - model.horizon_v(o["un"], o["lat_g"], o["lon_g"]))
        if dv <= 0.02:
            return 9.9
        x_b = model.x_cam_m + model.depth_n / dv
        y_b = model.lateral_n * (o["un"] - model.u0_n) / dv
        if mirror_lateral:
            y_b = -y_b
        pts.append(o["odom"] + o["fwd"] * x_b + o["right"] * y_b)
    arr = np.asarray(pts)
    med = np.median(arr, axis=0)
    return float(np.linalg.norm(arr - med, axis=1).max())


def calibrate_front_camera(
    run_samples: dict[str, list[dict[str, Any]]],
    foe_prior: tuple[float, float, int] | None = None,
) -> tuple[FrontGroundModel, dict[str, Any]]:
    """Self-calibrate front ground-plane projection + dynamic pitch/roll from stationary cone tracks.

    Works with N >= 1 runs; gracefully regularizes toward Model 3 HW4 priors when tracks are scarce.
    """
    prior = FrontGroundModel()
    if foe_prior is not None:
        prior.u0_n = float(np.clip(foe_prior[0], 0.455, 0.545))
        prior.vh0_n = float(np.clip(foe_prior[1], 0.435, 0.540))

    run_ids = sorted(run_samples.keys())
    if not run_ids:
        return prior, {"status": "prior_only", "train_tracks": 0, "heldout_tracks": 0}

    # Split runs for honest held-out validation when >= 2 runs exist
    if len(run_ids) >= 2:
        train_ids = run_ids[::2]
        val_ids = [r for r in run_ids if r not in train_ids]
    else:
        train_ids = run_ids
        val_ids = []

    model = FrontGroundModel(
        u0_n=prior.u0_n,
        vh0_n=prior.vh0_n,
        depth_n=prior.depth_n,
        lateral_n=prior.lateral_n,
        x_cam_m=prior.x_cam_m,
        method="hw4_prior",
    )

    train_tracks: list[list[dict[str, Any]]] = []
    for _em in range(2):
        train_tracks = [tr for rid in train_ids for tr in _track_for_calibration(run_samples[rid], model)]
        if len(train_tracks) < 6:
            # If half-split had too few tracks, pool all runs before giving up
            if val_ids:
                train_tracks = [tr for rid in run_ids for tr in _track_for_calibration(run_samples[rid], model)]
                val_ids = []
            if len(train_tracks) < 5:
                return model, {
                    "status": "prior_fallback",
                    "train_tracks": len(train_tracks),
                    "heldout_tracks": 0,
                    "foe_uv": None if foe_prior is None else [round(foe_prior[0], 4), round(foe_prior[1], 4)],
                }

        # Pre-pack train_tracks ONCE per EM iteration for fast vectorized 23-grid IRLS
        seg_lens = np.array([len(tr) for tr in train_tracks], dtype=np.int32)
        seg_starts = np.empty(len(train_tracks), dtype=np.int32)
        seg_starts[0] = 0
        if len(train_tracks) > 1:
            np.cumsum(seg_lens[:-1], out=seg_starts[1:])
        flat_obs = [o for tr in train_tracks for o in tr]
        tr_vn = np.array([o["vn"] for o in flat_obs], dtype=float)
        tr_du = np.array([o["un"] - model.u0_n for o in flat_obs], dtype=float)
        tr_fwd = np.array([o["fwd"] for o in flat_obs], dtype=float)
        tr_rgt = np.array([o["right"] for o in flat_obs], dtype=float)
        tr_base = np.array([o["odom"] for o in flat_obs], dtype=float) + tr_fwd * model.x_cam_m
        tr_min_vn = np.minimum.reduceat(tr_vn, seg_starts)
        # Centered -z target per track (independent of vh!)
        base_means = np.add.reduceat(tr_base, seg_starts, axis=0) / seg_lens[:, None]
        b_centered_all = np.repeat(base_means, seg_lens, axis=0) - tr_base

        # Stage 1: Grid-search vh0_n + IRLS for (depth_n, lateral_n) with Model 3 physical height regularization
        lo_vh = max(0.450, prior.vh0_n - 0.040)
        hi_vh = min(0.535, prior.vh0_n + 0.040)
        best_score = float("inf")
        best_params = (model.vh0_n, model.depth_n, model.lateral_n)

        # Gentle regularization toward HW4 nominal depth/lateral breaks (vh0, depth) collinearity
        reg_w = 0.65
        reg_diag = np.array([[reg_w * reg_w, 0.0], [0.0, reg_w * reg_w]], dtype=float)
        reg_rhs = np.array([prior.depth_n, prior.lateral_n], dtype=float) * (reg_w * reg_w)

        for vh in np.linspace(lo_vh, hi_vh, 23):
            valid_tr = tr_min_vn > (vh + 0.03)
            if not np.any(valid_tr):
                continue
            if np.all(valid_tr):
                vn_v = tr_vn
                du_v = tr_du
                fwd_v = tr_fwd
                rgt_v = tr_rgt
                b_v = b_centered_all.ravel()
                sub_lens = seg_lens
                sub_starts = seg_starts
            else:
                pt_mask = np.repeat(valid_tr, seg_lens)
                vn_v = tr_vn[pt_mask]
                du_v = tr_du[pt_mask]
                fwd_v = tr_fwd[pt_mask]
                rgt_v = tr_rgt[pt_mask]
                b_v = b_centered_all[pt_mask].ravel()
                sub_lens = seg_lens[valid_tr]
                sub_starts = np.empty(len(sub_lens), dtype=np.int32)
                sub_starts[0] = 0
                if len(sub_lens) > 1:
                    np.cumsum(sub_lens[:-1], out=sub_starts[1:])

            inv_dv = 1.0 / (vn_v - vh)
            a0 = fwd_v * inv_dv[:, None]
            a1 = rgt_v * (du_v * inv_dv)[:, None]
            a0_m = np.add.reduceat(a0, sub_starts, axis=0) / sub_lens[:, None]
            a1_m = np.add.reduceat(a1, sub_starts, axis=0) / sub_lens[:, None]
            A0 = (a0 - np.repeat(a0_m, sub_lens, axis=0)).ravel()
            A1 = (a1 - np.repeat(a1_m, sub_lens, axis=0)).ravel()

            w2 = np.ones(len(b_v), dtype=float)
            co = np.array([prior.depth_n, prior.lateral_n], dtype=float)
            for _ in range(5):
                g00 = float(np.dot(w2 * A0, A0)) + reg_diag[0, 0]
                g01 = float(np.dot(w2 * A0, A1))
                g11 = float(np.dot(w2 * A1, A1)) + reg_diag[1, 1]
                r0 = float(np.dot(w2 * A0, b_v)) + reg_rhs[0]
                r1 = float(np.dot(w2 * A1, b_v)) + reg_rhs[1]
                det = g00 * g11 - g01 * g01
                if det <= 1e-12:
                    break
                co[0] = (g11 * r0 - g01 * r1) / det
                co[1] = (g00 * r1 - g01 * r0) / det
                err = A0 * co[0] + A1 * co[1] - b_v
                w2 = np.minimum(1.0, 0.22 / np.maximum(1e-6, np.abs(err)))
            h_eff = co[1] / HW4_ASPECT
            if 1.75 < co[0] < 3.10 and 1.65 < co[1] < 2.50 and 1.08 < h_eff < 1.52:
                ratio = co[1] / co[0]
                if 0.72 < ratio < 1.00:
                    data_err = np.abs(A0 * co[0] + A1 * co[1] - b_v)
                    # Mild physical prior penalty on H_cam deviation from Model 3 windshield height (1.28 m)
                    height_pen = 0.12 * abs(h_eff - 1.28)
                    score = float(np.mean(np.minimum(data_err, 1.2))) + height_pen
                    if score < best_score:
                        best_score = score
                        best_params = (float(vh), float(co[0]), float(co[1]))

        model.vh0_n, model.depth_n, model.lateral_n = best_params
        model.method = "within_track_irls"

    # Stage 2: Jointly refine (vh0_n, depth_n, lateral_n, k_pitch, k_roll) with soft_l1 if enough tracks
    if len(train_tracks) >= 14:
        # Filter out extreme outlier tracks before nonlinear refinement
        clean_tracks = [tr for tr in train_tracks if _track_drift_m(tr, model) < 1.8]
        if len(clean_tracks) >= 12:
            # Pre-pack ALL clean_tracks into contiguous flat arrays for zero-loop vectorized residuals
            c_lens = np.array([len(tr) for tr in clean_tracks], dtype=np.int32)
            c_starts = np.empty(len(clean_tracks), dtype=np.int32)
            c_starts[0] = 0
            if len(clean_tracks) > 1:
                np.cumsum(c_lens[:-1], out=c_starts[1:])
            flat_c = [o for tr in clean_tracks for o in tr]
            c_du = np.array([o["un"] - model.u0_n for o in flat_c], dtype=float)
            c_vn = np.array([o["vn"] for o in flat_c], dtype=float)
            c_lg_du = np.array([o["lat_g"] * (o["un"] - model.u0_n) for o in flat_c], dtype=float)
            c_ag = np.array([o["lon_g"] for o in flat_c], dtype=float)
            c_fwd = np.array([o["fwd"] for o in flat_c], dtype=float)
            c_rgt = np.array([o["right"] for o in flat_c], dtype=float)
            c_base = np.array([o["odom"] for o in flat_c], dtype=float) + c_fwd * model.x_cam_m
            c_inv_lens = (1.0 / c_lens)[:, None]
            res_buf = np.empty(len(flat_c) * 2 + 2, dtype=float)

            base_drifts = np.median([_track_drift_m(tr, model) for tr in clean_tracks])
            x0 = np.array([model.vh0_n, model.depth_n, model.lateral_n, 0.0, 0.0], dtype=float)
            lb = np.array([max(0.42, model.vh0_n - 0.03), 1.45, 1.15, -0.045, -0.12], dtype=float)
            ub = np.array([min(0.55, model.vh0_n + 0.03), 3.90, 3.30, 0.045, 0.12], dtype=float)

            def residuals(p: np.ndarray) -> np.ndarray:
                vh0, dep, lat, kp, kr = p
                dv = np.maximum(c_vn - (vh0 + kp * c_ag + kr * c_lg_du), 0.025)
                inv_dv = 1.0 / dv
                pts = c_base + c_fwd * (dep * inv_dv)[:, None] + c_rgt * (lat * c_du * inv_dv)[:, None]
                centers = np.add.reduceat(pts, c_starts, axis=0) * c_inv_lens
                diff = pts - np.repeat(centers, c_lens, axis=0)
                res_buf[:-2] = diff.ravel()
                res_buf[-2] = kp * 2.0
                res_buf[-1] = kr * 1.0
                return res_buf.copy()

            try:
                res = least_squares(residuals, x0, bounds=(lb, ub), loss="soft_l1", f_scale=0.25, max_nfev=60)
                if res.success:
                    cand = FrontGroundModel(
                        u0_n=model.u0_n,
                        vh0_n=float(res.x[0]),
                        depth_n=float(res.x[1]),
                        lateral_n=float(res.x[2]),
                        k_pitch=float(res.x[3]),
                        k_roll=float(res.x[4]),
                        x_cam_m=model.x_cam_m,
                        method="within_track_dynamic_irls",
                    )
                    cand_drifts = np.median([_track_drift_m(tr, cand) for tr in clean_tracks])
                    if cand_drifts <= base_drifts * 1.01:
                        model = cand
            except Exception:
                pass

    # Evaluate QA on held-out runs (or train runs if N==1)
    eval_ids = val_ids if val_ids else train_ids
    eval_tracks = [tr for rid in eval_ids for tr in _track_for_calibration(run_samples[rid], model)]
    held_drifts = [_track_drift_m(tr, model) for tr in eval_tracks]
    mirrored = [_track_drift_m(tr, model, mirror_lateral=True) for tr in eval_tracks]
    car_only = [_track_drift_m(tr, model, car_only=True) for tr in eval_tracks]

    qa = {
        "status": "calibrated",
        "train_runs": train_ids,
        "val_runs": val_ids,
        "train_tracks": len(train_tracks),
        "heldout_tracks": len(eval_tracks),
        "heldout_drift_median_m": round(float(np.median(held_drifts)), 3) if held_drifts else None,
        "mirrored_drift_median_m": round(float(np.median(mirrored)), 3) if mirrored else None,
        "car_only_drift_median_m": round(float(np.median(car_only)), 3) if car_only else None,
        "foe_uv": None if foe_prior is None else [round(foe_prior[0], 4), round(foe_prior[1], 4)],
        "foe_inliers": 0 if foe_prior is None else int(foe_prior[2]),
    }
    return model, qa


def calibrate_side_cameras(
    front_world_tracks: dict[str, list[dict[str, Any]]],
    side_detections: dict[str, dict[str, list[dict[str, Any]]]],
    trajectories: dict[str, dict[str, np.ndarray]],
) -> dict[str, SideGroundModel]:
    """Self-calibrate available side cameras (repeaters & pillars) via front-to-side cone handoff.

    front_world_tracks: {run_id: [{x, y, t_first, t_last, min_range_m, n, drift_m}, ...]}
    side_detections: {camera: {run_id: [{t_s, un, vn, wn, hn, relpath, pts_s}, ...]}}
    trajectories: {run_id: npz dict with t_s, east_m, north_m, heading_rad}
    """
    models: dict[str, SideGroundModel] = {}

    for camera, by_run in side_detections.items():
        nominal = build_nominal_side_model(camera)
        side = nominal.side
        is_repeater = "repeater" in camera
        src_pts = []
        dst_pts = []

        for run_id, dets in by_run.items():
            ftracks = front_world_tracks.get(run_id, [])
            traj = trajectories.get(run_id)
            if not ftracks or traj is None or not dets:
                continue
            # Keep only crisp, low-drift front tracks reaching close range
            good_ft = [
                ft for ft in ftracks
                if ft["n"] >= 3 and ft["min_range_m"] <= 16.0 and ft["drift_m"] <= 0.95
            ]
            if not good_ft:
                continue
            t_arr = traj["t_s"]
            e_arr = traj["east_m"]
            n_arr = traj["north_m"]
            h_arr = traj["heading_rad"]
            t_min, t_max = float(t_arr[0]), float(t_arr[-1])

            # Vectorize pose interpolation across all side detections in this run
            valid_dets = [d for d in dets if t_min <= d["t_s"] <= t_max]
            if not valid_dets:
                continue
            t_dets = np.array([d["t_s"] for d in valid_dets], dtype=float)
            ce_all = np.interp(t_dets, t_arr, e_arr)
            cn_all = np.interp(t_dets, t_arr, n_arr)
            ch_all = np.interp(t_dets, t_arr, h_arr)
            sin_all = np.sin(ch_all)
            cos_all = np.cos(ch_all)

            # Pre-extract compact tuples for tight inner handoff loop
            ft_tuples = [(float(ft["t_last"]), float(ft["x"]), float(ft["y"])) for ft in good_ft]

            for idx_d, det in enumerate(valid_dets):
                if det["vn"] < 0.44:
                    continue
                t = float(t_dets[idx_d])
                ce = float(ce_all[idx_d])
                cn = float(cn_all[idx_d])
                sh = float(sin_all[idx_d])
                ch_c = float(cos_all[idx_d])

                # Nominal body projection of this side detection to gate candidate handoffs
                nom_xy = nominal.project_to_body(det["un"], det["vn"])

                best_match = None
                best_dist = 999.0
                for ft_tlast, ft_x, ft_y in ft_tuples:
                    # Must have been seen in front shortly before passing side camera!
                    dt_after = t - ft_tlast
                    if not (-0.25 <= dt_after <= 2.2):
                        continue
                    rx = ft_x - ce
                    ry = ft_y - cn
                    x_b = rx * sh + ry * ch_c
                    y_b = rx * ch_c - ry * sh
                    if side == "left":
                        if not (-8.5 <= y_b <= -0.85):
                            continue
                    else:
                        if not (0.85 <= y_b <= 8.5):
                            continue
                    if is_repeater:
                        if not (-10.0 <= x_b <= 1.8):
                            continue
                    else:
                        if not (-2.0 <= x_b <= 9.5):
                            continue
                    if nom_xy is not None:
                        d = math.hypot(x_b - nom_xy[0], y_b - nom_xy[1])
                        if d < 3.0 and d < best_dist:
                            best_dist = d
                            best_match = (x_b, y_b)
                    else:
                        d = math.hypot(x_b, y_b)
                        if d < best_dist:
                            best_dist = d
                            best_match = (x_b, y_b)

                if best_match is not None:
                    src_pts.append([det["un"], det["vn"]])
                    dst_pts.append([best_match[0], best_match[1]])

        nominal.total_pairs = len(src_pts)
        if len(src_pts) >= 8:
            src_all = np.asarray(src_pts, dtype=np.float64)
            dst_all = np.asarray(dst_pts, dtype=np.float64)
            # Deterministic RANSAC with high iteration budget; retry on closer below-horizon subset if needed
            subsets = [(src_all, dst_all, 0.65)]
            close_mask = src_all[:, 1] >= 0.56
            if int(close_mask.sum()) >= 12:
                subsets.append((src_all[close_mask], dst_all[close_mask], 0.55))

            cal_ok = None
            for src, dst, r_thresh in subsets:
                cv2.setRNGSeed(42)
                H, mask = cv2.findHomography(
                    src, dst, cv2.RANSAC, ransacReprojThreshold=r_thresh, maxIters=8000, confidence=0.999
                )
                if H is None or mask is None:
                    continue
                inlier_mask = mask.ravel().astype(bool)
                n_in = int(inlier_mask.sum())
                if n_in < 6:
                    continue
                s_in = np.column_stack([src[inlier_mask], np.ones(n_in)])
                pred_h = (H @ s_in.T).T
                valid_z = np.abs(pred_h[:, 2]) > 1e-6
                if not valid_z.all():
                    continue
                pred = pred_h[:, :2] / pred_h[:, 2:3]
                errs = np.linalg.norm(pred - dst[inlier_mask], axis=1)
                med_err = float(np.median(errs))
                cand = SideGroundModel(
                    camera=camera,
                    side=side,
                    H_img_to_body=H / H[2, 2],
                    calibrated=True,
                    method="front_handoff_homography",
                    inliers=n_in,
                    total_pairs=len(src_pts),
                    median_err_m=med_err,
                )
                # Strict 3x3 road-ROI sanity: no projective singularity, monotonic closer-at-bottom in both
                # longitudinal depth (x_b) and Euclidean range, and physically consistent side
                grid_u = [0.35, 0.55, 0.75] if side == "left" else [0.25, 0.45, 0.65]
                grid_v = [0.60, 0.72, 0.84]
                denoms = [
                    float(cand.H_img_to_body[2, 0] * u + cand.H_img_to_body[2, 1] * v + cand.H_img_to_body[2, 2])
                    for u in grid_u
                    for v in grid_v
                ]
                same_sign = all(d > 1e-4 for d in denoms) or all(d < -1e-4 for d in denoms)
                p_far = cand.project_to_body(grid_u[1], 0.60)
                p_mid = cand.project_to_body(grid_u[1], 0.72)
                p_near = cand.project_to_body(grid_u[1], 0.84)
                if p_far is None or p_mid is None or p_near is None:
                    continue
                # Rearward repeaters look toward -x (closer at bottom => x_near > x_mid > x_far);
                # forward pillars look toward +x (closer at bottom => x_near < x_mid < x_far).
                depth_mono = (
                    (p_near[0] > p_mid[0] + 0.15 and p_mid[0] > p_far[0] + 0.25)
                    if is_repeater
                    else (p_near[0] < p_mid[0] - 0.15 and p_mid[0] < p_far[0] - 0.25)
                )
                monotonic = (
                    depth_mono
                    and abs(p_near[1]) < abs(p_far[1]) + 0.45
                    and math.hypot(*p_near) < math.hypot(*p_far)
                )
                if same_sign and monotonic and med_err < 0.48:
                    cal_ok = cand
                    break

            if cal_ok is not None:
                models[camera] = cal_ok
                continue

        models[camera] = nominal

    return models
