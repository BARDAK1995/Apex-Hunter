# Apex Hunter

Apex Hunter is a local Python app with a browser interface that analyses autocross runs from Tesla dashcam (TeslaCam) clips.

For Mastering autocross courses, learning getting better faster

![The Apex Hunter main view at CrazyTaxiway, comparing Run 11 (50.512 s) with the best run, Run 8 (50.117 s): course map, front camera video with overlay, telemetry traces and a G-G diagram](docs/images/cockpit_overview.jpg)

## What it does

- It reads the telemetry that Tesla stores in every video frame. This covers speed, GPS position, heading, acceleration, accelerator pedal, brake on or off, and steering wheel angle, at about 36 samples per second. Tesla stores it as SEI metadata in the H.264 stream.
- It ignores the `event.mp4` summary files and duplicate copies of the same clip, and it synchronises the six cameras.
- It combines the GPS track with the acceleration and wheel speed data to remove GPS jumps (sensor fusion).
- It finds the start line, the finish line, and each complete or partial run without manual input. You can move the start and finish lines by hand.
- It finds orange cones in the front and side camera video and places them on a course map.
- It matches cones seen across runs and corrects the GPS track to them (this is a bundle adjustment, which the code calls Cone-SLAM).
- It splits the course into segments, such as slaloms, corners and straights, and it finds the braking zones. Each run gets a time for each segment.
- It builds an optimal lap from the fastest time in each segment across your runs. The app calls it the theoretical optimal lap and shows it in purple.
- It gives coaching hints ranked by the time you can gain. The hints cover braking, throttle on corner exit, line and cone clearance, and grip balance.
- It measures the distance between the car body and each cone the car passes (cone clearance).
- The Session Health view tracks tire grip, front bite and power from heat to heat. A new heat starts after a break of 40 min.
- It exports an MP4 video with a telemetry overlay. The layouts are three cameras, four cameras, front camera only, and two runs side by side. The largest size is 2896 x 1628 pixels at 36 frames per second, or 2896 x 1946 pixels for the four-camera layout.
- It exports an offline HTML report of an event.

![Course map of Salem TestnTune with the corrected track, the fused GPS track, the raw GPS track and the mapped cones](docs/images/cone_slam_map.jpg)

![One frame of an exported video with the front camera above the two side cameras, and speed, steering, brake and acceleration on the overlay](docs/images/export_29k_master.jpg)

## Example videos

Two runs exported with Apex Hunter:

- [BacktoSchool, Run 2](https://www.youtube.com/watch?v=IoMCqj_CAS0), the best run of that event (50.677 s)
- [CrazyTaxiway, Run 8](https://www.youtube.com/watch?v=vtJYUAxhILo), the best run of that event (50.117 s)

## Included data

The repository includes processed data from three autocross events. demo runs

| Date | Event folder | Runs | Course length | Best run | Optimal lap |
|---|---|---|---:|---:|---:|
| 2026-09-13 | [`BacktoSchool`](BacktoSchool/README.md) | 1 complete, 1 partial | 827.7 m | Run 2, 50.677 s | 49.797 s |
| 2026-11-15 | [`Salem TestnTune`](<Salem TestnTune/README.md>) | 12 complete | 561.5 m | Run 10, 30.169 s | 29.750 s |
| 2026-11-21 | [`CrazyTaxiway`](CrazyTaxiway/README.md) | 11 complete | 899.5 m | Run 8, 50.117 s | 48.572 s |

All times in the table are telemetry times.

Each event folder holds JSON files under `processed/raceapp/`. They contain the following data:

- the course centreline, the course segments and the mapped cones,
- for each run, the telemetry from the start line to the finish line,
- the segment times, the optimal lap, the coaching hints and the cone clearances,
- the start time of each run and the file names of the original clips.

The data does not contain any video or images. It does not contain GPS positions from outside the runs. Positions are stored in metres east and north of one reference point. The latitude and longitude of that point are set to zero in these files, so the data does not show where the events took place.

## Quick start

You need Python 3.10 or newer. FFmpeg is installed with the Python packages, through `imageio-ffmpeg`.

macOS:

```bash
git clone https://github.com/BARDAK1995/Apex-Hunter.git
cd Apex-Hunter
chmod +x start_mac.sh
./start_mac.sh
```

`start_mac.sh` creates a virtual environment in `.venv`, installs `requirements.txt`, and opens the app in your browser with the CrazyTaxiway event.

Windows (PowerShell):

```powershell
git clone https://github.com/BARDAK1995/Apex-Hunter.git
cd Apex-Hunter
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe launch_app.py
```

The app runs a local server at `http://127.0.0.1:8765/`, or at the next free port up to 8784, and opens it in your browser. Run `launch_app.py --help` with the same Python for the other options.

For the steps of a race day, see [WORKFLOW.md](WORKFLOW.md).

### Load your own clips

The clips must be unencrypted MP4 files. Apex Hunter checks each file for Tesla's encrypted format. It does not process encrypted clips. If an upload contains one, the app does not start automatic processing for that upload.

To load clips in the app:

1. Click `+ Upload / Runs`, or open the `Paddock` tab.
2. Choose an event, or click `+ New Event`.
3. Drop the TeslaCam `.mp4` files, `.zip` files or a whole `SavedClips` folder on the upload area.
4. With `Auto-process immediately after upload` checked, the app processes the event when the upload ends.

To load clips without the browser, put them in `<event folder>/raw/` and run the following command with the Python in `.venv`:

```bash
python launch_app.py --process "<event folder>" --process-only
```

## Tests

Run the test suite with the Python in `.venv`:

```bash
python -B tests/verify_raceapp.py --stage all
```

The option `--stage` also accepts `telemetry`, `vision`, `slam`, `analytics`, `server`, `browser` or `video`.

Most checks need the original video, which is not in the repository. Without it, the following checks run:

- the detection of encrypted clips, on synthetic test files,
- the cone maps, the course corridor and the cone clearances of the three events,
- the segments, braking zones, optimal lap and coaching of the three events,
- the server API,
- a headless browser check of the interface. It needs Node.js and Chrome, Edge or Chromium.

The other checks are skipped.

## Limits

- Apex Hunter was built and tested with one car, a 2024 Tesla Model 3 Long Range with HW4 cameras. Other models have not been tested.
- The car dimensions and the camera models in the code are for that car. Cone positions and cone clearances depend on them. The rear lens calibration, also for that car, is used only for the rear view in exported video.
- The power estimates use a fixed car mass of 1850 kg.
- The cone detection looks for orange cones by colour.
- Run times come from the car's telemetry. They are not official times.
- The app was tested on the three events above, at two venues.

## Not affiliated

Apex Hunter is not affiliated with or endorsed by Tesla, Inc. The SEI field schema follows [teslamotors/dashcam](https://github.com/teslamotors/dashcam).

## License

The code is under the MIT License ([LICENSE](LICENSE)). The demo event data and the screenshots in `docs/images` are under CC BY 4.0 ([LICENSE-DATA](LICENSE-DATA)).
