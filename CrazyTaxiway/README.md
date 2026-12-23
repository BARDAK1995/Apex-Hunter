# CrazyTaxiway (2026-11-21)

This folder holds the processed data of the CrazyTaxiway event. It is one of the three demo events of Apex Hunter.

## Contents

- Runs: 11 complete runs in two heats. Heat 1 has 6 runs, from 09:23 to 10:34. Heat 2 has 5 runs, from 12:37 to 13:17.
- Course: 897.8 m long, with 13 segments found by the app. The cone map holds 105 cones.
- Cone-SLAM: the median cone scatter went from 0.86 m to 0.09 m.
- Times: the best run is Run 8 (49.639 s). The theoretical optimal lap is 48.109 s. These are times from the recordings. The finish of Run 2 lies in a recording gap, so its time is an estimate.
- Open checks: Run 8 has two flagged cones, C020 and C022. The Next run tab does not count this run until you settle them. Runs 1 and 4 are marked **Check line**.
- Session trends: load, steering response and estimated power for both heats.

## Open in Apex Hunter

The folder `processed/raceapp/` holds the telemetry, the cone map, the cone clearances, the optimal lap, the coaching hints and the session trends. The folder `configs/` holds the positions of the timing heads, marked by hand. You can open the event without the original video.

macOS:

```bash
./start_mac.sh --event "CrazyTaxiway"
```

Windows (PowerShell):

```powershell
powershell -ExecutionPolicy Bypass -File .\start_windows.ps1 --event "CrazyTaxiway"
```

To process the event again or to export video, you need the original clips. They are not in the repository. Use a new event for your own runs.
