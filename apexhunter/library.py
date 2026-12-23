"""Index an event's exported MP4 files for the export dialog and a local screening page."""

from __future__ import annotations

import base64
import json
import math
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from raceapp.artifacts import staged_file

_TITLES = ("Full runs", "Segments", "Other")
_TEMPLATE = Path(__file__).with_name("films.html")


def _identify(name):
    if not re.search(r"_(three_views|four_views|front_hud|vs_run)_", name):
        return "Other", name.replace("_", " ")
    return _TITLES[int("_seg_" in name)], name.replace("_", " ")


def _probe(path):
    """Read container metadata without decoding timelines for older cuts."""
    import cv2

    reader = cv2.VideoCapture(str(path))
    try:
        if not reader.isOpened():
            return {}
        fps = reader.get(cv2.CAP_PROP_FPS)
        n = reader.get(cv2.CAP_PROP_FRAME_COUNT)
        if not math.isfinite(fps + n) or min(fps, n) <= 0:
            return {}
        return dict(
            width=int(reader.get(cv2.CAP_PROP_FRAME_WIDTH)),
            height=int(reader.get(cv2.CAP_PROP_FRAME_HEIGHT)),
            duration_s=round(n / fps, 3),
            fps=round(fps, 3),
        )
    finally:
        reader.release()


def movies(directory: Path, url_base: str = "") -> list[dict]:
    """List only published movies. Never infer audio, comparison or views from resolution."""
    items = []
    for path in directory.glob("*.mp4"):
        if not path.is_file() or path.name.startswith(".") or path.is_symlink():
            continue
        stat = path.stat()
        group, title = _identify(path.stem)
        url = url_base + quote(path.name, safe="")
        items.append(
            dict(
                filename=path.name,
                size_bytes=stat.st_size,
                mtime=stat.st_mtime,
                mtime_iso=datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
                url=url,
                download_url=url + "?download=1" if url_base else url,
                title=title,
                group=group,
                **_probe(path),
            )
        )
    return sorted(items, key=lambda m: (-m["mtime"], m["filename"]))


def _poster(file, duration):
    """Embed one still so opening a gallery doesn't start every video."""
    import cv2

    cap = cv2.VideoCapture(str(file))
    try:
        cap.set(cv2.CAP_PROP_POS_MSEC, min(15.0, 0.34 * duration) * 1000)
        ok, image = cap.read()
        if not ok:
            return ""
        h, w = image.shape[:2]
        if w > 1280:
            image = cv2.resize(image, (1280, round(h * 1280 / w)), interpolation=cv2.INTER_AREA)
        ok, encoded = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 88])
        return "data:image/jpeg;base64," + base64.b64encode(encoded).decode("ascii") if ok else ""
    finally:
        cap.release()


def page(directory: Path, title: str, items: list[dict]) -> bytes:
    cuts = sorted(items, key=lambda item: _TITLES.index(item["group"]))
    # The newest complete film opens first. Section exports never displace it.
    still = _poster(directory / cuts[0]["filename"], cuts[0].get("duration_s", 0)) if cuts else ""
    data = dict(event=title, movies=cuts, poster=still)
    payload = json.dumps(data, allow_nan=False).replace("<", "\\u003c")
    return _TEMPLATE.read_text(encoding="utf8").replace("%%CATALOG%%", payload).encode("utf8")


def write_library(event: Path) -> Path | None:
    """Refresh a self-contained local index without moving or copying any movies."""
    directory = event / "processed" / "raceapp" / "exports"
    items = movies(directory)
    if not items:
        return None
    target = directory / "films.html"
    html = page(directory, event.name, items)
    with staged_file(target) as pending:
        pending.write_bytes(html)
        pending.replace(target)
    return target
