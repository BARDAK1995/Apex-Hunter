# Race-day workflow

This page describes how to use Apex Hunter at an autocross event, from the first heat to the video export. Apex Hunter is the app in `raceapp/`, started with `launch_app.py`. It runs on Windows and macOS.

## 1. Start the app

### macOS

```bash
git pull
chmod +x start_mac.sh
./start_mac.sh
```

`start_mac.sh` creates `.venv` if needed and installs `requirements.txt` when the packages are missing. It then opens Apex Hunter in your browser with the CrazyTaxiway event. To open another event, choose it in the event list at the top of the page, or pass it on the command line, for example `./start_mac.sh --event "BacktoSchool"`.

### Windows

```powershell
.\.venv\Scripts\python.exe launch_app.py
```

### Command line

Process an event without the browser:

```powershell
.\.venv\Scripts\python.exe launch_app.py --process "CrazyTaxiway" --process-only
```

Run all test stages (telemetry, vision, slam, analytics, server, browser and video):

```powershell
.\.venv\Scripts\python.exe -B tests/verify_raceapp.py --stage all
```

## 2. Between heats

Use one event folder for each course layout, for example `CrazyTaxiway/`. Keep the original TeslaCam file names. Keep the clips of earlier heats in the `raw/` folder of the same event.

### Heat 1

1. Click `+ Upload / Runs`, or open the `Paddock` tab. Click `+ New Event`, or choose the event of the day. Drop your decrypted TeslaCam `.mp4` files, `.zip` files or a whole `SavedClips/` folder on the upload area.
2. `Auto-process immediately after upload` is checked by default. The app then does the following:
   - It saves the clips in `<event>/raw/`. It skips the macOS `._*` files and `__MACOSX` folders, and the Tesla `event.mp4` summary files.
   - It checks each clip for Tesla's encrypted format (the header `00 00 00 00 02` without `ftyp`). If an upload contains an encrypted clip, the app shows a warning and does not start automatic processing for that upload.
   - It runs the four processing stages (section 3) and shows the progress. It finds the start line, the finish line and the runs without manual input.

### Heat 2 and later

1. Drop only the clips of the new heat, or the new `SavedClips/` folder, on the same event.
2. The app then does the following:
   - It removes duplicate copies of a clip. Tesla saves overlapping copies in `SavedClips`. The app keeps one clip for each time stamp and camera, and it prefers a complete clip that is not encrypted.
   - It reuses the telemetry and cone detections of earlier heats. The cache key is the file path, size and modification time, so the app does not decode the earlier video again.
   - It runs Cone-SLAM on all runs together against one cone map, so all heats share one coordinate frame. In the stored events this step took 0.25 to 0.83 s.
3. Open `Heat Playbook` to see the corners where your runs differ most. Click `Ghost Race Corner` to align two runs at the entry of that corner. The video view then shows the two runs side by side. Use `Space` to play or pause, the left and right arrow keys to step one frame, and `C` to switch the video between the two runs. Check the distance to the mapped cones on the inside and outside of the corner.
4. Open `Paddock`, then `Session Health`, to follow tire grip, front bite and power from heat to heat. A drop in grip can show hot tires. A drop in power can show a low battery charge.

![Telemetry traces, G-G diagram, course segments and Heat Playbook at CrazyTaxiway, comparing Run 11 with Run 8](docs/images/heat_playbook_gg.jpg)

![Run matrix and Session Health chart of tire grip, front bite and power across the two heats at CrazyTaxiway](docs/images/session_health.jpg)

### Official times, cone penalties, DNFs and gate changes

- Run matrix (`Paddock` tab): type the official time of a run in the `Official (s)` column, or click the cones (`+2s` each), the DNF flag or the notes of a run to edit them. When you save, the app recomputes only the analytics. It updates the ranking, the theoretical optimal lap and the coaching hints. Runs with a DNF or a cone penalty are left out of the clean best run.
- Start and finish lines (`Tune Gates` on the course map): drag the start line or the finish line to its place, then click `Save & Recompute`. The app recomputes the telemetry, Cone-SLAM and the analytics without decoding the video again. It stores the lines in `configs/course_gates.json` and uses them in later processing.

### Video export (`Export MP4`)

Click `Export MP4` in the top bar. The app writes an H.264 MP4 file (`yuv420p`, `-movflags +faststart`) that most players can open. The video uses the tracks corrected by Cone-SLAM.

