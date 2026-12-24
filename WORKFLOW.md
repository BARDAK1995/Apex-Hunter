# Race-day workflow

Use one event folder for each course layout. Keep the camera file names and the folders they came in. Each new run adds evidence to the same course map. A changed layout needs a new event.

The commands below use the Python that the start script installed. On a Mac write `.venv/bin/python` instead of `.venv\Scripts\python`.

## Before the first run

1. Start the app and open **Paddock**.
2. Create the event. The app makes a folder with `raw`, `configs` and `processed`.
3. Turn off **Controls > Safety > Encrypt Dashcam Recordings** in the car. Tesla software 2026.20 and later encrypts new clips by default, and the app cannot read encrypted clips. You can decrypt existing clips in the Dashcam app of the car or at [dashcam.tesla.com](https://dashcam.tesla.com).

The first run alone gives a map, a time and a speed trace. Look at the start and the finish line on that map. If one of them does not lie at the real gate, press **Tune Gates** and move it. A comparison needs a second run.

To keep your own events apart from this repository, start the app with `--workspace` and the path of another folder. Git ignores the folder of a new event in either case.

## After each run

Add decrypted Tesla MP4s, a SavedClips folder or a ZIP in **Paddock**. An upload never replaces an earlier recording, also when two ZIP files have the same name. The importer skips summary videos such as `event.mp4` and recognises overlapping saved windows. It warns about encrypted clips, also inside a ZIP. Include all cameras. The front, pillar, repeater and rear views each supply different evidence.

Processing needs the clips of all cameras for every run of the event, because the runs share one map. When a clip of an analysed run is missing on this computer, the app keeps the analysis and names the run.

You can also copy extracted clips under `<event>/raw/` and process them from a terminal. Stop the dashboard first, because two programs must not process one event at the same time. The command does not start beside it.

```powershell
.venv\Scripts\python launch_app.py --process "Event Folder" --process-only
```

The command prints the review that is described under [Check the evidence](#check-the-evidence). Without `--process-only` the dashboard opens after processing. `--skip-vision` gives an early result without the cone map. Do not judge cone distances from it.

Then use the **Next run** tab.

1. It shows the newest run by default.
2. Settle flagged cones. The app never applies a penalty by itself. When the rear camera suggests a hit, watch the linked clip and press the number of cones that you hit, or **None**. For more than five, use the run table in **Paddock**.
3. Press **Watch it** on the stretch to fix. The two runs play side by side from the entry of that stretch.
4. Write the one thing that you will change and save it. After the next run the tab shows whether that stretch became faster. Without a plan it checks the stretch that the run before had to fix.

## The race-day page

The race-day page is an interactive replay of your runs. Two runs race each other in three dimensions, and the page says in which corners time was won or lost. It is a web page that runs as an artifact in Claude, so you need a Claude account. The computer still processes the clips, and the page shows the results.

![The race-day page at sunset with Run 11 and Run 10 side by side at CrazyTaxiway, with both lines, the gap between the runs and the time won or lost in each corner](docs/images/race_day.jpg)

Set it up once. Ask Claude Code to publish `apexhunter/web/race_day.html` as the `index.html` of an artifact, together with the folder `race_day` and the files `js/brief.js` and `js/measure.js`, and to declare the `db` capability for it. A new artifact is private to your account.

After each run:

1. Press **Copy for race day** in the **Next run** tab. The browser copies only when the app is open as `localhost` or `127.0.0.1`.
2. Open the page on the same computer and paste.
3. The phone shows the new run by itself while the page is open there. While you write a plan or look at another run, the page stays there and offers a button for the new run.

On the page:

- **Tell the cars apart.** Both runs drive the same grey 2024 Model 3. The number and the colour of the run stand on the doors and on the plates, and in the evening the same colour lights the road under the car. Where the cars overlap, the second one is a shell of glass.
- **Choose the runs.** The row of lines at the bottom has one line for each run, and a longer line means a slower run. Tap a run to race it against the first one. Tap the name of the first run to choose another first run.
- **Go to a corner.** Tap its field in the coloured strip or its name on the course. Both cars then enter the corner at the same moment and repeat it. The walls beside the lines show the speeds, so the run with the higher wall was faster at that place. The arrows at the sides and a swipe step to the next corner.
- **Move in time.** Drag along the curve. It shows the gap between the two runs along the course, and the sheet of light over the course shows the same gap. A grey field in the strip is a segment that does not count, and its page says why.
- **Change the view.** **Above** shows the whole course or the whole corner. **Trackside** follows both cars from the side. **Chase** drives behind the first car. Drag in the scene to turn the view, and pinch or scroll to go closer.
- **Look deeper.** **Charts** shows speed, accelerator, steering and grip of both runs. **All runs** lets every run of the day start together. A phone that is held sideways has no room for the charts.
- **Plan.** **Next run** opens the brief of the **Next run** tab in the same words, with a field for your plan.
- **Change the time of day.** The sun beside **Next run** opens the path of the sun. Drag the sun from the clear day over the sunset to the night, or tap a name. The page opens at the sunset, and it keeps your choice on this device.
- **Change the event and the units.** The name of the event opens a menu with your other events and with mph or km/h.

The course, the cones, the lines and the cars come from your recordings. The runway, the buildings and the trees around them are decoration.

A run whose recording misses a part of the course has no common clock with the others. The page lists it, but it cannot race.

A plan that you write on the page stays on the page, because the page cannot reach your computer. A plan from the app comes along with the copy, and the page shows the later one of the two. Settle cones and enter official times in the app and copy again, because they change the ranking.

The page says so when the phone is offline. A weak connection can go unnoticed, so compare the number of runs on the page with the runs that you drove.

The copy goes to your Claude account when you paste it. It holds:

- the name and the date of the event, and the times when its clips were recorded,
- the times, official times, cones, cone flags and DNF marks of the runs,
- the course line, the start and finish lines, the cones and the path of the car in metres, the segments and the braking zones,
- the speed, acceleration, accelerator, brake, steering, direction and tilt of the car in each run,
- your plans from the app.

It holds no video, no file or folder names of clips, and no latitude or longitude.

## Compare two runs

Choose Run A and Run B at the top of the page. **Cockpit** then shows the map, the video, the traces and the segments of both runs. **Heat Playbook** lists the segments where your runs differ most. Its button **Ghost Race Corner** loads the run named on the card as Run B and places both cars at the entry of that segment. Use `Space` to play or pause, the left and right arrow keys to step one frame, and `C` to switch the video between the two runs. The `?` button lists all keys.

![Telemetry traces, G-G diagram, course segments and Heat Playbook at CrazyTaxiway, comparing Run 11 with Run 8](docs/images/heat_playbook_gg.jpg)

**Session trends** in **Paddock** follow the measured load, the steering response and an estimate of power from heat to heat. Tyres, surface, line and battery charge all change these values, so treat a trend as a reason to look at the runs.

![Run table and session trends across the two heats at CrazyTaxiway](docs/images/session_health.jpg)

## Check the evidence

The review prints times, coverage and open checks for each run.

```powershell
.venv\Scripts\python launch_app.py --event CrazyTaxiway --review
```

- **Coverage.** Compare the number of runs and the clock times with your own notes. A segment with less than 90 % recorded coverage is not compared, and the app says so.
- **Gates.** The start and finish columns name the source of each time. In your own events this is `plane`, which means that the time comes from the fitted track where it crosses the gate line. The page calls it **Gate crossing**. In the demo events it is mostly `pillar` or `repeater`, which means that the left and the right camera of that kind each saw the timing head on its side. `gap_interpolation` (**Across gap** on the page) means that the crossing lies in a recording gap, and `endpoint_estimate` (**Extrapolated**) means that the recording ends before the gate. Both are less certain. A result without the cone map shows `course_projection` (**Projected**), which is a time from the track before the fit. The gate tuner on the map moves a gate and recalculates the event. It needs the clips.
- **Cones.** A flag means that the rear camera no longer saw the cone at full height at its mapped place after the car passed. A cone that was moved but still stands gets no flag. Watch the clip before you enter a count. A small modelled distance alone does not prove a hit.
- **Line.** **Check line** marks a run whose path through a segment is much shorter than in the other runs, so it may have missed a part of the course. The mark needs three runs. A wide line gets no mark. Look at the map before you compare with such a run.

## Enter results

Enter official times, cones, DNF, exclusions and notes in the run table of **Paddock**. Each edit is tied to its recording, so it survives a changed run number. Enter the time without the cone penalty, because the app adds 2 s per cone.

For many results, write `configs/reported-results.json` in the event folder.

```json
{
  "runs": [
    {"run": 1, "launch": "09:05:00", "reported_seconds": 45.12},
    {"run": 2, "start_file": "2027-01-10_09-17-00-front.mp4", "reported_seconds": 44.87, "cone_penalties": 1}
  ]
}
```

A row matches a run by its start file or by its launch time. The time of day at which a result was posted does not identify a run. When a file holds more than one run, give the launch time instead of the start file. Then press **Refresh Analytics Only** in **Paddock**.

Write one row for each run. A run without a matching row is shown as `Unmatched Pass`. **Event Diagnostics** in **Paddock** lists the rows with a launch time or a start file that matched no run.

An official count above zero in this file settles the camera flags of that run. A zero does not, because the analysis cannot tell it from a missing count. Enter the zero in the run table.

## Files of one event

| File in `<event>/configs/` | Contents |
| --- | --- |
| `event.json` | Date of an event that is not processed yet |
| `run_overrides.json` | Your entries from the run table |
| `next_run_plans.json` | One plan for each run |
| `course_gates.json` | Gates that you moved |
| `reported-results.json` | Official results that you write by hand |
| `timing_sightings.json` | Positions of the timing heads in single frames, marked by hand. With this file the side cameras time the gates. The app reads it and has no tool to make it. |
| `landmark_sightings.json` | Positions of single cones in single frames, marked by hand. The app reads it and has no tool to make it. |
| `rear-lens.json` | A rear camera calibration of your own. Without it the app uses the one in the code. Marks from the rear camera in `landmark_sightings.json` need this file with its `mount`. |

An entry changes the ranking and the **Next run** tab at once. The segments, the coaching and the optimal lap follow a few seconds later, because the app recalculates them in the background. That needs the caches of the last processing. A fresh clone has none. The app then keeps your entry and says that those parts stay as they were until you process the event again. The same happens after a processing that was interrupted. When you clear an entry, its old value stays on the page until the recalculation ends.

## Export and share

**Export MP4** renders the recorded cameras with a telemetry overlay, for a full run or one segment. Four layouts are available, with three cameras, four cameras, the front camera alone or two runs side by side. Each one needs the front-camera clips of its runs. The files go to `<event>/processed/raceapp/exports/`. Each render is a new file with its time in the name, so delete the ones that you no longer need. `--library` refreshes a local page that lists them.

**Report** saves one HTML file with the analysis and the **Next run** tab of the newest run. It opens on a phone without the app and has no video. The file holds the position of the course, so share it only with people who may know it.

## Limits

[The reconstruction page](docs/reconstruction.md) gives the accuracy checks. Three limits matter most to a driver.

- Segment times are recorded times. Lap differences use the official times when both runs have one.
- Grip, balance and power figures are estimates that change with the line, the surface and the weather.
- A plan that worked once is one observation. The outcome line says how much faster the stretch was, not why.
