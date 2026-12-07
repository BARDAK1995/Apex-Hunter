# CrazyTaxiway (2026-11-21)

This folder holds the processed data of the CrazyTaxiway event. It is one of the three demo events of Apex Hunter.

## Contents

- Runs: 11 complete runs in two heats. Heat 1 has 6 runs, from 09:23 to 10:34. Heat 2 has 5 runs, from 12:37 to 13:17.
- Course: 899.5 m long, with 11 segments found by the app. The cone map holds 91 cones (83 active).
- Cone-SLAM: the median cone scatter went from 0.95 m to 0.44 m.
- Times: the best run is Run 8 (50.117 s). The theoretical optimal lap is 48.572 s. These are telemetry times.
- Session Health: tire grip, front bite and power for both heats.

## Open in Apex Hunter

The folder `processed/raceapp/` holds the telemetry, the cone map, the cone clearances, the optimal lap, the coaching hints and the Session Health data. You can open the event without the original video.

macOS (`start_mac.sh` opens this event):

```bash
./start_mac.sh
```

Windows:

```powershell
.\.venv\Scripts\python.exe launch_app.py --event "CrazyTaxiway"
```

To process new heats or to export video, you need the original clips. Put the decrypted TeslaCam `.mp4` or `.zip` files, or a `SavedClips/` folder, in `raw/`, or upload them with `+ Upload / Runs` in the app. Then run:

```bash
python launch_app.py --process "CrazyTaxiway" --process-only
```
