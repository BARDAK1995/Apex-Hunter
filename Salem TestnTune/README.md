# Salem TestnTune (2026-11-15)

This folder holds the processed data of the Salem TestnTune event. It is one of the three demo events of Apex Hunter.

## Contents

- Runs: 12 complete runs, Run 1 to Run 12, in three heats. Heat 1 has 3 runs, from 11:07 to 11:26. Heat 2 has 3 runs, from 12:16 to 12:29. Heat 3 has 6 runs, from 15:03 to 15:26.
- Course: 561.5 m long, with 7 segments found by the app. The cone map holds 40 cones (40 active).
- Cone-SLAM: the median cone scatter went from 0.97 m to 0.35 m.
- Times: the best run is Run 10 (30.169 s). The theoretical optimal lap is 29.750 s. These are telemetry times.

## Open in Apex Hunter

The folder `processed/raceapp/` holds the telemetry, the cone map, the cone clearances, the optimal lap, the coaching hints and the Session Health data. You can open the event without the original video.

macOS:

```bash
./start_mac.sh --event "Salem TestnTune"
```

Windows:

```powershell
.\.venv\Scripts\python.exe launch_app.py --event "Salem TestnTune"
```

To process the event again or to export video, you need the original clips. Put the decrypted TeslaCam MP4 files in `raw/`. Then run:

```bash
python launch_app.py --process "Salem TestnTune" --process-only
```
