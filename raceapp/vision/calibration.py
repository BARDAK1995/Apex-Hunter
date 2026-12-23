"""Camera models, Model 3 HW4 priors, and automatic self-calibration for raceapp.vision."""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import cv2
import numpy as np
from scipy.optimize import least_squares


# 2024 Tesla Model 3 RWD Highland dimensions (metres, body frame origin = longitudinal midpoint)
MODEL3_SPECS: dict[str, Any] = {
    "vehicle": "2024 Tesla Model 3 RWD",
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
    "roll_center_m": 0.42,  # assumed effective pivot for camera lever arm and suspension visual
    "cone_base_half_m": 0.175,
    "cone_height_m": .465,
    "cameras": {
        "front": {"x_m": 0.35, "y_m": 0.0, "z_m": 1.28, "hfov_deg": 48.5, "yaw_deg": 0.0, "pitch_deg": -0.5},
        "left_pillar": {"x_m": -.13, "y_m": -.79, "z_m": 1.26},
        "right_pillar": {"x_m": -.13, "y_m": .79, "z_m": 1.26},
        "left_repeater": {"x_m": .94, "y_m": -.92, "z_m": .78},
        "right_repeater": {"x_m": .94, "y_m": .92, "z_m": .78},
        "back": {"x_m": -2.32, "y_m": 0.0, "z_m": 0.95, "hfov_deg": 140.0, "yaw_deg": 180.0, "pitch_deg": float(np.rad2deg(-.58))},
    },
}

def level_ray(mount, u, v, roll, pitch):
    """Unit ray (forward, right, down) from a mounted fisheye in the level car frame."""
    f, yaw, tilt, bank, k = (mount[key] for key in ("focal_px", "yaw_deg", "pitch_deg", "bank_deg", "k"))
    width, height = mount["image_size_px"]
    yaw, tilt, bank = np.deg2rad([yaw, tilt, bank])
    x, y = (u - 0.5 * width) / f, (v - 0.5 * height) / f
    r = np.hypot(x, y)
    angle = r * (1.0 + k * r * r)
    s = np.sin(angle) / np.maximum(r, 1.0e-9)
    right, down, z = x * s, y * s, np.cos(angle)
    right, down = right * np.cos(bank) - down * np.sin(bank), right * np.sin(bank) + down * np.cos(bank)
    fwd, down = z * np.cos(tilt) + down * np.sin(tilt), down * np.cos(tilt) - z * np.sin(tilt)
    fwd, right = fwd * np.cos(yaw) - right * np.sin(yaw), fwd * np.sin(yaw) + right * np.cos(yaw)
    return level_mount(fwd, right, down, roll, pitch)


def level_mount(fwd, right, down, roll, pitch):
    """Rotate a camera ray or lever arm about the vehicle’s suspension axes."""
    right, down = right * np.cos(roll) - down * np.sin(roll), down * np.cos(roll) + right * np.sin(roll)
    return fwd * np.cos(pitch) + down * np.sin(pitch), right, down * np.cos(pitch) - fwd * np.sin(pitch)


# HW4 front ray model. Pixel radius r is in image widths. Calibrated from
# on-course rotational flow and ground expansion, not manufacturer intrinsics.
FRONT_LENS = {"focal_widths": 1.29, "undistort": (.26, .12)}

# HW4 equidistant fisheye rear lens calibration (1448x938 native), verified at two venues
BACK_LENS_DEFAULT: dict[str, Any] = {
    "camera": "back",
    "projection": "equidistant",
    "image_size_px": [1448, 938],
    "center_px": [724.0, 469.0],
    "focal_length_px": 459.027379,
    "rectified_horizontal_fov_deg": 120.0,
    "source": "HW4 Model 3 verified equidistant model (two venues, <0.56 px error)",
}

# Canonical aspect ratio of Tesla HW4 dashcam streams (2896/1876 = 1448/938 = 1.54371)
HW4_ASPECT = 2896.0 / 1876.0


