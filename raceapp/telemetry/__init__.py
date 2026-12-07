"""Telemetry ingest, cross-camera sync, self-fixing sensor fusion, and auto run detection."""
from __future__ import annotations

from pathlib import Path
from typing import Callable, Dict, Optional

from .cone_slam import run_cone_slam_stage
from .fusion import FusedStream, align_trajectory_se2, build_course_reference, find_gate_crossings, fuse_stream, nose_time_advance
from .ingest import ChainedStream, ingest_event
from .mp4_sei import CorruptMp4Error, EncryptedTTVError, SEI_FIELDS, extract_mp4_sei, is_encrypted_ttv_header
from .run_detector import detect_and_align_runs

__all__ = [
    "run_telemetry_stage",
    "run_cone_slam_stage",
    "ingest_event",
    "fuse_stream",
    "align_trajectory_se2",
    "find_gate_crossings",
    "nose_time_advance",
    "build_course_reference",
    "detect_and_align_runs",
    "extract_mp4_sei",
    "is_encrypted_ttv_header",
    "EncryptedTTVError",
    "CorruptMp4Error",
    "SEI_FIELDS",
    "ChainedStream",
    "FusedStream",
]


def run_telemetry_stage(
    event_dir: Path | str,
    progress_cb: Optional[Callable[[str, float, str], None]] = None,
    gate_overrides: Optional[dict] = None,
) -> Dict[str, object]:
    """Run full zero-manual-intervention telemetry pipeline for an autocross event.

    Writes under <event_dir>/processed/raceapp/:
      - telemetry_index.json
      - course_reference.json
      - runs_manifest.json
      - trajectories/<run_id>.npz
    Returns a summary dict containing telemetry_index, course_reference, and runs_manifest.
    """
    event_path = Path(event_dir).resolve()
    index_obj, streams = ingest_event(event_path, progress_cb=progress_cb)
    course_ref, manifest = detect_and_align_runs(
        event_path,
        index_obj,
        streams,
        gate_overrides=gate_overrides,
        progress_cb=progress_cb,
    )
    return {
        "telemetry_index": index_obj,
        "course_reference": course_ref,
        "runs_manifest": manifest,
    }
