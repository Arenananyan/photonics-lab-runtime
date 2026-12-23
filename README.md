# PhotonicsAI Autonomous Lab

Control the local lab from Codex chat in English or Armenian. One MCP server coordinates two cameras, a printer-based XYZ stage, four pump outlets on one Arduino Nano, and an AvaSpec detector. Review the route and instrument settings in chat, then approve that exact revision once. A local worker runs the approved steps and saves evidence after the chat closes.

## Project co-authors

[Aren Ananyan](https://github.com/Arenananyan) and [Yerem](https://github.com/haknuza).

## Start on another computer

Clone this repository on the computer connected to the instruments. These commands install the runtime in a local environment, register the Codex plugin and start an offline simulation.

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -e .
codex plugin marketplace add .
codex plugin add photonics-lab@photonicsai-lab
.\.venv\Scripts\python start_lab.py
```

On macOS or Linux use `python3 -m venv .venv` and `.venv/bin/python` for the two Python commands after that. Keep the server running. In a new Codex chat select **Photonics Lab** and ask “Show the 785 nm Raman SOP and tell me which mode I’m in.”

For the same equipment, follow the [matching bench setup](examples/matching-bench/README.md). It includes the outlet heights, tool shifts and a two-camera A–D reference. The starter uses port 8876 for the plugin. New installations begin with motion and dispensing disabled.

## Run the simulation

Use Python 3.12 or newer on the same computer as Codex. These PowerShell commands start an offline replay with synthetic equipment.

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -e .
.\.venv\Scripts\python -m lab_runtime --mcp-only --mode simulation --scientist replay --port 8876 --data .lab-data/desktop-simulation
```

On macOS or Linux use `python3` and `.venv/bin/python`. Keep the service running. Only one service can listen on port 8876. Use separate data directories for hardware and simulation. For adaptive experiments with a signed-in Codex CLI, omit `--scientist replay`.

## Use the lab in Codex desktop chat

Install the Photonics Lab plugin from the repository root in a second terminal.

```sh
codex plugin marketplace add .
codex plugin add photonics-lab@photonicsai-lab
```

Select **Photonics Lab** in a new Codex chat. Ask for the action directly in English or Armenian. The service labels simulated and hardware results. A basic request needs no preliminary connection scan.

| Ask in chat | Direct tool |
| --- | --- |
| What can I ask for? | `lab_commands()` lists installed tools by group. Add `category="cameras"` or `search="pump"` and `details=true` for parameters. |
| Open live cameras | `live_camera_view(open_browser=true)` opens the viewer on the lab computer. Without the flag it returns the link. |
| Where is the printer head? | `printer_position()` reads the current XYZ directly. `printer_status()` reports position, limits, homed axes, motion state and mesh. Display readings expire in five seconds. `refresh=true` bypasses this cache. Physical actions always recheck live state. |
| Show connections and help me connect the printer | `show_lab_connections` gives a visual guide and a text summary. `discover_lab_devices` lists unassigned candidates on request. |
| Show the raw camera views | `camera_view()` captures two unedited frames. `camera="1"` or `"2"` displays one. `source="latest"` returns an archived pair without hardware access. |
| Find the glass and droplets | `camera_view(detect="droplets")` registers and measures a fresh pair. If measurement fails, it still returns the originals. Other options are `glass` and `markers`. |
| Give me the shifts at two points | `tool_positions` converts ordered bed XY points for the nozzle, four pumps and Raman spot. Missing working Z remains unknown. |
| Raise the head 5 mm, printer only | `preview_jog(dz=5, without_nano=true)` requests the speeds and previews the relative move. `preview_head_move` accepts absolute coordinates. |
| Show both cameras, clear the mesh and go home without the Nano | `preview_home` combines fresh photos with one review of a stationary mesh unload and travel. |
| Unload just the active bed mesh | `preview_mesh_clear` previews a stationary operation. No movement or recalibration occurs. |
| One drop from pump 2 at each point, then photos | `preview_dispense` takes ordered bed XY points, optional timed power and seconds, and `photos="after_last"` or `"after_each"`. It returns home. |
| Record raw detector spectra at these XYZ points | `preview_raman_points` collects laser-off readings and returns home. Use `get_raman_sop` for supervised sample measurements. |
| Show the 785 nm procedure | `get_raman_sop()` gives ordered instructions. Pass a run ID for its checks, results and next action. |
| Show my latest spectrum | `read_spectrum()` selects the latest recorded detector scan. `read_avasoft_spectrum()` selects the newest saved export. |
| How is the run going? | `run_status()` follows the active or latest run. Set `wait_seconds` up to 20 on it or `approve_revision` to wait for a result. `inspect_experiment` returns the complete journal. |
| Stop the current experiment | `stop_current_run()` targets the current reservation. `control_experiment` selects a specific run. `all_pumps_off` requests a pump stop. |

### Direct commands

A lab chat uses the installed MCP tools. If the requested operation is unavailable, report the reason. Software maintenance is a separate task. Do not run shell commands or change a device profile to get through a blocker.

| Request | Tool |
| --- | --- |
| Check only one instrument | `printer_status`, `pump_status`, `camera_status` or `raman_status`. Use `list_pump_ports`, `list_cameras` or `list_spectrometers` for targeted discovery. |
| Find tip positions over the bed | `tool_locations` converts a supplied or live printer pose to tool XY. `calibration_summary` gives shifts, heights and speed limits. |
| Move to Z5 and keep X and Y | `preview_move_axes(z=5)`. Use `preview_waypoints` for several nozzle or Raman positions and a return home. |
| Change a pending move | `revise_motion_preview` takes the exact run ID and revision. Change the destination, jog, isolation, speeds or mesh unload. Review the new revision before approval. |
| Position without dispensing | `preview_pump_position`, `preview_camera_position` or `preview_raman_position`. |
| Dose in order at the same point | `preview_pump_sequence(target_xy=[100,100], channels=[1,4])` previews one drop per listed channel. Repeated numbers mean repeated drops. Use `preview_cycle` for different timed doses. |
| Find A–D or measure glass | `detect_markers`, `detect_glass` and `detect_droplets` return annotated measurements where available. `pixels_to_bed` and `bed_to_pixels` use the marked plane of a saved pair. |
| Visit a numbered droplet | `preview_target_move`, `preview_dispense_on_droplets` and `preview_raman_on_droplets` use an exact saved pair. Supply selected matched IDs and the original traces if used. Confirm unchanged slide placement and verified heights. |
| Follow an experiment | `reservation_status`, `show_run_review`, `experiment_events`, `experiment_report`, `list_camera_captures` and `list_spectra` read the journal. |
| Pause, resume or cancel | `pause_current_run`, `resume_current_run` or `cancel_preview` for an exact pending revision. `preview_repeat` asks for new settings and a new approval. |
| Stop a device | `stop_pump` targets one channel. Interrupting a dose requests all outputs off. `stop_motion` and `stop_spectrum` apply to the matching step of a lab run. Active motion interruption requests printer emergency shutdown. Check the acknowledgement and inspect interrupted actions. |
| Analyze saved spectra | `spectrum_peaks` ranks local maxima by prominence in recorded samples. `convert_raman_axis` converts wavelength to shift or back using known excitation. |

### Live browser view

Open the [local viewer](http://127.0.0.1:8876/live) on the lab computer. Click **View lab pair** to show the two commissioned cameras together. This button appears when the hardware service has two distinct camera IDs. It uses the lab driver and sends the two views to that tab over loopback. No microphone or video recording is involved. `live_camera_status` reports the number of pairs sent. Use **Stop cameras**, close the tab or call `stop_live_cameras` before taking a measurement or photo. Only one tab can hold the assigned pair. A camera-dependent experiment and the viewer cannot take the devices from each other.

The Windows driver uses the two assigned A4Tech PnP IDs. The macOS driver uses AVFoundation camera IDs. For the Linux live viewer set `LAB_CAMERA_1` and `LAB_CAMERA_2` to distinct V4L2 device paths, preferably stable links under `/dev/v4l/by-id/`. Live view targets 720p for responsive paired monitoring. The FPS readout measures frames displayed after the first image arrives. If your viewer is already open during an update, stop both cameras and refresh the page to load the new viewer. Use the capture and measurement tools for time-stamped experiment evidence.

For other cameras, choose **Setup** or share the single [Photonics Live HTML file](lab_runtime/mcp_ui/Photonics%20Live.html). The standalone file can run without the service. Click **Start cameras**, grant access and confirm two distinct sources. Some browsers show one device in the first permission prompt. Use **Connect camera 2** if needed. Click **Start live view**. Select **Off** for a single view. The browser picker can access real local video even in a simulated lab. Its streams can only be released in the tab. The brightness control affects the display only.

### Move with only the printer

Ask “Move the nozzle to X100 Y100 Z20 with only the printer, XY 30 and Z 10 mm/s.” For a relative move, ask “Lift the head 5 mm without the Nano, XY 30 and Z 10 mm/s.” No camera, pump or spectrometer connection is required. A missing Nano never silently changes a normal move into an isolated move. For a read-only check, use `check_experiment_readiness(task="move", without_nano=true)` without creating an experiment.

You can leave the Nano connected by USB. Ask "Move the head to X100 Y100 Z20 without using the pumps, XY 30 and Z 10 mm/s." Use `without_nano=true` for printer-only home, jog, axis moves, camera positioning, nozzle or Raman positioning, waypoints, circles and motion-only cycles. The move does not scan serial ports, open the Nano or send pump commands. An active Nano serial session, pump pulse or instrument desk still prevents the move.

Disconnect power from all four pump motors and check the entire path before approving the exact route. USB presence cannot establish motor power. This mode cannot dispense or acquire a spectrum. Refresh an unapproved preview after a service restart. Ordinary runs keep their usual interlocks.

**One approval per path.** Use a single `preview_waypoints` for ordered XYZ points or `preview_circle` for a circle. The service checks the full path before approval. Open and closed paths use the same continuous motion planner. In `preview_waypoints` and `preview_cycle`, adjacent moves of one tool at a fixed Z of at least 20 mm share one printer program. Set `continuous=false` for individual move stops. Height or tool changes, clearance moves, home and instrument actions retain their own checks. A changed route requires a new review. The operator confirms the isolated pump power and clear path in the same approval form. Use `revise_motion_preview` to change speeds or isolation on a pending dry path. If blocked, keep the route together and resolve the reported issue. Do not send one request per point.

**Before physical motion**, check locally that laser emission is off or no laser is installed. In the `approve_revision` form, confirm that check and approve the exact route together. Keep emission off throughout the route, including the return. An unchecked box leaves the run pending. The confirmation applies to this revision and service session. Resuming paused travel requires a fresh check before continuing from the saved step. The `laser_off_review` in `run_status` records what the operator reported. MCP cannot verify or switch off the physical beam.

This `preview_circle` example visits the center, traces a continuous circle at Z200 and finishes on the rim.

```json
{
  "center_xyz": [100, 100, 200],
  "radius_mm": 30,
  "visit_center": true,
  "speeds": {"xy_mm_s": 30, "z_mm_s": 30},
  "without_nano": true,
  "return_home": false
}
```

The first rim point is X130 Y100. The default direction is counterclockwise. Set `clockwise=true` for the other direction. The default 96 straight segments share one printer program with one final wait. Set `segments` to choose 3–97. The controller can adjust speed through turns. Continuous circles require absolute Z of at least 20 mm to preserve travel clearance. A same-height straight approach to the rim runs in the same program. A requested center visit can run in that same program. Height changes and the return home keep separate checks. The watchdog monitors the printer during the trace. The default return home is still enabled unless a dry route explicitly requests `return_home=false`. Pump, camera and spectrum actions cannot opt out of their normal checks or return home.

To dedicate a service to isolated operation, launch with `LAB_PRINTER_ONLY=1`, `LAB_PUMP_PORT` unset, and both `LAB_ALLOW_DISPENSE=0` and `LAB_ALLOW_MANUAL_PUMP=0`. Keep pump power physically disconnected for that session. The printer still requires a working motion connection, homed axes and motion permission.

The combined home request in chat corresponds to one `preview_home` call with these example inputs.

```json
{
  "speeds": {"xy_mm_s": 30, "z_mm_s": 10},
  "without_nano": true,
  "include_camera_view": true,
  "clear_saved_mesh": true
}
```

The two photos are taken at the current position. The camera option defaults to off. Home means the lab position X100 Y222 Z200 mm. This action does not perform firmware homing. When explicitly requested, the preview includes unloading an active saved mesh. Approval binds the mesh identity, initial pose, waypoints and speeds. The watchdog checks the saved profile and stationary position, then the service recalculates the route after unloading. A mismatch prevents travel. No profile is deleted. No new approval is needed when the planned preparation and route still match.

**Try a combined sequence in simulation.** Ask “Use one droplet from pump 2 at X100 Y100, take a photo from each camera, position the Raman head there at Z5, record one spectrum at 100 ms, then go home.” Supply the speeds and droplet settings for the current experiment. The following is a simulation example of the inputs Codex sends to `preview_cycle`.

```json
{
  "steps": [
    {"action": "droplet", "channel": 2, "target_xy": [100, 100]},
    {"action": "camera_pair"},
    {"action": "spectrum", "target_xyz": [100, 100, 5], "integration_ms": 100, "averages": 1},
    {"action": "home"}
  ],
  "speeds": {"xy_mm_s": 10, "z_mm_s": 5},
  "droplet_settings": {"2": {"material": "Simulated water", "power_pct": 50, "seconds": 1}}
}
```

The local endpoint is `http://127.0.0.1:8876/mcp/`. The service exposes MCP and the standalone viewer at `/live` by default. The optional `--with-dashboard` switch exists for older installations. There is no website step in the chat workflow.

### Preview and approve a run

Ask for a preview of pump 1 at 50% for
5 seconds at your specified bed coordinates, followed by pump 4 at 100% for
10 seconds at the same point. Give the printer's XY travel speed and Z travel
speed in mm/s for this run. The plugin asks for any missing speed before
preparing the preview, including when repeating an earlier experiment. The
runtime checks the device limits and displays both speeds, the route and dose
for each step, and the final return home. Each repeat gets its own preview
and approval. Earlier runs retain their recorded routes. A blocked plan lists
the settings or hardware that need attention. Use `approve_revision` and confirm the physical plan in the MCP form. If a client cannot show the form, the revision stays unapproved. Keep the lab service running while the experiment executes.

Before every new dispensing experiment, including a repeat, the desktop
plugin asks about each participating pump separately. Give its material,
power percentage for one droplet, and pulse duration in seconds for one
droplet. The [English and Armenian glossary](plugins/photonics-lab/skills/plan-experiment/references/lab-terms.json)
defines these questions. The answers belong to the current experiment.

For “one droplet from pump 1 at X0 Y0,” the corresponding step is
`{"action":"droplet","channel":1,"target_xy":[0,0]}`. The preview resolves
its pulse from pump 1's answers for this run. For a specifically timed pulse,
the preview keeps the requested power and duration and lists its settings
alongside the per-pump material and one-droplet calibration.

For an individual instrument task, ask for the tool coordinates at a bed
point (`calculate_tool_coordinates`), a head movement preview
(`preview_head_move`), or a timed pulse (`preview_pump`). A pulse with
`target_xy` uses the reviewed route to position the outlet and return home.
A current-position pulse requires standalone pump operation to be enabled.
Each executable movement or pulse goes through the same
`approve_revision` review. Ask for a raw camera pair (`capture_camera_pair`)
to see the current view, a registered pair (`capture_registered_pair`) for
measurement, or glass and drop detection (`inspect_slide`).

For a brighter or repeatable raw view on Windows, use `camera_view(exposure_log2_s=-7)` for 1/128 second, for example. The device must support the setting. Both cameras are checked before the level is saved. Increase the value by one to double exposure time. A plain `camera_view()` reuses the last verified settings without another reduction.

When the slide is overexposed, `camera_exposure_status` reads the controls
available on each assigned camera while the lab is idle. Ask to lower both
cameras by one stop, or specify 1–4 stops. On Windows, `set_camera_exposure`
applies that relative adjustment and returns a fresh pair with manual exposure
readback from both assigned cameras. Subsequent raw captures reapply those
settings. Review the images and readback before adjusting again.

### Measure droplet targets from a camera pair

Ask Photonics Lab to locate the glass and droplets in a fresh camera pair.
The read-only `measure_camera_targets` tool takes the run ID and capture ID
from `capture_camera_pair`, `set_camera_exposure` or a completed `camera_pair` cycle step and attempts automatic
measurement. When the pair needs visual review, use `glass_corners_px` for
the four slide corners in perimeter order in each full-resolution original.
For `droplet_rims_px`, trace 12–16 points around each corresponding droplet's
outer rim in each view. Supply original pixel coordinates in capture order.
The tool checks A–D in both frames and reports the glass center, matched
droplet centers in bed XY millimetres, and the distance between the two
camera estimates. Candidates with insufficient evidence stay in review.

For a dispensing run, send the matched bed coordinates, this run's pump
settings and movement speeds to `preview_cycle`. The device profile supplies
the outlet shift and verified working Z. Review the route and pulse at each
target and approve that revision once. A site-specific Z applies at its
recorded coordinates. [Outlet height and site setup](lab_runtime/hardware/README.md#instrument-commissioning)

**Recalibrate the existing A-D bed map.** With the printer stationary at the
camera pose, take two consecutive raw pairs using `camera_view`. Keep all four
dots visible. Call `calibrate_cameras()` to review the fit from the earlier
pair and the independent check on the later one. Verify the A-D labels and
physical coordinates in both views. To save a requested recalibration, call
`calibrate_cameras(confirm_revision=...)` with the exact `proposed_revision`.
The tool refuses stale reviews, an occupied lab, ambiguous dots, camera swaps
and a failed second view or capture. It keeps the previous JSON beside the
active profile and reuses the original templates. Check a fresh pair with
`detect_markers` after saving. The reported repeat error measures consistency
between captures. It does not establish absolute accuracy or sample height.
Calibration sends no device commands and never authorizes movement.

#### Set up your own camera calibration

Place this bench's `bed-plane.json`
and its template PNG under `target-calibration/` in the hardware service's
data directory. You can also set `LAB_TARGET_BED_PROFILE` to the absolute
JSON path and keep the PNG beside it. Keep the local frames, camera IDs and
calibration files on the computer attached to the instruments.

To prepare the pair of files, capture the marked bed at 1920 × 1080 with
both assigned cameras and identify the centers of the four physical marks.
In the JSON, set `image_size` to `[1920,1080]`, list the two `camera_ids`
in capture order, and add four `anchors` in A, B, C, D order. Each entry
has `mark`, the measured bed `xy_mm`, and the two original pixel centers
`first_px` and `second_px`. For the 200 mm square, use A (0,0), B (200,0),
C (200,200) and D (0,200). Set `mark_templates` to the sibling PNG filename.
For this grayscale 76 × 38 PNG, crop a 19 × 19 pixel tile around each mark's
rounded center. Arrange the four columns A–D and the two rows in camera order.
Check registration on a second capture before using the coordinate map.

### Share the desktop plugin

Share the repository link with your colleague. After cloning it and installing
the runtime, they can run the two plugin installation commands above on their
computer. To try the plugin with simulated instruments, start the replay
service on the port the desktop plugin uses.

```sh
python -m lab_runtime --mode simulation --scientist replay --port 8876 --data .lab-data/desktop-simulation
```

The plugin connects to the service running on that computer. Access to a
shared physical bench requires a separate authenticated operator connection.

### AvaSoft 8 and detector spectra

Use `avasoft8_status` to check the desktop application, USB detection and recording folders separately. The Windows service looks for `avasoft8.exe` in the AvaSoft8 desktop folder, including a nested AvaSoft8 folder. For a custom installation, set `LAB_AVASOFT8_EXE` to the absolute executable path. To allow `open_avasoft8`, check the installed software's provenance and set `LAB_AVASOFT8_SHA256` to the verified executable fingerprint in the local launcher. The tool accepts no arbitrary command or path. It opens the native program only on request while the bench is idle. AvaSoft may hold the detector until its session ends.

**Plot saved files.** Put recordings under `Documents/AvaSoft`, `Documents/AvaSoft8`, or the service's `avasoft` data folder. Set `LAB_AVASOFT_DATA` to include one more absolute directory. Simulation reads only its own data folder. Omit the file ID for the newest saved export, or choose a file ID from `list_avasoft_spectra`. Ask `read_avasoft_spectrum` for the displayed file, the trace and optionally the scan (1-based, defaults to last). The reader accepts labeled ASCII scope/Raman tables, AvaSoftX scope CSV exports and single-channel AVS82/AVS84 containers with four float arrays. The maximum input size is 32 MiB per file.

For native RMN8/RMD8 confirm the stored axis in nm or Raman shift in cm⁻¹. The default trace is the stored scope channel. Select `dark_corrected` to subtract the stored dark trace. For unsupported native or multi-channel files, use **File → Convert File To → ASCII** in AvaSoft 8 with headers and one channel. Imported data retains its source, file hash and scan number. The service never treats a saved file as a fresh acquisition.

**Acquire a spectrum.** The Windows service uses a compatible 64-bit AvaSpec SDK, normally `C:\Program Files\AvaSoftX\avaspecx64.dll`. Set `LAB_AVASPEC_DLL` for another verified absolute DLL path. A 32-bit AvaSoft 8 installation can coexist with this 64-bit driver. Release the detector in any application holding it.

**For 785 nm Raman measurements** follow `get_raman_sop()` in English or Armenian. Review the lens and holder, local safety checks and actual detector settings. For a shielded dark use `preview_spectrum` with `raman.role="dark"`, the holder and fitted working distance. One revision covers three settling readings and one saved dark. Check the residual and saturation with `read_spectrum`. For a stationary sample use `raman.role="sample"` with the same settings and its `dark_run_id`. An ordinary background cannot replace the dark.

The software keeps the raw CSV and writes a separate corrected CSV only for compatible, unsaturated data. Use `read_spectrum(trace="raw")` for original counts. After a hardware sample the trained operator verifies emission off locally and reports the outcome via `finish_raman_measurement`. Neither detector acquisition nor stopping software can switch off this laser. Physical laser control and autonomous focus sweeps remain unavailable.

For raw readings with emission off, use `preview_spectrum` without a Raman role at the current position, or a `spectrum` step with sample X/Y and verified absolute printer Z in a cycle. Confirm integration time in ms and averages. Specify the USB serial when multiple devices are present. The service binds that serial to the preview and rechecks it before acquisition. Each reading is limited to 1–100 averages and at most 60 seconds of total integration.

Approve the exact revision. After acquisition use `read_spectrum` to show the plot and saturation count. Set `include_samples` for the arrays. Each output CSV is checked against the journal hash. The detector records wavelength and counts. Supply a verified `excitation_nm` only to calculate the Raman shift. Neither a detector reading nor a positioning move turns on a laser. Verify focus and detector performance on the actual instrument before interpreting measurements.

### Check the laser USB cable and rehearse a scan

Use `lcu_status` to distinguish the IPS package, installed Windows app and USB evidence. The [LCU and per-object focus guide](lab_runtime/raman-focus.md) covers the optional supervised GUI, offline rehearsal and matched measurements. The service never installs drivers, changes voltage or toggles physical emission.

On the 64-bit Windows hardware service, ask “Find the saved laser adapter” for `lcu_visa_status()`. It follows the saved USB identity across COM number changes without opening a serial port. The separate [connect_lcu diagnostic](lab_runtime/raman-focus.md#check-the-hardware-connection) opens one receive-only session after the operator verifies physical power isolation and the NI MAX port binding. It closes the session automatically. Neither tool switches the beam or sets power.

For a [supervised focus search](lab_runtime/raman-focus.md#compare-supervised-measurements), give MCP a starting relative power, an optional list of other settings to consider and cleared printer heights for each object. The planner compares equal-power scans and can propose a new trial after a weak result. The operator applies the physical setting independently, reports the observed value and confirms emission off in MCP. An interrupted sample also requires a shutdown check.

Ask “Rehearse laser controls offline” to check a sequence of `set_power`, `on` and `off` with `rehearse_lcu_controls`. This calculation works on either service and never opens a device, creates an experiment or changes a setting.

Ask “Simulate the last saved virtual COM recording and show the marked actions” for [`simulate_lcu_capture`](lab_runtime/raman-focus.md#simulate-a-saved-virtual-com-recording). It plots the observed transitions in memory, with a separate indication if the model was still active at the last read. It cannot validate a physical command or send a recording to a port.

To generate a new signal from virtual panel settings, use [`simulate_lcu_signals`](lab_runtime/raman-focus.md#simulate-the-lcu-panel). The inputs are video time, toggle state and raw slider index. You can optionally compare the predicted values against an existing recording. The tool is offline in both service modes.

Ask “Read the laser controller ID on COM10” to call `read_laser_controller_id(port="COM10")`. This read-only tool checks the operating system's USB inventory. It never opens a serial port, sends bytes, requests a measurement or reserves the lab. On other platforms use the exact port name from `laser_status()`.

When the data directory contains a local `laser-label.json`, the tool compares the current USB vendor ID, product ID and serial against the recorded adapter. Omitting `port` locates the unique matching adapter even if its port number changed. A missing, ambiguous, reassigned or pump port cannot inherit a label. The optional record below is an example. Use the exact `adapter_id` from a confirmed cable check and the identifiers printed on the unit.

```json
{
  "adapter_id": "0403:6001:EXAMPLE",
  "manufacturer": "Example Lab",
  "model": "EXAMPLE-785",
  "product": "Example Raman",
  "serial": "00007"
}
```

`controller_label` comes from this local inventory record. A match cannot detect a swapped controller behind the same adapter. The electronic `controller_id` and `firmware_id` remain null until a verified readback exists. Emission and interlock state remain unknown. A label match grants no permissions.

`laser_status()` reads USB descriptors without opening a serial port. Use `laser_status(adapter_id="…")` with a previously matched adapter ID to find its current port, even if the operating system renumbered it. A match identifies the USB adapter only. The controller identity, emission and interlock state remain unverified.

For a first cable check, a trained operator must first shut the laser down locally. Start `identify_laser_controller(port="COM10")` with the actual candidate port. Keep the rest of the hub unchanged. After the operator disconnects only that USB data cable, pass the returned `check_id` to `identify_laser_controller`. Call it with the same ID again after reconnection. The check expires in five minutes. Only a unique matching adapter can return `cable_matched`. No device assignment is saved.

**Simulation only.** Try `preview_laser_spectrum(controller_id="SIM-LCU-785", power_pct=25, integration_ms=50, averages=2)`. This example simulates 100 ms of exposure. For a positioned scan in `preview_cycle`, use a spectrum step like this one.

```json
{
  "action": "spectrum", "target_xyz": [100, 100, 15],
  "integration_ms": 50, "averages": 2, "excitation_nm": 785,
  "laser": {"controller_id": "SIM-LCU-785", "power_pct": 25}
}
```

Review the exact revision before `approve_revision`. Each simulated exposure is limited to one scan at its reviewed position. The journal records the simulated settings and final state with the synthetic spectrum. Use `read_spectrum` for the result.

For a stationary **simulation** with several power levels, use `preview_lcu_sequence(powers_pct=[10, 30, 20], integration_ms=100, averages=2)`. Review and approve the whole list once. Each reading ends with simulated emission off. An optional `stop_at_counts` ends the sequence early when the peak reaches the target. Use `stop_lcu_sequence(run_id, revision)` to stop that simulation. See the [LCU guide](lab_runtime/raman-focus.md#review-an-lcu-sequence-in-simulation) for the record format and hardware limits.

To test a broken USB connection in simulation, add `simulate_usb_loss_at_scan=2` to that preview. If reached, the interrupted scan and all later scans are skipped. The report retains completed readings and marks the beam state unknown.

**Hardware mode blocks the entire request before reserving equipment if it includes laser control.** The [Avantes manual, §5.1](https://www.avantes.com/content/uploads/2022/02/021023-785nm-Integrated-Raman-Probe-Operation-Manual.pdf#page=10) covers the LCU graphical application. The legacy IPS source shows that the last setting can persist after communication loss while the controller remains powered. Its heartbeat cannot verify emission or interlock state. The service has no verified independent cutoff or beam-off feedback. `preview_spectrum` operates the detector only. `stop_spectrum` cannot switch off a physical laser.

### Find the best measured Z for each Raman target

Use `calibrate_raman_z` and `estimate_raman_z` for a local stereo starting estimate. Supply the verified absolute printer Z when available. `plan_raman_focus` evaluates one object’s saved readings and recommends only individually cleared heights. `rehearse_raman_autofocus` plots the adaptive search in simulation. See the [measurement workflow](lab_runtime/raman-focus.md#compare-supervised-measurements).

`preview_raman_focus` rehearses a complete automatic sweep with one approval in **simulation**. Physical sweeps are blocked before reservation or movement. No manual laser operation or detector-only scan is substituted. The [IPS integrated probe page](https://ipslasers.com/integrated-raman-probe/) does not supply an LCU download. The HPU software offered for other IPS modules has no verified compatibility with this controller.

For example, ask Codex to simulate two objects at different heights and show both focus curves. These inputs are synthetic test data. Always get individually verified absolute Z heights for each object and fresh XY and Z speeds for each run. The lens working distance is a separate quantity.

```json
{
  "sweep": {
    "targets": [
      {"name": "Slide A", "target_xy": [100, 100], "verified_z_mm": [11, 10.5, 10, 9.5, 9]},
      {"name": "Slide B", "target_xy": [120, 100], "verified_z_mm": [11.5, 11, 10.5, 10, 9.5]}
    ],
    "settings": {
      "integration_ms": 50, "averages": 1, "excitation_nm": 785,
      "laser": {"controller_id": "SIM-LCU-785", "power_pct": 25}
    }
  },
  "speeds": {"xy_mm_s": 10, "z_mm_s": 10}
}
```

1. Review the heights, probe offsets, printer route, exposure settings and return home. The planner visits only listed heights from highest to lowest within each target. Travel clearance moves have no acquisition.
2. Call `approve_revision` once for that exact plan. The worker verifies each stationary pose and detector setting. It finishes each simulated exposure and confirms the off state before moving again. Interrupted acquisitions stop the sweep.
3. Check `run_status` and call `read_raman_focus(run_id)` for the per-target graphs and quality flags. The worker returns home after the last acquisition. It never moves to a newly calculated height on its own.

For a known sample feature, give the target a `band_cm1` interval. Otherwise the analysis selects a common peak from the median of the smoothed, noise-scaled spectra within 200–3000 cm⁻¹. To subtract a glass signal, include a separate blank target in the sweep and set `sweep.glass_reference` to its name. The blank must cover every sample Z. Unassigned peaks may originate from the substrate.

The score compares the same local peak height above a linear baseline at every Z, divided by a robust noise estimate from second differences. The screening thresholds are heuristics. A recommendation needs at least three distinct heights, a signal-to-noise ratio of at least five at two heights, and an interior winner whose runner-up scored below 90% of the maximum. Saturation, uncertain positions and boundary maxima prevent a recommendation. Any reported Z is a measured point. The software does not extrapolate beyond the reviewed range.

For earlier stationary scans at one unchanged location, `compare_raman_focus` accepts a target `name`, a list of `scans` containing `run_id`, `z_mm` and optionally `spectrum_id`, plus an optional `background_run_id`. The tool checks the saved files, detector settings and wavelength grid. A two-height comparison can identify the stronger signal but cannot establish an optimum. Archived data without recorded position and exposure feedback remain descriptive.

## Scientific and device boundaries

- **Scientist.** A LangGraph workflow routes planning and interpretation to a structured model provider. Codex is the default. The model sees the goal, capabilities, observations, answers, and plan. Device commands and coordinate calculations live in checked driver code.
- **Runner.** One local worker holds the equipment reservation and claims each physical step durably before dispatch. The SQLite journal and captures live in `~/Library/Application Support/PhotonicsAI Lab Runtime/<mode>/` by default. Use `--data` for a separate installation. Offline, replay and live runs retain their provenance.
- **Equipment.** The Executor calls private device MCP tools for status, preview, capture, movement, dispensing and stop. Printer motion, Nano protocols, and registered stereo optics are bundled here. Each physical resource has one owner. Approval covers the exact ordered actions, doses and reviewed routes. Changing the physical inspection target creates a new revision.
- **Measurement.** The empty-slide reference precedes the dose. First evidence of a deposited drop bounds time zero between the earlier empty frame and the first matched deposit. Elapsed time is an interval. Subsequent footprints are checked against the same slide and first observed center. Missing or ambiguous boundaries retain both source frames and contribute no accepted area. An off-target landing can be observed from the stationary cameras. To move to it, request and approve a revised travel-height inspection route.
- **Recovery.** A scheduled wait resumes from SQLite. A physical action with an unknown outcome holds the reservation until the operator records an inspection and closes that run. The system never automatically repeats a dose with an unknown outcome. Pause during active printer movement may require emergency shutdown and printer recovery.
## Commission the lab equipment

### Windows connection checks

Install the runtime in a Python 3.12+ virtual environment. In PowerShell, set
`$env:SSH_HOST` to the printer's LAN address and `$env:LAB_PUMP_PORT` to the
identified Nano COM port. Start the local service from the repository.

```powershell
.\.venv\Scripts\python -X utf8 -m lab_runtime --mcp-only --mode hardware --port 8876 --data .lab-data/hardware
```

Ask Codex to check connections. Use `start_printer_sign_in` if the printer requires SSH. Install PuTTY Plink, verify the host fingerprint in the Windows console and sign in there. Keep that console open. Never paste credentials into chat. Live XYZ telemetry alone does not authorize motion.

Connect the Nano by USB and close any serial monitor that holds the port. The status report shows the actual firmware and channel count. Connect both external A4tech cameras, use `discover_lab_devices` to match their IDs to the physical cameras and configure `LAB_CAMERA_1` and `LAB_CAMERA_2` in calibration order. Use `camera_pair` in Windows cycles. The `capture` step requires the registered macOS stereo driver. See [hardware setup](lab_runtime/hardware/README.md) for motion and dispensing settings.

### Lab Mac

Configure the registered cameras and their bed calibration, the authenticated printer connection, the identified Nano port, and the measured outlet working height. The hardware and optics notes describe the environment variables and how measurements are obtained. [Equipment setup](lab_runtime/hardware/README.md) · [Stereo camera setup](lab_runtime/vision_vendor/README.md)

Run hardware commissioning on a distinct port to keep it separate from the default simulation:

```sh
.venv/bin/python -m lab_runtime --mcp-only --mode hardware --port 8876
```

1. Inspect hardware status and `capture_registered_pair` at the calibrated camera pose. Verify identities, framing and the slide, and compare against the live bench.
2. Call `preview_pump_off_rehearsal`, inspect both physical routes, and approve the rehearsal. It cannot dispense.
3. Request the drying-drop experiment. Verify its outlet, working height, slide, paths, and single-dose preset in the physical setup before approving that run. Nano protocol acknowledgement alone establishes neither delivered volume nor motor rotation. Confirm deposition from the images.

## Verification

```sh
.venv/bin/python -m unittest discover -s tests -v
node --test tests/test_connection_app.cjs tests/test_browser.cjs tests/test_live_camera.cjs
```

The Python suite covers durable recovery, plan revision checks, signed device previews, one-shot dosing, reference/footprint evidence, and MCP. It replays archived two-drop, three-drop, blank-slide, and reflection captures, plus synthetic drying trajectories. The MCP App test renders a simulated chat and checks the paired images. The compatibility test uses Playwright and Chromium with a temporary service and data directory. Install those dependencies to enable it. It exercises a closed tab, a separate MCP client, bilingual views, reports and equipment checks. The default test suite sends no commands to physical instruments.

### Lab Mac verification, December 16, 2026

- The signed-in Codex Scientist completed an accelerated four-observation simulation. It requested intervals of 10, 5, then 4 seconds as the rendered drop contracted. A separate wall-clock simulation completed through the running website service and produced a downloadable footprint CSV. A separate Codex CLI session retrieved that completed run by ID through MCP.
- Chromium exercised English and Armenian views, closing and reopening the tab during a run, reading the same experiment through an independent MCP client, downloading a report, and approving a pump-off rehearsal. The Python suite also exercises stale approvals, unavailable devices, restart recovery, interrupted doses, and stereo fixture replays.
- The instrument workspace was exercised with a simulated printer and four-channel Nano. Tests cover the Armenian home command, timed reverse pumping, continuous control and stopping from the parent dashboard. A three-drop stereo replay exercises detection, signed Raman XY conversion and an approach preview.
- Raman acquisition remains unavailable on hardware. Archived images and synthetic data verify software behavior. Absolute footprint accuracy and drying dynamics require a physical reference measurement.