@dataclass
class FrontGroundModel:
    """Ground ray in metres, forward/right from the car centre.

    Tilt in radians. Roll is positive right-down, pitch positive nose-up.
    Mount angles include the fixed error between camera and vehicle axes.
    """
    height_m: float = MODEL3_SPECS["cameras"]["front"]["z_m"]
    pitch_rad: float = -.0174
    bank_rad: float = .024
    yaw_rad: float = 0.
    x_cam_m: float = MODEL3_SPECS["cameras"]["front"]["x_m"]
    method: str = "hw4_prior"

    def frame(self, roll, pitch):
        # The centre of the lens moves with the sprung body. No decorative
        # exaggeration belongs here or in the clearances.
        lever = self.height_m - MODEL3_SPECS["roll_center_m"]
        z = lever*np.cos(roll)
        x = self.x_cam_m*np.cos(pitch)-z*np.sin(pitch)
        y = lever*np.sin(roll)
        h = MODEL3_SPECS["roll_center_m"] + z*np.cos(pitch)+self.x_cam_m*np.sin(pitch)
        return x,y,h

    def ground(self, u, v, roll=0., pitch=0.):
        x,y = u-.5,(v-.5)/HW4_ASPECT
        scale = ray_scale(x*x+y*y)
        bank, tilt = self.bank_rad-roll,self.pitch_rad+pitch
        right = (x*np.cos(bank)+y*np.sin(bank))*scale
        down = (y*np.cos(bank)-x*np.sin(bank))*scale
        fwd = np.cos(tilt)+down*np.sin(tilt)
        vertical = down*np.cos(tilt)-np.sin(tilt)
        cx,cy,height = self.frame(roll,pitch)
        depth = height/np.maximum(.001,vertical)
        c,s = np.cos(self.yaw_rad),np.sin(self.yaw_rad)
        return cx+depth*(c*fwd-s*right),cy+depth*(s*fwd+c*right),depth*scale/HW4_ASPECT

    def project_body_to_image(self, xb, yb, roll=0., pitch=0.):
        """Inverse projection to normalised source coordinates, including lens distortion."""
        cx,cy,height = self.frame(roll,pitch)
        c,s = np.cos(self.yaw_rad),np.sin(self.yaw_rad)
        fwd = (xb-cx)*c+(yb-cy)*s
        right = (yb-cy)*c-(xb-cx)*s
        bank,tilt = self.bank_rad-roll,self.pitch_rad+pitch
        down = height*np.cos(tilt)+fwd*np.sin(tilt)
        depth = fwd*np.cos(tilt)-height*np.sin(tilt)
        x = (right*np.cos(bank)-down*np.sin(bank))/np.maximum(depth,.01)
        y = (right*np.sin(bank)+down*np.cos(bank))/np.maximum(depth,.01)
        u, v = self.ray_to_image(x, y)
        return u, v, depth>0.

    @staticmethod
    def ray_to_image(x, y):
        """Distort rectilinear right/down slopes into normalized HW4 front pixels."""
        r2 = x*x+y*y
        scale = FRONT_LENS["focal_widths"]
        for _ in range(10):
            scale = 1./ray_scale(r2*scale*scale)
        return .5+x*scale, .5+y*scale*HW4_ASPECT

    def to_dict(self):
        return dict(method=self.method,**FRONT_LENS,**{k:round(float(v),7)
                    for k,v in vars(self).items() if k!="method"})


def ray_scale(radius_squared):
    k1,k2 = FRONT_LENS["undistort"]
    return (1.+radius_squared*(k1+k2*radius_squared))/FRONT_LENS["focal_widths"]


# Single field profile for this car in mirrored (right-looking) coordinates.
# CrazyTaxiway paired passes, disjoint runs for validation. Near-field only.
SIDE_PROFILE = {
    "image_size_px": (724, 469),
    "focal_px": 503.842233,
    "k": .086290429,
    # yaw, pitch and bank in degrees, then silhouette foot offset in box heights
    "mounts": {
        "left_pillar": (71.3398946, -4.8928844, .11795, .122),
        "right_pillar": (70.6939549, -4.9026518, -1.09073, .121),
        "left_repeater": (141.015598, -3.3466724, .58793, .080),
        "right_repeater": (140.475047, -3.4363222, -.72887, .060),
    },
}


def side_mount(camera):
    yaw, pitch, bank, _ = SIDE_PROFILE["mounts"][camera]
    return dict(image_size_px=SIDE_PROFILE["image_size_px"], focal_px=SIDE_PROFILE["focal_px"],
                yaw_deg=yaw, pitch_deg=pitch, bank_deg=bank, k=SIDE_PROFILE["k"])


