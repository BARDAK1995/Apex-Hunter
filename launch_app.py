#!/usr/bin/env python3
"""Start Apex Hunter, the autocross companion for one driver between runs.

    python launch_app.py                                  open the dashboard
    python launch_app.py --event CrazyTaxiway             open one event
    python launch_app.py --process "Event Folder"         process its raw clips first
    python launch_app.py --event "Event Folder" --review  print the evidence summary
"""
from __future__ import annotations

import argparse
import os
import socket
import sys
import threading
import webbrowser
from pathlib import Path
from typing import BinaryIO
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from apexhunter import __version__
from apexhunter.library import write_library
from apexhunter.review import report
from apexhunter.server import RaceAppServer, create_server, discover_events, process, read_analysis, resolve_event_dir


def claim(workspace: Path) -> BinaryIO | None:
    """Hold the workspace until this process ends. None means that another one holds it.

    Two apps on one workspace do not see each other's jobs. The system frees the file also after a crash.
    """
    held = (workspace / ".apexhunter.lock").open("ab")
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(held.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        held.close()
        return None
    return held


def open_server(workspace: Path, host: str, preferred: int) -> RaceAppServer:
    """Listen on the preferred port, or on the next free one."""
    for port in range(preferred, preferred + 20):
        try:
            return create_server(workspace, host=host, port=port)
        except OSError:
            continue
    return create_server(workspace, host=host, port=0)


def lan_address() -> str:
    """The address that a phone on the same network can open. No packet is sent."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("192.0.2.1", 9))
            return probe.getsockname()[0]
        except OSError:
            return "127.0.0.1"


def main() -> int:
    parser = argparse.ArgumentParser(description="Autocross companion for TeslaCam recordings")
    parser.add_argument("--workspace", type=Path, default=ROOT, help="Workspace root containing event folders")
    parser.add_argument("--host", default="127.0.0.1", help="Address to listen on. Use 0.0.0.0 to open the dashboard on a phone in the same network")
    parser.add_argument("--port", type=int, default=8765, help="Preferred HTTP port (default: 8765)")
    parser.add_argument("--no-browser", action="store_true", help="Do not auto-open browser")
    parser.add_argument("--event", default=None, help="Event folder to open")
    parser.add_argument("--process", dest="process_event", default=None, help="Run full pipeline on an event before launching")
    parser.add_argument("--process-only", action="store_true", help="Exit after --process completes")
    parser.add_argument("--skip-vision", action="store_true", help="Skip vision cone mapping during --process")
    parser.add_argument("--library", action="store_true", help="Refresh the event's local film library, print its path and exit")
    parser.add_argument("--review", action="store_true", help="Print times, coverage and review flags, then exit")
    parser.add_argument("--debug", action="store_true", help="Enable HTTP request logging")
    args = parser.parse_args()
    for option in ("event", "process_event"):  # A shell completes a folder name to a path such as .\Event\.
        if getattr(args, option):
            setattr(args, option, os.path.normpath(getattr(args, option)))

    if args.debug:
        os.environ["RACEAPP_DEBUG"] = "1"

    workspace = args.workspace.resolve()

    if args.process_only and not args.process_event:
        parser.error("--process-only requires --process")
    if (args.review or args.library) and bool(args.process_event) == bool(args.event):
        parser.error("Name one event with --event, or with --process for raw clips.")
    if args.skip_vision and not args.process_event:
        parser.error("--skip-vision applies to --process")

    if not workspace.is_dir():
        parser.error(f"There is no folder {workspace}.")

    if (args.review or args.library) and not args.process_event:
        return run(args, workspace)  # It only reads, also beside a running app.
    held = claim(workspace)
    if held is None:
        print("The app already runs on this workspace. Stop it before you start it again.", file=sys.stderr)
        return 1
    with held:
        return run(args, workspace)


def run(args: argparse.Namespace, workspace: Path) -> int:
    def progress(stage, pct, msg):
        print(f"  [{pct:5.1f}%] {stage}  {msg}", flush=True)

    if args.process_event or args.review or args.library:
        name = args.process_event or args.event
        target = resolve_event_dir(workspace, name)
        if target is None:
            print(f"There is no event folder {name} in {workspace}.", file=sys.stderr)
            return 2
        try:
            if args.process_event:
                print(f"Processing {target.name}", flush=True)
                res = process(target, mode="fast" if args.skip_vision else "full", progress_cb=progress)
                for warning in res["warnings"]:
                    print(f"Warning  {warning}", file=sys.stderr)
            if args.library:
                library = write_library(target)
                print(f"Library   {library}" if library else "No saved films for this event.")
            if args.process_event or args.review:
                print(report(read_analysis(target)[0]), flush=True)
            if args.process_only or args.review or args.library:
                return 0
        except Exception as exc:
            if args.debug:
                raise
            print(f"Error  {exc}", file=sys.stderr)
            return 1

    srv = open_server(workspace, args.host, args.port)
    actual_port = srv.server_address[1]
    everywhere = args.host == "0.0.0.0"
    page = f":{actual_port}/"
    if args.event or args.process_event:
        page += f"?event={quote(args.event or args.process_event)}"
    url = f"http://{'127.0.0.1' if everywhere else args.host}{page}"

    events = discover_events(workspace)
    print(f"\n  Apex Hunter {__version__}")
    print(f"  URL:       {url}")
    if everywhere:
        print(f"  Phone:     http://{lan_address()}{page}")
        print("             Anyone on this network can view and edit these events.")
    print(f"  Workspace: {workspace}")
    print(f"  Events:    {len(events)} discovered ({', '.join(e['name'] for e in events) or 'none yet'})")
    print("  Press Ctrl+C to stop.\n", flush=True)

    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()

    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping the server.")
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
