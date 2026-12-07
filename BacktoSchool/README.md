# BacktoSchool (2026-09-13)

This folder holds the processed data of the BacktoSchool event. It is one of the three demo events of Apex Hunter.

## Contents

- Runs: 1 complete run and 1 partial run. The complete run, Run 2, has one recording gap of 0.58 s, which the app joined. The partial run, Run 1 (partial), was recorded with the pillar side cameras.
- Course: 827.7 m long, with 14 segments found by the app. The cone map holds 81 cones (75 active). The start and finish lines were set by hand.
- Cone-SLAM: the median cone scatter went from 0.60 m to 0.31 m.
- Times: the best run is Run 2 (50.677 s). The theoretical optimal lap is 49.797 s. These are telemetry times.
- Cameras: the event shows how the app uses the pillar cameras when the repeater cameras are missing. The rear lens calibration is in `configs/rear-lens.json`.

## Open in Apex Hunter

The folder `processed/raceapp/` holds the telemetry, the cone map, the cone clearances, the optimal lap, the coaching hints and the Session Health data. You can open the event without the original video.

macOS:

```bash
./start_mac.sh --event "BacktoSchool"
```

Windows:

```powershell
.\.venv\Scripts\python.exe launch_app.py --event "BacktoSchool"
```

To process the event again or to export video, you need the original clips. Put the decrypted TeslaCam MP4 files in `raw/`. Then run:

```bash
python launch_app.py --process "BacktoSchool" --process-only
```