def side_origin(camera, roll, pitch):
    """Lever arm in the mirrored frame. Pass mirrored roll, as for level_ray."""
    pose = MODEL3_SPECS["cameras"][camera]
    pivot = MODEL3_SPECS["roll_center_m"]
    x, y, down = level_mount(pose["x_m"], abs(pose["y_m"]), pivot - pose["z_m"], roll, pitch)
    return x, y, pivot - down


@dataclass
class SideGroundModel:
    camera: str
    foot_fraction: float
    calibrated: bool = False
    median_err_m: float | None = None
    prior_err_m: float | None = None
    train_pairs: int = 0
    heldout_pairs: int = 0

    @property
    def side(self):
        return self.camera.split("_")[0]

    def project(self, u, v, height, roll, pitch):
        """Intersect the foot with the pavement and measure the tip at the same range."""
        sign = -1 if self.side == "left" else 1
        mount = side_mount(self.camera)
        w, h = mount["image_size_px"]
        x0, y0, z0 = side_origin(self.camera, sign * roll, pitch)
        col = (.5 + sign * (u - .5)) * w
        a, b, c = level_ray(mount, col, (v - self.foot_fraction * height) * h, sign * roll, pitch)
        depth = z0 / np.maximum(.001, c)
        at, bt, ct = level_ray(mount, col, (v - height) * h, sign * roll, pitch)
        rise = z0 - ct * depth * np.hypot(a, b) / np.maximum(.001, np.hypot(at, bt))
        return x0 + a * depth, sign * (y0 + b * depth), rise

    def to_dict(self):
        m = side_mount(self.camera)
        return dict(camera=self.camera, side=self.side, method="attitude_corrected_rays",
                    lens=dict(focal_widths=m["focal_px"]/m["image_size_px"][0],
                              yaw_abs_deg=m["yaw_deg"], pitch_deg=m["pitch_deg"],
                              bank_mirrored_deg=m["bank_deg"], k3=m["k"], foot_fraction=self.foot_fraction),
                    calibrated=self.calibrated, train_pairs=self.train_pairs, heldout_pairs=self.heldout_pairs,
                    median_err_m=self.median_err_m, prior_err_m=self.prior_err_m)


def build_nominal_side_model(camera: str) -> SideGroundModel:
    return SideGroundModel(camera, SIDE_PROFILE["mounts"][camera][-1])


_REPEATER_EDGE = {
    "right_repeater": (.041,.042,.043,.053,.063,.079),
    "left_repeater":  (.052,.052,.054,.061,.073,.089),
}
_REPEATER_ROWS = (.36,.52,.626,.735,.836,.96)


def is_car_body_pixel(camera, un, vn):
    """Single scalar/array exclusion mask for detection and base validation."""
    if camera in _REPEATER_EDGE:
        margin = np.interp(vn,_REPEATER_ROWS,_REPEATER_EDGE[camera])
        edge = un if camera.startswith("left") else 1.-un
        return (edge<margin)|(vn<.36)|(vn>.96)
    if camera in ("left_pillar","right_pillar"):
        side = 1.-un if camera.startswith("left") else un
        return ((vn>.78)&(side<.28-(1.-vn)*.65))|(vn<.36)|(vn>.985)
    if camera=="front":
        return (vn>.875)|(vn<.30)
    if camera=="back":
        return (vn>.82)|(vn<.22)
    return np.zeros_like(un,dtype=bool)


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
    h = traj["heading_rad"] + traj.get("sideslip_rad",0.)
    v = np.maximum(0.0, traj["speed_mps"])
    gap = traj["is_gap_after"]
    fwd = np.column_stack([np.sin(h), np.cos(h)])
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


