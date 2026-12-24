# How the reconstruction works

The folder `raceapp/` turns the clips of one event into a course map, timed runs and comparisons. The app in `apexhunter/` shows the result and never changes a measurement. The reconstruction does not import the app, so other programs can use it alone.

```python
from raceapp.pipeline import run_pipeline

run_pipeline("Event Folder", mode="full")
```

The folder must hold clips under `raw/`. The demo events have none.

## Stages

| Stage | What it does | Source |
| --- | --- | --- |
| Telemetry | Reads the sensor values that Tesla stores in the video frames. Puts the cameras of each clip on one clock. Joins GPS, wheel speed and acceleration to one track, and finds the runs and the gates. | `raceapp/telemetry/` |
| Vision | Calibrates the cameras from the video, finds orange cones, and maps them. It times the gates from the side cameras when the timing heads are marked by hand. | `raceapp/vision/` |
| Cone-SLAM | Fits the tracks of all runs and the cone positions together. It then times the runs again and measures the distance between the car and the cones. This is a bundle adjustment. | `raceapp/telemetry/cone_slam.py` |
| Analytics | Splits the course into segments, ranks the runs, compares them, builds the optimal lap and writes the files that the app reads. | `raceapp/analytics/` |

The stages save their caches beside the results. A new run therefore needs only its own clips decoded. The map is always solved for all runs together.

## Two times for each run

The result files hold two times for each run. Both run on the clock of the recording.

- `telemetry_time_s` is the time between the gates for the centre of the car. The app shows it as the recorded time and compares segments with it.
- `nose_corrected_s` is the same for the front bumper, which is what a timing beam sees.

Official results come from outside, and the app keeps them apart from both.

## Where a gate time comes from

The side cameras time a gate when the timing heads are marked by hand in `configs/timing_sightings.json`, and when the left and the right camera each show the head on their side. The three demo events have this file. The app has no tool to make it. In every other event the time comes from the fitted track where it crosses the gate line. The result names the source of each time.

The marks also fix where the gate lines lie, so times without them are less exact. The next table shows what changed when the three events were built without this file.

| Event | Recorded times without the marks | Other changes |
| --- | --- | --- |
| Salem TestnTune | 0.01 s to 0.03 s shorter in all 12 runs | None. The order of the runs is the same. |
| CrazyTaxiway | 0.46 s to 0.57 s longer in nine runs, 0.18 s longer in Run 1 and 0.13 s shorter in Run 4 | Runs 4 and 5 swap their places. |
| BacktoSchool | 1.35 s longer in Run 2 | The course is 829.5 m long instead of 802.0 m, and Run 1 counts as a partial run. |

In your own events, look at the start and the finish line on the map after the first run. Move them with **Tune Gates** when they do not lie at the real gates. How much of the difference this removes was not measured.

## Accuracy in the demo events

The next table comes from a full build of the three events with this version.

| Event | Runs | Mapped cones | Side error on held-out views | Scatter before and after | Measured gates |
| --- | ---: | ---: | ---: | ---: | ---: |
| BacktoSchool | 2 | 208 | 0.130 m over 113 views | 0.39 m, 0.11 m | 4 / 4 |
| Salem TestnTune | 12 | 66 | 0.068 m over 536 views | 0.92 m, 0.07 m | 24 / 24 |
| CrazyTaxiway | 11 | 105 | 0.109 m over 802 views | 0.86 m, 0.09 m | 21 / 22 |

- **Side error on held-out views** is the median sideways distance between a side camera observation and its mapped cone, for observations that the fit did not see. All observations of one cone in one run form a group. About a fifth of the groups is held out before the fit.
- **Scatter** shows how far the runs disagree about the position of a cone. For each cone that two or more runs saw, it is the median distance between the position from one run and the median position from all these runs. The table gives the median over these cones, before and after the fit.
- **Measured gates** counts the gate crossings that both side cameras measured. The timing heads of all three events were marked by hand.

Some cones were marked by hand too, 130 in BacktoSchool and 12 in Salem TestnTune. An event without such marks has only the cones that the app finds by itself.

These values show how well the measurements agree with each other. They share one camera calibration and one matching of cones between runs. No course was surveyed, so they do not prove the true position of a cone.

## Limits

- The camera positions, the lens models and the car outline are those of one 2024 Tesla Model 3 with HW4 cameras.
- Cones are found by their orange colour.
- The front camera alone is much less certain than the side cameras, above all beyond 20 m.
- A modelled distance of a few centimetres is within the error. It does not prove a hit. Look at the video.
- A recording gap is bridged by the fit, and the path inside the gap is an estimate. A segment with less than 90 % recorded coverage takes no part in comparisons.

## Change it safely

Run the unit tests after every change.

```powershell
.venv\Scripts\python -B -m unittest discover -s tests -p "test_*.py"
```

To see what a change does to the measurements, build the same clips once with the earlier commit and once with the new one, and compare the two folders. You need clips for this, for example your own events.

```powershell
.venv\Scripts\python -B tests/verify_parity.py build --source FOLDER_WITH_EVENTS --out DIR_A
.venv\Scripts\python -B tests/verify_parity.py compare DIR_A DIR_B
```

The comparison pairs the runs by recording and covers every stored value. Run one build at a time. When you change how video is decoded or how cones are detected, change the matching cache version in the same commit, because saved caches hide the change otherwise.
