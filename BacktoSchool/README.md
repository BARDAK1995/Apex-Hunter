# BacktoSchool (2026-09-13)

This folder holds the processed data of the BacktoSchool event. It is one of the three demo events of Apex Hunter.

## Contents

- Runs: 2 complete runs, at 15:02 and 15:42. Run 2 has one recording gap of 0.58 s, so the app leaves that segment out of the comparison.
- Course: 802.0 m long, with 15 segments found by the app. The cone map holds 208 cones.
- Cone-SLAM: the median cone scatter went from 0.39 m to 0.11 m.
- Times: the best run is Run 2 (49.344 s). The theoretical optimal lap is 48.465 s. These are times from the recordings.
- Cameras: Run 1 was recorded with the pillar side cameras and Run 2 with the repeater cameras. The app measures the gates with either pair.

## Open in Apex Hunter

The folder `processed/raceapp/` holds the telemetry, the cone map, the cone clearances, the optimal lap, the coaching hints and the session trends. The folder `configs/` holds the positions of the timing heads and of some cones, marked by hand, and a calibration of the rear camera. You can open the event without the original video.

macOS:

```bash
./start_mac.sh --event "BacktoSchool"
```

Windows (PowerShell):

```powershell
powershell -ExecutionPolicy Bypass -File .\start_windows.ps1 --event "BacktoSchool"
```

To process the event again or to export video, you need the original clips. They are not in the repository. Use a new event for your own runs.
