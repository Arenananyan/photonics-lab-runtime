# PhotonicsAI Autonomous Lab

Control the local lab from Codex chat in English or Armenian. One MCP server coordinates two cameras, a printer-based XYZ stage, four pump outlets on one Arduino Nano, and an AvaSpec detector. Review the route and instrument settings in chat, then approve that exact revision once. A local worker runs the approved steps and saves evidence after the chat closes.

## Project co-authors

[Aren Ananyan](https://github.com/Arenananyan) and [Yerem](https://github.com/haknuza).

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

Select **Photonics Lab** in a new Codex chat. Start with “Show my lab connections and tell me how to connect missing equipment” or “Ցույց տուր սարքերի կապը” and verify the mode before requesting an experiment.

| Ask in chat | What the server does |
| --- | --- |
| Show connections and how to fix the printer | `show_lab_connections` shows labeled states, hardware or simulation, the current reservation and setup instructions. Hosts with MCP Apps show an expandable panel. Text works independently. |
| Find the Nano, cameras and spectrometer | `discover_lab_devices` lists local candidates, camera assignments and USB serials. It never assigns devices. |
| Can pump 2 reach this sample? | `check_experiment_readiness` checks device, permission, shift, height and travel prerequisites for a dispense. `preview_cycle` checks the full route. |
| Show both cameras | `capture_camera_pair` takes two fresh pictures on request. `view_experiment_images` shows a saved pair without taking new pictures. |
| Move the Raman spot over a slide | `calculate_tool_coordinates` resolves the shift. `preview_head_move` prepares a motion-only plan. |
| Plot the latest AvaSoft export | `list_avasoft_spectra` and `read_avasoft_spectrum` read saved files even when the USB detector is absent. |
| Review or stop a run | `inspect_experiment` returns its revision, journal and evidence. `control_experiment` supports pause, resume and stop. `all_pumps_off` requests a pump stop. |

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

The local endpoint is `http://127.0.0.1:8876/mcp/`. By default the service exposes only MCP. The optional `--with-dashboard` switch exists for older installations. There is no website step in the chat workflow.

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

**Set up your own camera calibration.** Place this bench's `bed-plane.json`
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

**Plot saved files.** Put recordings under `Documents/AvaSoft`, `Documents/AvaSoft8`, or the service's `avasoft` data folder. Set `LAB_AVASOFT_DATA` to include one more absolute directory. Simulation reads only its own data folder. Choose a returned file ID from `list_avasoft_spectra`. Ask `read_avasoft_spectrum` for the displayed file, the trace and optionally the scan (1-based, defaults to last). The reader accepts labeled ASCII scope/Raman tables, AvaSoftX scope CSV exports and single-channel AVS82/AVS84 containers with four float arrays. The maximum input size is 32 MiB per file.

For native RMN8/RMD8 confirm the stored axis in nm or Raman shift in cm⁻¹. The default trace is the stored scope channel. Select `dark_corrected` to subtract the stored dark trace. For unsupported native or multi-channel files, use **File → Convert File To → ASCII** in AvaSoft 8 with headers and one channel. Imported data retains its source, file hash and scan number. The service never treats a saved file as a fresh acquisition.

**Acquire a spectrum.** The Windows service uses a compatible 64-bit AvaSpec SDK, normally `C:\Program Files\AvaSoftX\avaspecx64.dll`. Set `LAB_AVASPEC_DLL` for another verified absolute DLL path. A 32-bit AvaSoft 8 installation can coexist with this 64-bit driver. Release the detector in any application holding it.

Use `preview_spectrum` for a stationary reading without motion, or add a `spectrum` step with sample X/Y and verified absolute printer Z to a cycle. Confirm integration time in ms and averages. Specify the USB serial when multiple devices are present. The service binds that serial to the preview and rechecks it before acquisition. Each spectrum is limited to 1–100 averages and at most 60 seconds of total integration.

Approve the exact revision. After acquisition use `read_spectrum` to show the plot and saturation count. Set `include_samples` for the arrays. Each output CSV is checked against the journal hash. The detector records wavelength and counts. Supply a verified `excitation_nm` only to calculate the Raman shift. Neither a detector reading nor a positioning move turns on a laser. Verify focus and detector performance on the actual instrument before interpreting measurements.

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
node --test tests/test_connection_app.cjs tests/test_browser.cjs
```

The Python suite covers durable recovery, plan revision checks, signed device previews, one-shot dosing, reference/footprint evidence, and MCP. It replays archived two-drop, three-drop, blank-slide, and reflection captures, plus synthetic drying trajectories. The MCP App test renders a simulated chat and checks the paired images. The compatibility test uses Playwright and Chromium with a temporary service and data directory. Install those dependencies to enable it. It exercises a closed tab, a separate MCP client, bilingual views, reports and equipment checks. The default test suite sends no commands to physical instruments.

### Lab Mac verification, December 16, 2026

- The signed-in Codex Scientist completed an accelerated four-observation simulation. It requested intervals of 10, 5, then 4 seconds as the rendered drop contracted. A separate wall-clock simulation completed through the running website service and produced a downloadable footprint CSV. A separate Codex CLI session retrieved that completed run by ID through MCP.
- Chromium exercised English and Armenian views, closing and reopening the tab during a run, reading the same experiment through an independent MCP client, downloading a report, and approving a pump-off rehearsal. The Python suite also exercises stale approvals, unavailable devices, restart recovery, interrupted doses, and stereo fixture replays.
- The instrument workspace was exercised with a simulated printer and four-channel Nano. Tests cover the Armenian home command, timed reverse pumping, continuous control and stopping from the parent dashboard. A three-drop stereo replay exercises detection, signed Raman XY conversion and an approach preview.
- Raman acquisition remains unavailable on hardware. Archived images and synthetic data verify software behavior. Absolute footprint accuracy and drying dynamics require a physical reference measurement.