def front_tracks(samples, model):
    """Associate upright bases in local odometry, one observation per image.

    Use the same rays for fitting and mapping. A track ends at a packet gap,
    and a change in the number of visible neighbours cannot merge base IDs.
    """
    from scipy.optimize import linear_sum_assignment
    active,done = [],[]
    for frame in samples:
        t = frame["t_s"]
        keep = []
        for tr in active:
            if t-tr[-1]["t_s"]<=.4 and tr[-1]["seg_id"]==frame["seg_id"]:
                keep.append(tr)
            else:
                done.append(tr)
        active = keep
        boxes = [b for b in frame["boxes"] if not b.get("is_pointer") and .012<=b["un"]<=.988]
        if not boxes:
            continue
        u,v,ht = np.array([(b["un"],b["vn"],b["hn"]) for b in boxes]).T
        roll,pitch = frame["roll_rad"],frame["pitch_rad"]
        x,y,scale = model.ground(u,v,roll,pitch)
        height = scale*ht
        cx,cy,_ = model.frame(roll,pitch)
        ray = np.arctan2(y-cy,x-cx)
        # The base of a lying pointer sometimes segments as a second
        # vertical blob. The ground-ray scale separates these low fragments
        # from upright and tall timing markers even when their boxes touch.
        valid = (x>=2.4)&(x<=37.)&(height>=.68*MODEL3_SPECS["cone_height_m"])&(height<=1.05)
        obs = []
        for i in np.flatnonzero(valid):
            delta = frame["fwd"]*x[i]+frame["right"]*y[i]
            ox,oy = frame["odom"]+delta
            wx,wy = frame["world"]+delta
            b = boxes[i]
            obs.append(dict(b,t_s=t,sample_idx=frame["sample_idx"],
                  sample_t_s=frame["sample_t_s"],dt_to_sample=frame["dt_to_sample"],
                  dpsi_to_sample=frame["dpsi_to_sample"],speed_mps=frame["speed_mps"],
                  pts_s=frame["pts_s"],relpath=frame["relpath"],seg_id=frame["seg_id"],
                  heading_rad=frame["heading_rad"],roll_rad=roll,pitch_rad=pitch,
                  fwd=frame["fwd"],right=frame["right"],odom=frame["odom"],
                  x_b=x[i],y_b=y[i],ray_rad=ray[i],range_m=math.hypot(x[i],y[i]),
                  ox=ox,oy=oy,wx=wx,wy=wy))
        if not obs:
            continue
        taken = set()
        if active:
            last = [tr[-1] for tr in active]
            dx = np.array([[o["ox"],o["oy"]] for o in last])[:,None,:]-np.array([[o["ox"],o["oy"]] for o in obs])
            ranges = np.array([o["range_m"] for o in last])[:,None]
            longitudinal = dx@frame["fwd"]
            transverse = dx@frame["right"]
            # Depth is much noisier than image bearing. Gate on these separately,
            # allowing perspective range errors along the original sight line.
            off = np.array([o["y_b"]/o["x_b"] for o in obs])
            cost = np.hypot(longitudinal/(.50+.0035*ranges**2),
                            (transverse-off*longitudinal)/(.28+.011*ranges))
            for i,j in zip(*linear_sum_assignment(np.where(cost<1.,cost,1.e4))):
                if cost[i,j]<1.:
                    active[i].append(obs[j])
                    taken.add(j)
        active.extend([o] for j,o in enumerate(obs) if j not in taken)
    return done+active


def _track_for_calibration(samples, model):
    good = []
    for tr in front_tracks(samples,model):
        tr = [o for o in tr if o["x_b"]<23.]
        if len(tr)<4 or tr[-1]["t_s"]-tr[0]["t_s"]<.28:
            continue
        if np.linalg.norm(tr[-1]["odom"]-tr[0]["odom"])>=3. and np.ptp([o["vn"] for o in tr])>=.032:
            good.append(tr)
    return good


def _stationary_fit(tracks, prior):
    lengths = np.array(list(map(len,tracks)))
    starts = np.r_[0,np.cumsum(lengths)[:-1]]
    observations = [o for tr in tracks for o in tr]
    def vec(key):
        return np.array([o[key] for o in observations])
    fwd,right,base = vec("fwd"),vec("right"),vec("odom")
    u,v,roll,pitch = map(vec,("un","vn","roll_rad","pitch_rad"))
    sx = .08+.0016*vec("x_b")**2
    sy = .045+.004*vec("x_b")
    w = 1./sx[:,None]**2
    total = np.add.reduceat(w,starts)
    p0 = np.array([prior.height_m,prior.pitch_rad,prior.bank_rad,prior.yaw_rad])
    tolerance = np.array([.04,.006,.007,.005])
    def residual(z):
        model = FrontGroundModel(*(p0+tolerance*z))
        xb,yb,_ = model.ground(u,v,roll,pitch)
        xy = base+fwd*xb[:,None]+right*yb[:,None]
        means = np.add.reduceat(xy*w,starts,axis=0)/total
        delta = xy-np.repeat(means,lengths,axis=0)
        return np.r_[np.sum(delta*fwd,axis=1)/sx,np.sum(delta*right,axis=1)/sy,z]
    result = least_squares(residual,np.zeros(4),bounds=(-3.,3.),loss="soft_l1",max_nfev=40)
    if not result.success:
        return prior
    return FrontGroundModel(*(p0+tolerance*result.x),method="tilt_corrected_ground_rays")


