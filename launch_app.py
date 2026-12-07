#!/usr/bin/env python3
"""Launch the Tesla Autocross Motorsport Analysis App (local Pit-Wall Web UI + API).

Usage:
    python launch_app.py                     # Auto-pick port (default 8765) and open browser
    python launch_app.py --port 8765         # Use a specific port
    python launch_app.py --no-browser        # Start server without opening a browser tab
    python launch_app.py --process "Salem TestnTune"
"""
from __future__ import annotations

import argparse
import os
import socket
import sys
import threading
import webbrowser
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from raceapp import __version__
from raceapp.pipeline import check_available_stages, run_pipeline
from raceapp.server import create_server, discover_events, is_loopback_host, resolve_event_dir


def pick_port(host: str, preferred: int) -> int:
    for p in range(preferred, preferred + 20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind((host, p))
                return p
            except OSError:
                continue
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Tesla Autocross Race-Day Analysis App")
    parser.add_argument("--workspace", type=Path, default=ROOT, help="Workspace root containing event folders")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8765, help="Preferred HTTP port (default: 8765)")
    parser.add_argument("--no-browser", action="store_true", help="Do not auto-open browser")
    parser.add_argument("--event", default=None, help="Initial event slug or folder name to open")
    parser.add_argument("--process", dest="process_event", default=None, help="Run full pipeline on an event before launching")
    parser.add_argument("--process-only", action="store_true", help="Exit after --process completes")
    parser.add_argument("--skip-vision", action="store_true", help="Skip vision cone mapping during --process")
    parser.add_argument("--debug", action="store_true", help="Enable HTTP request logging")
    args = parser.parse_args()

    if args.debug:
        os.environ["RACEAPP_DEBUG"] = "1"

    workspace = args.workspace.resolve()

    if args.process_event:
        resolved = resolve_event_dir(workspace, args.process_event)
        target = resolved[1] if resolved else (workspace / args.process_event).resolve()
        if not target.is_dir():
            print(f"ERROR: Event folder not found: {args.process_event}", file=sys.stderr)
            return 2
        print(f"[raceapp v{__version__}] Processing {target.name}…", flush=True)
        res = run_pipeline(
            target,
            mode="fast" if args.skip_vision else "full",
            skip_vision=args.skip_vision,
            progress_cb=lambda st, pct, msg: print(f"  [{pct:5.1f}%] {st}: {msg}", flush=True),
        )
        print(f"Done in {res['elapsed_s']:.2f}s (warnings: {len(res['warnings'])})", flush=True)
        if args.process_only:
            return 0

    port = pick_port(args.host, args.port)
    srv = create_server(workspace, host=args.host, port=port)
    actual_port = srv.server_address[1]
    url = f"http://{args.host}:{actual_port}/"
    if args.event:
        url += f"?event={quote(args.event)}"

    events = discover_events(workspace)
    stages = check_available_stages()
    print(f"\n  APEX HUNTER · Tesla Autocross Telemetry & Coaching App v{__version__}")
    print(f"  URL:       {url}")
    print(f"  Workspace: {workspace}")
    print(f"  Events:    {len(events)} discovered ({', '.join(e['name'] for e in events) or 'none yet'})")
    print(f"  Modules:   telemetry={stages['telemetry']}  vision={stages['vision']}  analytics={stages['analytics']}")
    if not is_loopback_host(args.host):
        print(
            f"  WARNING:   --host {args.host} is not a loopback address. The server has no authentication;\n"
            "             anyone who can reach this address on the network can upload and process files.",
            flush=True,
        )
    print("  Press Ctrl+C to stop.\n", flush=True)

    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()

    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down Apex Hunter server…")
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