- Layouts:
  - three cameras: the front camera above the left and right side cameras, with the overlay and the maps,
  - four cameras: the same, with the rear camera added and corrected with the rear lens calibration,
  - front camera only, with the overlay,
  - two runs side by side, aligned at the point chosen in the app.
- Overlay: the G-G ball moves up under braking and down under acceleration, and to the side the driver feels in a corner. The app smooths it and updates it on every frame.
- Quality:
  - `master` (default): 2896 x 1628 pixels at 36 frames per second, or 2896 x 1946 pixels for four cameras, CRF 15,
  - `high_1080p`: 1920 x 1080 pixels at 36 frames per second, CRF 17,
  - `fast_720p`: 1280 x 720 pixels at 30 frames per second, CRF 20, for quick sharing at the event.
- You can export the full run or one segment, in mph and ft or in km/h and m. The app shows the progress, plays the result in the page and offers the `.mp4` file for download.

## 3. Processing stages

The app processes an event in four stages:

1. Telemetry and sensor fusion (`raceapp/telemetry/`). The app reads the MP4 files and the SEI telemetry in them. It skips `event.mp4` files, removes duplicate clips and keeps a cache. It synchronises the six cameras, including the frame offset of the rear camera. It combines GPS with the acceleration and wheel speed data, finds the complete and partial runs, and times each run at the start and finish lines.
2. Cone detection and mapping (`raceapp/vision/`). The app calibrates the ground plane of the front camera from the video. It uses the side repeater cameras and falls back to the pillar cameras when the repeater video is missing. It groups the cone detections of all runs into one cone map and finds the drivable corridor. It writes the cone observations to `cone_observations.json`.
3. Cone-SLAM (`raceapp/telemetry/cone_slam.py`). This is a bundle adjustment. It combines the wheel speed and acceleration data with the cone observations of the front and side cameras and a weak link to GPS. It uses a robust (Cauchy) weighting and a banded solver (`scipy.linalg.solveh_banded`). It then rebuilds `course_reference.json`, times the runs again at the start and finish lines, and updates `cone_map.json` and `clearances/*.json` without decoding video.
4. Analytics (`raceapp/analytics/`). The app filters the acceleration traces over 0.25 s and computes the lateral acceleration sustained over 0.8 s. It finds the corners, slaloms and braking zones. It builds the theoretical optimal lap, the Heat Playbook and the Session Health trends. It writes `event_bundle.json`, `runs/*.json` and `last_run_timings.json`.

The app records the time of each stage in `processed/raceapp/last_run_timings.json`. It shows these times in `Paddock`, under `Event Diagnostics`, together with the Cone-SLAM quality card. On the course map, `Raw GPS` shows the corrected track together with the fused GPS track and the raw GPS track.

## 4. Accuracy in the stored data

The table gives the Cone-SLAM quality values stored for the three events.

| Event | Runs | Cones | Held-out cone error | Cone scatter | Largest step error | Best run / optimal lap |
|---|---|---:|---:|---:|---:|---:|
| Salem TestnTune | 12 complete | 40 (40 active) | 1.30 to 0.90 m | 0.97 to 0.35 m (minus 64 %) | 0.021 m | 30.169 s / 29.750 s |
| BacktoSchool | 1 complete, 1 partial | 81 (75 active) | 1.30 to 0.96 m | 0.60 to 0.31 m (minus 48 %) | 0.012 m | 50.677 s / 49.797 s |
| CrazyTaxiway | 11 complete | 91 (83 active) | 1.28 to 0.89 m | 0.95 to 0.44 m (minus 54 %) | 0.019 m | 50.117 s / 48.572 s |

The columns have the following meaning:

- Cones: the number of cones in the cone map. The number in brackets is the number of cones that Cone-SLAM used.
- Held-out cone error: the median distance between a cone observation and its mapped cone, before and after Cone-SLAM. It uses 20 % of the observation tracks (one cone seen in one run), which are left out of the fit.
- Cone scatter: the median distance between the position of a cone seen in one run and its mapped position, before and after Cone-SLAM.
- Largest step error: the largest difference between one step of the corrected track and the step given by the wheel speed and acceleration data.
- Best run / optimal lap: telemetry times. The best runs are Run 10 (Salem TestnTune), Run 2 (BacktoSchool) and Run 8 (CrazyTaxiway).
