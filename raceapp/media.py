"""Stream each native exposure and its media timestamp as a single unit."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from collections import deque
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Thread

import imageio_ffmpeg
import numpy as np


def get_ffmpeg_exe():
    """Return the FFmpeg of IMAGEIO_FFMPEG_EXE, or the one of imageio-ffmpeg, or the one on PATH.

    The function of the package with this name starts its own file once as a check. That
    check can fail on a busy computer, and the package then takes the one on PATH until
    the program ends. That one can be too old for this app.
    """
    own = (Path(imageio_ffmpeg.__file__).parent / "binaries").glob("ffmpeg-*")
    found = os.getenv("IMAGEIO_FFMPEG_EXE") or next(own, None) or shutil.which("ffmpeg")
    if not found:
        raise RuntimeError("Install imageio-ffmpeg or put FFmpeg on PATH.")
    return str(found)


_PTS = re.compile(rb"\bn:\s*(\d+)\s+pts:\s*-?\d+\s+pts_time:\s*([\d.e+\-]+)")


def native_frames(path, start, end, filters, shape, pixel_format, threads=3, sws_flags=None):
    """Decode in presentation order, with no frame-rate filter or PTS rebasing.

    The filter logs the frame number and PTS just before output. Drain its
    messages on a separate thread, including on early close. A missing or
    unmatched timestamp must never shift all the subsequent associations.
    """
    cmd = [
        get_ffmpeg_exe(),
        "-hide_banner",
        "-nostats",
        "-loglevel",
        "info",
        "-threads",
        str(max(1, threads)),
        "-ss",
        f"{max(0.0, start):.6f}",
        "-copyts",
        # SEI addresses use the MP4 sample table (stts/ctts), not the
        # movie edit list. Edits can hide a recorded terminal exposure
        # or shift every PTS relative to its telemetry counter.
        "-ignore_editlist",
        "1",
        "-i",
        str(path),
        "-an",
        "-sn",
    ]
    if sws_flags:
        cmd += ["-sws_flags", sws_flags]
    cmd += [
        "-vf",
        f"trim=end={end:.6f}," + filters + ",showinfo=checksum=0",
        "-fps_mode",
        "passthrough",
        "-pix_fmt",
        pixel_format,
        "-enc_time_base",
        "1:10000",
        "-f",
        "rawvideo",
        "-",
    ]
    pts = SimpleQueue()
    tail = deque(maxlen=5)
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def drain():
        try:
            for line in proc.stderr:
                match = _PTS.search(line)
                if match:
                    pts.put((int(match[1]), float(match[2])))
                else:
                    tail.append(line)
        finally:
            pts.put(None)

    thread = Thread(target=drain, daemon=True)
    thread.start()
    frame_bytes = int(np.prod(shape))
    count = 0
    try:
        while True:
            # A buffered pipe read fills the request unless the writer closes.
            buf = proc.stdout.read(frame_bytes)
            if not buf:
                break
            try:
                item = pts.get(timeout=15.0)
            except Empty as exc:
                raise RuntimeError(f"No timestamp for frame {count} in {path.name}") from exc
            if len(buf) != frame_bytes or item is None or item[0] != count:
                raise RuntimeError(f"Frame and PTS diverged at {count} in {path.name}")
            yield item[1], np.frombuffer(buf, np.uint8).reshape(shape)
            count += 1
        proc.wait(timeout=15.0)
        thread.join(timeout=5.0)
        if proc.returncode or thread.is_alive() or pts.get_nowait() is not None:
            message = b"".join(tail).decode(errors="replace")[-400:]
            raise RuntimeError(f"Native decode failed at frame {count} of {path.name}. {message}")
    finally:
        proc.stdout.close()
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        thread.join(timeout=5.0)
        proc.stderr.close()