def _track_drift_m(tr,model,mirror_lateral=False,car_only=False):
    pts = np.array([o["odom"] for o in tr])
    if not car_only:
        xb,yb,_ = model.ground(*(np.array([o[key] for o in tr])
                                 for key in ("un","vn","roll_rad","pitch_rad")))
        pts += np.array([o["fwd"] for o in tr])*xb[:,None]
        pts += np.array([o["right"] for o in tr])*yb[:,None]*(-1 if mirror_lateral else 1)
    return float(np.linalg.norm(pts-np.median(pts,axis=0),axis=1).max())


def calibrate_front_camera(
    run_samples: dict[str, list[dict[str, Any]]],
    foe_prior: tuple[float, float, int] | None = None,
) -> tuple[FrontGroundModel, dict[str, Any]]:
    """Refine only camera mounting parameters using near, stationary tracks.

    Keep alternating runs completely out of the fit. Evaluate both models
    on the exact same frozen tracks. The focus of expansion is reported as
    a diagnostic, since it shifts with lateral velocity.
    """
    prior = FrontGroundModel()
    ids = sorted(run_samples)
    train_ids,val_ids = ids[::2],ids[1::2]
    train_tracks = [tr for rid in train_ids for tr in _track_for_calibration(run_samples[rid],prior)]
    eval_tracks = [tr for rid in val_ids for tr in _track_for_calibration(run_samples[rid],prior)]
    model = _stationary_fit(train_tracks,prior) if len(train_tracks)>=12 else prior
    held_drifts = [_track_drift_m(tr, model) for tr in eval_tracks]
    mirrored = [_track_drift_m(tr, model, mirror_lateral=True) for tr in eval_tracks]
    car_only = [_track_drift_m(tr, model, car_only=True) for tr in eval_tracks]

    qa = {
        "status": "calibrated" if model is not prior else "prior_only",
        "prior_drift_median_m": round(float(np.median([_track_drift_m(tr,prior) for tr in eval_tracks])),3) if eval_tracks else None,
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


def _side_samples(by_run, trajectories):
    blocks = []
    records = []
    for n,(rid,dets) in enumerate(sorted(by_run.items())):
        if not dets or rid not in trajectories:
            continue
        z = trajectories[rid]
        t = z["t_s"]
        dt = np.array([d["t_s"] for d in dets])
        k = np.clip(np.searchsorted(t,dt),0,len(t)-1)
        k -= abs(t[k]-dt)>abs(t[np.maximum(0,k-1)]-dt)
        # Side sightings constrain only actual matched exposures.
        for d,i in zip(dets,k):
            d["sample_idx"] = int(i)
        odom,_,seg = _build_local_odometry(z)
        uv = np.array([(d["un"],d["vn"],d["hn"],d["wn"]) for d in dets])
        blocks.append(np.column_stack([uv,z["roll_rad"][k],z["pitch_rad"][k],
            z["heading_rad"][k],odom[k],dt,t[k],z["speed_mps"][k],np.full(len(k),n),seg[k]]))
        records.extend(dets)
    return np.vstack(blocks).T if blocks else None,records


def _side_pairs(model, q):
    """Frozen same-run correspondences from short, no-gap odometry arcs."""
    from scipy.spatial import cKDTree
    u,v,h,w,r,p,hd,e,n,time,sample,speed,run,seg = q
    x,y,rise = model.project(u,v,h,r,p)
    valid = ((rise>.37)&(rise<.65)&(np.abs(x)<10.5)&(np.abs(y)<7.5)&(v<.91)&
             (u>.05)&(u<.95)&(w/h*HW4_ASPECT<.73)&(w/h*HW4_ASPECT>.27)&
             (h>.029)&(speed>8.)&(abs(time-sample)<.005))
    pts = np.column_stack([e+x*np.sin(hd)+y*np.cos(hd),
                           n+x*np.cos(hd)-y*np.sin(hd),2*run,2*seg,time])
    idx = np.flatnonzero(valid)
    a,b = cKDTree(pts[idx]).query_pairs(.9,output_type="ndarray").T
    i,j = idx[a],idx[b]
    keep = (abs(time[i]-time[j])<.48)&(abs(time[i]-time[j])>.04)
    return i[keep],j[keep]


def _track_split(q, i, j):
    """Keep all pairs sharing a detection together, even in single-run events."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components

    count = q.shape[1]
    graph = coo_matrix((np.ones(len(i)), (i, j)), shape=(count, count))
    labels = connected_components(graph, directed=False)[1][i]
    train = np.zeros(len(i), dtype=bool)
    for run in np.unique(q[12, i]):
        subset = q[12, i] == run
        tracks = np.unique(labels[subset])
        train[subset] = np.isin(labels[subset], tracks[::2])
    return train


def _fit_side(prior, q):
    """Adapt only the detected silhouette offset. Never retune the lens on event gates."""
    i, j = _side_pairs(prior, q)
    train = _track_split(q, i, j)
    prior.train_pairs = int(train.sum())
    prior.heldout_pairs = int((~train).sum())
    if not prior.heldout_pairs:
        return prior
    unique, ix = np.unique(np.r_[i, j], return_inverse=True)
    i, j = ix.reshape(2, -1)
    u, v, h, _, r, p, hd, e, n = q[:9, unique]
    s, c = np.sin(hd), np.cos(hd)
    training_ids = np.unique(np.r_[i[train], j[train]])

    def residual(foot):
        model = SideGroundModel(prior.camera, foot)
        x, y, rise = model.project(u, v, h, r, p)
        world = np.column_stack([e + x*s + y*c, n + x*c - y*s])
        return world[i] - world[j], rise

    def score(foot):
        delta, _ = residual(foot)
        return float(np.median(np.linalg.norm(delta[~train], axis=1)))

    def cost(z):
        delta, rise = residual(prior.foot_fraction + .022 * z[0])
        return np.r_[delta[train].ravel() / .12,
                     (rise[training_ids] - MODEL3_SPECS["cone_height_m"]) / .05,
                     np.tile(z, max(8, prior.train_pairs // 16))]

    before = score(prior.foot_fraction)
    prior.prior_err_m = prior.median_err_m = round(before, 6)
    if prior.train_pairs >= 30:
        result = least_squares(cost, [0.], loss="cauchy", bounds=(-2., 2.), max_nfev=24)
        if result.success:
            candidate = prior.foot_fraction + .022 * result.x[0]
            after = score(candidate)
            if after < before:
                prior.foot_fraction = float(candidate)
                prior.median_err_m = round(after, 6)
                prior.calibrated = True
    return prior


def calibrate_side_cameras(side_detections, trajectories):
    """Calibrate once and annotate matched measurements for mapping and clearances."""
    models = {}
    for cam,by_run in side_detections.items():
        q,dets = _side_samples(by_run,trajectories)
        model = build_nominal_side_model(cam)
        if q is not None:
            model = _fit_side(model,q)
            u,v,h,w,r,p = q[:6]
            x,y,rise = model.project(u,v,h,r,p)
            ratio = w/h*HW4_ASPECT
            valid = ((rise>.34)&(rise<.59)&(abs(x)<9.5)&(abs(y)<10.)&(v<.94)&
                     (u>.028)&(u<.972)&(ratio<.83)&(ratio>.20)&(h>.021)&
                     (q[11]>7.)&(abs(q[9]-q[10])<.005))
            short = ((rise>.13)&(rise<.33)&(abs(x)<8.)&(abs(y)<12.)&(v<.94)&
                     (u>.03)&(u<.97)&(h>.014)&(q[11]>7.)&(abs(q[9]-q[10])<.005))
            for k in np.flatnonzero(valid):
                if not dets[k].get("is_pointer"):
                    dets[k]["body"] = float(x[k]),float(y[k])
                    dets[k]["rise_m"] = float(rise[k])
            for k in np.flatnonzero(short):
                dets[k]["low_body"] = float(x[k]),float(y[k])
        models[cam] = model
    return models
