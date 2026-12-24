# Apex Hunter

Apex Hunter is a local Python app with a browser interface that analyses autocross runs from Tesla dashcam (TeslaCam) clips.

It helps you to learn an autocross course and to get faster from run to run.

![The Next run tab after Run 11 at CrazyTaxiway, with the result of the last fix, the stretch to fix, what to keep, the run to beat and the plan for the next run](docs/images/next_run.jpg)

After each run, the **Next run** tab answers five questions from the recordings.

1. Which run do I have to beat?
2. Which single stretch cost me the most time that I can still get back?
3. What did I gain that I should keep?
4. What will I do on the next run?
5. Did my last plan work?

Everything runs on your own computer. Your recordings, results and plans stay there. The optional [race-day page](WORKFLOW.md#the-race-day-page) is the one exception, and it gets only what you copy to it.

## What it does

- It reads the telemetry that Tesla stores in the video frames. This covers speed, GPS position, heading, acceleration, accelerator pedal, brake on or off, and steering wheel angle, at about 36 samples per second. Tesla stores it as SEI metadata in the H.264 stream.
- It ignores the `event.mp4` summary files and duplicate copies of the same clip, and it synchronises the six cameras.
- It combines the GPS track with the acceleration and wheel speed data to remove GPS jumps (sensor fusion).
- It finds the start line, the finish line, and each complete or partial run without manual input. Check both lines on the map after your first run, because a wrong line changes the times and can make a complete run count as partial. You can move the lines by hand.
- It times each run from the start line to the finish line. The time of a gate comes from the corrected track. In the demo events it comes from the side cameras, because the timing heads are marked by hand in their clips. [Times without these marks are less exact](docs/reconstruction.md#where-a-gate-time-comes-from).
- It finds orange cones in the front and side camera video and places them on a course map.
- It matches cones seen across runs and corrects the GPS track to them (this is a bundle adjustment, which the code calls Cone-SLAM).
- It splits the course into segments, such as slaloms, corners and straights, and it finds the braking zones. Each run gets a time for each segment.
- It builds an optimal lap from the fastest time in each segment across your runs. The app calls it the theoretical optimal lap and shows it in purple.
- It gives coaching hints ranked by the time you can gain. The hints cover braking, throttle on corner exit, line and cone clearance, and grip balance.
- It measures the distance between the car body and each cone the car passes (cone clearance). It flags a cone when the rear camera no longer sees it at full height at its mapped place after the car passed. A cone that was moved but still stands gets no flag.
- The session trends track the measured load, the steering response and an estimate of power from heat to heat. A new heat starts after a break of 40 min.
- It exports an MP4 video with a telemetry overlay. The layouts are three cameras, four cameras, front camera only, and two runs side by side. The largest size is 2896 x 1628 pixels at 36 frames per second, or 2896 x 1946 pixels for the four-camera layout.
- It exports an offline HTML report of an event.
- It copies an event for the [race-day page](WORKFLOW.md#the-race-day-page). There your runs race each other in three dimensions, on a phone or on a computer, and every corner shows where time was won or lost.

![The Apex Hunter main view at CrazyTaxiway, comparing Run 11 with the best run, Run 8, with the course map, the front camera video with overlay, the telemetry traces and a G-G diagram](docs/images/cockpit_overview.jpg)

![Course map of Salem TestnTune with the corrected track, the fused GPS track, the raw GPS track and the mapped cones](docs/images/cone_slam_map.jpg)

![One frame of an exported video with the front camera above the two side cameras, and speed, steering, brake and acceleration on the overlay](docs/images/export_29k_master.jpg)

## How the Next run tab decides

- **The run to beat** is the fastest settled run. Official times decide. A missing one is estimated from the median difference between the official and the recorded times of the event. A partial, excluded, penalised or DNF run does not count. A run with an open cone flag does not count until you settle it, and a run marked **Check line** does not count.
- **A loss counts only when it stays lost.** The app compares one to three neighbouring segments. It keeps the part of a loss that the segments before and after do not give back. A fast entry that ruins the exit therefore shows up as a loss.
- **A segment needs evidence.** It needs at least 90 % recorded coverage in both runs, and its ends must not lie in a recording gap. The app ignores differences under 0.10 s.
- **The advice names one cause.** The app finds the place where you lost time fastest. It says to arrive slower when you entered the segment of that place faster and were slower at the place itself. It says to drive a shorter line when a longer path explains the loss. It says to brake later only when both runs were braking for the same corner there and you pressed the pedal at least 5 m earlier. In all other cases it says to carry more speed.

The app never applies a cone penalty by itself. You watch the clip and enter the number of cones.

## Example video

[BacktoSchool, Run 2](https://www.youtube.com/watch?v=IoMCqj_CAS0) is the best run of that event, exported with an earlier version of Apex Hunter.

The overlay in this video shows the time of that version, 50.677 s. The present version times the gates of this event with the side cameras and gives 49.344 s for the same run.

## Included data

The repository includes processed data from three autocross events as a demo.

| Date | Event folder | Runs | Course length | Mapped cones | Best run | Optimal lap |
|---|---|---|---:|---:|---:|---:|
| 2026-09-13 | [`BacktoSchool`](BacktoSchool/README.md) | 2 complete | 802.0 m | 208 | Run 2, 49.344 s | 48.465 s |
| 2026-11-15 | [`Salem TestnTune`](<Salem TestnTune/README.md>) | 12 complete | 561.5 m | 66 | Run 10, 30.293 s | 29.971 s |
| 2026-11-21 | [`CrazyTaxiway`](CrazyTaxiway/README.md) | 11 complete | 897.8 m | 105 | Run 8, 49.639 s | 48.109 s |

All times in the table are times from the recordings, taken at the centre of the car. They are not official times.

Each event folder holds JSON files under `processed/raceapp/`. They contain the following data:

- the course centreline, the course segments and the mapped cones,
- for each run, the telemetry from shortly before the start line to shortly after the finish line,
- the segment times, the optimal lap, the coaching hints and the cone clearances,
- the start time of each run and the file names of the original clips.

The folder `configs/` holds the positions of the timing heads in single video frames, marked by hand. For BacktoSchool and Salem TestnTune it also holds the positions of some cones and a calibration of the rear camera.

The data does not contain any video or images. It does not contain GPS positions from other parts of the day. Positions are stored in metres east and north of one reference point. The latitude and longitude of that point are set to zero in these files, so the data does not show where the events took place.

## Quick start

You need Python 3.10, 3.11 or 3.12. The tests ran with Python 3.12. On Windows, [Python 3.12.10](https://www.python.org/downloads/release/python-31210/) is the last 3.12 version with an installer. FFmpeg is installed with the Python packages, through `imageio-ffmpeg`.

The commands below use Git. Without Git, choose **Code** and then **Download ZIP** on the GitHub page, extract the file and run the start script in the extracted folder.

macOS:

```bash
git clone https://github.com/BARDAK1995/Apex-Hunter.git
cd Apex-Hunter
./start_mac.sh
```

Windows (PowerShell):

```powershell
git clone https://github.com/BARDAK1995/Apex-Hunter.git
cd Apex-Hunter
powershell -ExecutionPolicy Bypass -File .\start_windows.ps1
```

Both scripts create a virtual environment in `.venv`, install `requirements.txt` and open the app with the newest event. They install again when `requirements.txt` changes. They pass their arguments on to `launch_app.py`, for example `--event CrazyTaxiway`. Use `--help` to see the other options.

An event that an earlier version of the app processed is shown as not processed yet. Process it again from its clips. Your entries stay.

The app runs a local server at `http://127.0.0.1:8765/`, or at the next free port, and opens it in your browser.

To open the app on a phone in the same network, start it with `--host 0.0.0.0` and open the address that it prints for the phone. Anyone on that network can then view and edit your events, so use this only on a network that you trust.

For the steps of a race day, see [WORKFLOW.md](WORKFLOW.md).

### Load your own clips

The clips need the telemetry of the car. According to [teslamotors/dashcam](https://github.com/teslamotors/dashcam), only clips from Tesla software 2025.44.25 or later and from cars with HW3 or above contain it.

The clips must also be unencrypted. Tesla software 2026.20 and later encrypts new clips by default. Turn off **Controls > Safety > Encrypt Dashcam Recordings** in the car before the event. You can decrypt existing clips in the Dashcam app of the car or at [dashcam.tesla.com](https://dashcam.tesla.com). The app names each encrypted file of an upload and does not start automatic processing for that upload.

To load clips in the app:

1. Click `+ Upload / Runs`, or open the `Paddock` tab.
2. Choose an event, or click `+ New Event`. Use a new event for your own runs.
3. Drop the TeslaCam `.mp4` files, `.zip` files or a whole `SavedClips` folder on the upload area.
4. With `Auto-process immediately after upload` checked, the app processes the event when the upload ends.

To load clips without the browser, put them in `<event folder>/raw/` and run the following command with the Python in `.venv`:

```bash
python launch_app.py --process "<event folder>" --process-only
```

## Code

| Folder | Contents |
|---|---|
| `raceapp/` | The reconstruction, with telemetry fusion, cone mapping, timing, geometry and analytics. It does not import the app. |
| `apexhunter/` | The app, with the local server, the browser interface, the Next run tab and the MP4 export |
| `tests/` | The tests |

[The reconstruction page](docs/reconstruction.md) explains the stages, the accuracy checks and how to compare two versions of the reconstruction.

## Tests

Run the tests with the Python in `.venv`:

```bash
python -B -m unittest discover -s tests -p "test_*.py"
python -B tests/verify_app.py
```

The first command checks the reconstruction and the app on small synthetic data and on the stored events. The second one starts the server and drives the interface in a headless browser, on copies of the committed events. It needs a Git clone, Node.js and Chrome, Edge or Chromium. It skips the checks that decode video, because the original clips are not in the repository.

## Limits

- Apex Hunter was built and tested with one car, a 2024 Tesla Model 3 Long Range with HW4 cameras. Other models have not been tested.
- The car dimensions and the camera models in the code are for that car. Cone positions, gate times and cone clearances depend on them.
- The power estimates use a fixed car mass of 1850 kg.
- The cone detection looks for orange cones by colour.
- Run times come from the recordings. They are not official times.
- The app was tested on the three events above, at two venues.

## Not affiliated

Apex Hunter is not affiliated with or endorsed by Tesla, Inc. The SEI field schema follows [teslamotors/dashcam](https://github.com/teslamotors/dashcam).

## Credits

The car on the race-day page is drawn with surfaces of our own. Its proportions were measured on drawings of [2024 Tesla Model 3](https://sketchfab.com/3d-models/2024-tesla-model-3-fd22be415215453693d67e33aa7812d0) by RBLXSupercars, which brandonleong28 shared under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/), and they were compared with photographs from Wikimedia Commons. The page loads [three.js](https://threejs.org) (MIT License) and the font [Archivo](https://fonts.google.com/specimen/Archivo) (SIL Open Font License).

## License

The code is under the MIT License ([LICENSE](LICENSE)). The demo event data and the screenshots in `docs/images` are under CC BY 4.0 ([LICENSE-DATA](LICENSE-DATA)).
