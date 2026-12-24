"""Compare two builds of the reconstruction value by value.

Use it after a change of raceapp. Build once with the earlier commit and once with
the new one, from the same clips, and compare the two. Runs are paired by recording
key, because a changed gate or a new clip can renumber them. A file that is missing
on either side is a difference.

    python -B tests/verify_parity.py build --source FOLDER_WITH_EVENTS --out DIR
    python -B tests/verify_parity.py compare DIR_A DIR_B
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from collections import defaultdict
from importlib import metadata
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# When and where the build ran. Nothing measured is listed here. A clip unpacked
# from a ZIP takes its file time from the build.
CLOCKS = {"generated_iso", "elapsed_s", "recompute_elapsed_s", "event_dir", "mtime_ns"}
# Digests of sibling files that embed those clocks. The files are compared by value.
DIGESTS = {"vision_files", "trajectory_files", "observations_sha256"}
FILES = ("telemetry_index.json", "course_reference.json", "runs_manifest.json", "cone_observations.json",
         "cone_map.json", "cone_sites.geojson", "cone_slam_report.json", "event_bundle.json")
FOLDERS = ("runs", "clearances", "trajectories")
RUN_CLOCK = "elapsed_s"  # In a manifest run this is the measured lap clock, not a build time.


def link(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def provenance() -> dict:
    """The commit of raceapp, and whether its files differ from that commit."""
    git = ["git", "-C", str(ROOT)]
    head = subprocess.run([*git, "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    changed = subprocess.run([*git, "status", "--porcelain", "raceapp"], capture_output=True, text=True, check=True).stdout
    return {"commit": head, "changed_files": changed.splitlines()}


def events_in(root: Path) -> list[Path]:
    return sorted(p.parents[2] for p in root.glob("*/processed/raceapp/event_bundle.json"))


def build(source: Path, out: Path, names: list[str]) -> None:
    from raceapp.pipeline import run_pipeline

    if out.exists() and any(out.iterdir()):
        raise SystemExit(f"{out} is not empty. A rebuild must start without caches.")
    chosen = [source / n for n in names] if names else sorted(p.parent for p in source.glob("*/raw"))
    if not chosen:
        raise SystemExit(f"{source} holds no event folder with a raw folder.")
    origin = provenance()
    print(json.dumps(origin), flush=True)
    for event in chosen:
        dst = out / event.name
        clips = [p for p in (event / "raw").rglob("*") if p.is_file() and p.suffix.lower() in {".mp4", ".zip"}]
        if not clips:
            raise SystemExit(f"No raw clips under {event}. Parity needs the original footage.")
        for clip in clips:
            link(clip, dst / clip.relative_to(event))
        if (event / "configs").is_dir():
            shutil.copytree(event / "configs", dst / "configs")
        result = run_pipeline(dst)
        print(event.name, len(clips), "clips", json.dumps(result["stage_timings_s"]), flush=True)
        if result["degraded"] or result["warnings"]:
            raise SystemExit(f"{event.name} finished with warnings. {result['warnings']}")
    (out / "build.json").write_text(json.dumps({
        **origin, "python": sys.version,
        "packages": {n: metadata.version(n) for n in ("numpy", "scipy", "opencv-python-headless", "imageio-ffmpeg")},
    }, indent=2), encoding="utf8")


def leaves(value, path=()):
    if isinstance(value, dict):
        for key, item in value.items():
            measured = key == RUN_CLOCK and len(path) == 2 and path[0] == "runs"
            if (key not in CLOCKS or measured) and key not in DIGESTS:
                yield from leaves(item, (*path, key))
    elif isinstance(value, list):
        yield (*path, "#"), len(value)
        for i, item in enumerate(value):
            yield from leaves(item, (*path, i))
    else:
        yield path, value


class Tally:
    def __init__(self) -> None:
        self.values = self.changed = 0
        self.largest = 0.0
        self.examples: list[str] = []

    def add(self, label: str, a, b) -> None:
        self.values += 1
        if type(a) is type(b) and (a == b or (isinstance(a, float) and a != a and b != b)):
            return
        self.changed += 1
        if isinstance(a, (int, float)) and isinstance(b, (int, float)):
            self.largest = max(self.largest, abs(a - b))
        if len(self.examples) < 3:
            self.examples.append(f"{label}  {a!r} -> {b!r}")


def compare_json(name: str, a, b, tally: Tally) -> None:
    left, right = dict(leaves(a)), dict(leaves(b))
    for path in left.keys() | right.keys():
        tally.add(f"{name}:{'.'.join(map(str, path))}", left.get(path, "absent"), right.get(path, "absent"))


def compare_arrays(name: str, a: Path, b: Path, tally: Tally) -> None:
    with np.load(a) as left, np.load(b) as right:
        for key in sorted(set(left.files) | set(right.files)):
            if key not in left.files or key not in right.files:
                tally.add(f"{name}:{key}", key in left.files, key in right.files)
                continue
            x, y = left[key], right[key]
            if x.shape != y.shape or x.dtype != y.dtype:
                tally.add(f"{name}:{key}", str((x.shape, x.dtype)), str((y.shape, y.dtype)))
                continue
            real = x.dtype.kind == "f"
            differ = ~((x == y) | (np.isnan(x) & np.isnan(y))) if real else x != y
            tally.values += int(x.size)
            if differ.any():
                tally.changed += int(differ.sum())
                tally.largest = max(tally.largest, float(np.nanmax(np.abs(x[differ].astype(float) - y[differ]))))
                tally.examples.append(f"{name}:{key}  {int(differ.sum())} of {x.size} samples")


def recording_keys(folder: Path) -> dict[str, str]:
    bundle = json.loads((folder / "event_bundle.json").read_bytes())
    keys = {r["recording_key"]: r["id"] for r in bundle["runs"]}
    if len(keys) != len(bundle["runs"]):
        raise SystemExit(f"Two runs share a recording key in {folder}.")
    return keys


def compare(a: Path, b: Path) -> bool:
    names = sorted({p.name for p in events_in(a)} | {p.name for p in events_in(b)})
    if not names:
        raise SystemExit("Nothing to compare.")
    same = True
    for name in names:
        left, right = (root / name / "processed/raceapp" for root in (a, b))
        if not (left.is_dir() and right.is_dir()):
            print(f"{name}  present on one side only")
            same = False
            continue
        keys_a, keys_b = recording_keys(left), recording_keys(right)
        print(f"\n{name}  {len(keys_a)} recordings")
        if keys_a != keys_b:
            print(f"  recording keys or run numbers differ\n    {keys_a}\n    {keys_b}")
            same = False
        tallies: dict[str, Tally] = defaultdict(Tally)
        absent = []
        for file in FILES:
            x, y = left / file, right / file
            if x.is_file() and y.is_file():
                compare_json(file, json.loads(x.read_bytes()), json.loads(y.read_bytes()), tallies[file])
            else:
                absent.append(file)
        pairs = [(keys_a[k], keys_b[k]) for k in keys_a.keys() & keys_b.keys()] + [("_optimal", "_optimal")]
        for folder in FOLDERS:
            for i, j in sorted(pairs):
                suffix = ".npz" if folder == "trajectories" else ".json"
                x, y = left / folder / (i + suffix), right / folder / (j + suffix)
                if x.is_file() and y.is_file():
                    if suffix == ".npz":
                        compare_arrays(f"{folder}/{i}", x, y, tallies[folder])
                    else:
                        compare_json(f"{folder}/{i}", json.loads(x.read_bytes()), json.loads(y.read_bytes()),
                                     tallies[folder])
                elif x.is_file() or y.is_file():
                    absent.append(f"{folder}/{i}")
        for label, tally in tallies.items():
            print(f"  {label:26} {tally.values:>9,} values  {tally.changed:>7,} differ"
                  + (f"  largest {tally.largest:.3g}" if tally.changed else ""))
            for line in tally.examples[:3]:
                print(f"      {line}"[:220])
            same &= not tally.changed
        if absent:
            print(f"  missing on one side or both: {', '.join(absent)}")
            same = False
    print("\nIDENTICAL" if same else "\nDIFFERENT", "(build clocks, file times, folder path and file digests excluded)")
    return same


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    make = commands.add_parser("build", help="rebuild events from raw clips with this repository")
    make.add_argument("--source", type=Path, required=True, help="folder that holds the event folders with their clips")
    make.add_argument("--out", type=Path, required=True, help="new or empty folder for the results")
    make.add_argument("--event", action="append", default=[], help="event folder name (default: every event)")
    check = commands.add_parser("compare", help="compare two builds")
    check.add_argument("a", type=Path)
    check.add_argument("b", type=Path)
    args = parser.parse_args()
    if args.command == "build":
        build(args.source.resolve(), args.out.resolve(), args.event)
        return 0
    return 0 if compare(args.a, args.b) else 1


if __name__ == "__main__":
    raise SystemExit(main())
