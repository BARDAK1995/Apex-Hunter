"""Integrity checks at stage boundaries. All recorded paths are event-relative."""

from __future__ import annotations

import hashlib
import json
import tempfile
from contextlib import contextmanager
from pathlib import Path

# Change when rays, camera clocks, pose estimates or cone associations change.
OBSERVATION_VERSION = 3


def file_digest(path: Path) -> str:
    with path.open("rb") as stream:
        digest = hashlib.sha256()
        for block in iter(lambda: stream.read(2**20), b""):
            digest.update(block)
    return digest.hexdigest()


@contextmanager
def staged_file(target: Path):
    """A closed, uniquely named sibling suitable for FFmpeg or atomic replace.

    Renaming out of a private temporary directory on Windows can leave
    published media readable only by the rendering account.
    """
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".pending_", suffix=target.suffix,
                                     delete=False) as handle:
        pending = Path(handle.name)
    try:
        yield pending
    finally:
        pending.unlink(missing_ok=True)


def fingerprint(data) -> str:
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def observation_key(out: Path, manifest: dict) -> str:
    """Bind pixels to their source clips. A gate edit can crop the same frames.

    Keep labels, file roots, gate coordinates and elapsed times out. The fast
    solve still has to match every ray by timestamp *and* exposure counter.
    """
    index = json.loads((out / "telemetry_index.json").read_bytes())
    signatures = {
        c["relpath"]: [c[k] for k in ("size", "mtime_ns", "seq_start", "seq_end")] for c in index["clips"]
    }
    runs = {}
    for run in manifest["runs"]:
        if run["activity_type"] not in ("race", "partial"):
            continue
        clips = []
        for c in run["clips"]:
            files = {run["primary_camera"]: c["relpath"], **c["files"]}
            clips.append(
                [c["stamp"], c["cam_offsets_s"], {cam: [p, signatures[p]] for cam, p in files.items() if p}]
            )
        runs[run["run_id"]] = [run["primary_camera"], clips]
    configs = out.parents[1] / "configs"
    measures = {}
    for name in ("rear-lens.json", "timing_sightings.json", "landmark_sightings.json"):
        path = configs / name
        if path.is_file():
            measures[name] = file_digest(path)
    from raceapp.vision.calibration import MODEL3_SPECS, SIDE_PROFILE
    return fingerprint([OBSERVATION_VERSION, runs, measures, SIDE_PROFILE, MODEL3_SPECS])


def verify_observations(out: Path, manifest: dict, observations: dict) -> None:
    """Never attach cached rays to a different pass or another map."""
    message = "Camera evidence is missing or out of date. Run full processing to rebuild it."
    if observations.get("input_key") != observation_key(out, manifest):
        raise ValueError(message)
    active = {r["run_id"] for r in manifest["runs"] if r["activity_type"] in ("race", "partial")}
    if set(observations.get("sources", {})) != active:
        raise ValueError(message)
    path = out / "cone_map.json"
    if not path.is_file() or json.loads(path.read_bytes()).get("observations_sha256") != file_digest(
        out / "cone_observations.json"
    ):
        raise ValueError(message)


def trajectory_files(out: Path, manifest: dict) -> dict:
    """A failed multi-run solve must not publish mixed coordinate frames."""
    return {
        "reference": file_digest(out / "course_reference.json"),
        "runs": {
            r["run_id"]: file_digest(out / "trajectories" / f"{r['run_id']}.npz")
            for r in manifest["runs"]
            if r["activity_type"] in ("race", "partial")
        },
    }


def verify_trajectories(out: Path, manifest: dict) -> None:
    if "trajectory_files" in manifest and manifest["trajectory_files"] != trajectory_files(out, manifest):
        raise ValueError("Course geometry or trajectories changed during processing. Reprocess the event.")


def vision_files(out: Path, manifest: dict) -> dict:
    return {
        "map": file_digest(out / "cone_map.json"),
        "clearances": {
            r["run_id"]: file_digest(out / "clearances" / f"{r['run_id']}.json")
            for r in manifest["runs"]
            if r["activity_type"] in ("race", "partial")
        },
    }


def current_map(out: Path, manifest: dict) -> dict | None:
    """Only a completed stage may publish clearances with the current poses."""
    if not manifest.get("vision_files") or not (out / "cone_map.json").is_file():
        return None
    if manifest["vision_files"] != vision_files(out, manifest):
        raise ValueError("Cone map or clearances changed during processing. Reprocess the event.")
    return json.loads((out / "cone_map.json").read_bytes())


def published_runs(bundle: dict) -> set[str]:
    """Files left by a previous analysis are not part of this event."""
    ids = {r["id"] for r in bundle["runs"]}
    if bundle.get("theoretical_optimal"):
        ids.add("_optimal")
    return ids
