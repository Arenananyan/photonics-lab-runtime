# PhotonicsAI Autonomous Lab

A Mac-owned experiment service shared by the bilingual operator website and Codex. The first experiment follows the visible footprint of a single drying drop. A Scientist proposes an observation strategy and limits, then chooses when to sample, ask a question, or finish. The service stores images, measurements, decisions, and approvals independently of the browser.

## Project co-authors

[Aren Ananyan](https://github.com/Arenananyan) and [Yerem](https://github.com/haknuza).

## Run the simulation

Use Python 3.12 or newer and a signed-in Codex CLI. On the lab Mac:

```sh
cd '/Users/aren/Downloads/PhotonicsAI Lab/photonics-lab-runtime'
python3.13 -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/python -m lab_runtime
```

Open **http://127.0.0.1:8874/**. Choose the drying-drop example or enter a scientific goal. The preview shows the pump channel, power, duration, approach and return routes, and observation budget. Approve that revision. You can close the tab and inspect the same experiment later. The report includes the time interval in which deposition was observed, usable footprint estimates, uncertainty, and a downloadable CSV. Simulation results are labeled throughout.

The default Scientist uses the locally signed-in Codex CLI. To run reproducible offline tests or demos with a deterministic Scientist, use a separate data directory:

```sh
.venv/bin/python -m lab_runtime --scientist replay --port 8875 --data /tmp/photonics-replay
```

Open the [replay dashboard](http://127.0.0.1:8875/) to view this simulation.

To keep the simulation running across login sessions, stop any manually launched service on port 8874, then run `.venv/bin/python scripts/install_simulation_service.py`. The launch agent runs under the signed-in user. It can continue when the browser closes. The Mac must be awake to acquire a scheduled measurement. After a downtime, the journal retains actual acquisition times. To unload the service, run `launchctl bootout gui/$(id -u)/ai.photonics.lab-runtime-simulation`.

## Operate individual instruments

Open **All instrument controls** (Սարքերի բոլոր գործողությունները) from any run to use the previous Lab Agents workspace inside Autonomous Lab. **Preview home**, or the request `գնա տուն`, previews the saved printer position X 100, Y 222, Z 200 mm. The registered camera pose uses Y 222.94 mm. The movement preview shows the start, waypoints and speed before approval.

| Previous operator actions | Where to use them |
| --- | --- |
| Connect, select, reorder, refresh or stop cameras, adjust exposure and resolution, capture and download images | Camera panel in All instrument controls |
| Capture at the registered printer pose, verify marks, select matching pixels, triangulate a point and preview its approach | Stereo camera controls and the saved pair |
| Detect glass and individual drops, select a matched drop, show bed and Raman coordinates, preview a slide or drop approach | Detect glass / Detect drops on the dashboard, or slide inspection in the instrument workspace |
| Inspect printer status and position, set travel speed, preview an absolute XYZ move, go home, cancel or approve it | Dashboard or instrument assistant |
| Inspect firmware, select a pump and direction, set power and time, run until stopped, stop one channel or all channels | Pump controls in the instrument workspace. The dashboard also offers timed pulses and All pumps off. Available controls follow the Nano firmware. |
| Map each outlet's reach, align a pump over the glass, preview a water drop and confirm dispensing | Pump reach and dispensing controls beside the stereo images |
| Locate a cylinder, rehearse with the pump off, position the nozzle or probe, approve a pulse and return, or return without dispensing | Cylinder and Raman positioning workflows in the instrument workspace |
| Compare vessel heights and run the shorter-vessel demonstration, review and switch conversations, change language or theme | Run mode and chat sidebar in the instrument workspace |

The instrument session keeps its equipment reservation when you close its tab. On the dashboard, **Return to instrument controls** reopens the same session, and **End instrument session** releases idle equipment for the next experiment. Inside the instrument workspace, **Autonomous Lab ↗** also ends the session. The parent run journals commands and outcomes. Codex can open the same workspace through `open_instrument_controls`.

The simulator offers a three-drop slide, a marked cylinder, and the original cylinder. Slide and marked-cylinder views replay archived image regions at their registered pixel positions. Hardware uses the live cameras. For a machine-specific cylinder tool calibration or shorter-vessel profile, set `LAB_DESK_TOOL_PROFILE` or `LAB_DESK_EXPERIMENT_PROFILE` to the appropriate verified file. The saved Raman XY shift supports travel-height previews. Measuring a spectrum also requires the instrument and a verified measurement setup.

The workspace includes **Detect glass**, **Detect drops**, and a pump form in English and Armenian. Choose the channel, direction, power and duration, preview the pulse and approve its revision. The Nano times the pulse. **All pumps off** can interrupt it. Hardware manual control uses `LAB_ALLOW_MANUAL_PUMP=1` with the commissioned `LAB_PUMP_PORT`. Experiment deposition has its own enable setting. For example, `պոմպ 2 50% 1 վ` previews a one-second pulse on channel 2.

Detection uses the selected stereo pair when available. From a new request, the service captures a fresh pair. If the printer is away from the registered camera pose, the operator reviews and approves the positioning move first. Select a numbered drop to highlight it in both views. The Experiment MCP exposes the same operations through `preview_pump` and `inspect_slide`.

## Use it from Codex

The experiment MCP uses streamable HTTP on **http://127.0.0.1:8874/mcp/**. The project includes a scoped Codex configuration. To register it in a new Codex installation, use:

```sh
codex mcp add photonics_lab --url http://127.0.0.1:8874/mcp/
```

In a Codex session with that server enabled, ask “Show my active lab experiment and explain the last measurement decision.” The website and MCP use identical run IDs, revisions, evidence, and control operations. Explicit approval applies to the displayed revision. The web assistant can show a preview in response to free-form text. Its approval button records the actual approval. A hardware approval requested through MCP presents the same revision to the operator through an MCP input form; the local website also accepts that revision. An all-pumps-off control is always available.

## Scientific and device boundaries

- **Scientist.** A LangGraph workflow routes planning and interpretation to a structured model provider. Codex is the default. The model sees the goal, capabilities, observations, answers, and plan. Device commands and coordinate calculations live in checked driver code.
- **Runner.** One local worker holds the equipment reservation and claims each physical step durably before dispatch. The SQLite journal and captures live in `~/Library/Application Support/PhotonicsAI Lab Runtime/<mode>/` by default. Use `--data` for a separate installation. Offline, replay and live runs retain their provenance.
- **Equipment.** The Executor calls private device MCP tools for status, preview, capture, movement, dispensing and stop. Printer motion, Nano protocols, and registered stereo optics are bundled here. Each physical resource has one owner. The approval covers one bounded dose and the reviewed routes. Changing the physical inspection target creates a new revision.
- **Measurement.** The empty-slide reference precedes the dose. First evidence of a deposited drop bounds time zero between the earlier empty frame and the first matched deposit. Elapsed time is an interval. Subsequent footprints are checked against the same slide and first observed center. Missing or ambiguous boundaries retain both source frames and contribute no accepted area. An off-target landing can be observed from the stationary cameras. To move to it, request and approve a revised travel-height inspection route.
- **Recovery.** A scheduled wait resumes from SQLite. A physical action with an unknown outcome holds the reservation until the operator records an inspection and closes that run. The system never automatically repeats a dose with an unknown outcome. Pause during active printer movement may require emergency shutdown and printer recovery.
- **Adding instruments.** Extend the equipment capability list and device MCP with typed inputs, evidence-bearing results, and a simulator. Give the Executor the appropriate validation and approval rules, then expose the capability to the Scientist. The web and Codex clients share the same experiment interface. Raman acquisition is currently unavailable in hardware. The simulation-only spectral fixture writes an explicitly synthetic CSV. A physical Raman adapter will require the instrument interface, verified settings/readback and focus calibration.

## Commission the lab equipment

Configure the registered cameras and their bed calibration, the authenticated printer connection, the identified Nano port, and the measured outlet working height. The hardware and optics notes describe the environment variables and how measurements are obtained. [Equipment setup](lab_runtime/hardware/README.md) · [Stereo camera setup](lab_runtime/vision_vendor/README.md)

Run hardware commissioning on a distinct port to keep it separate from the default simulation:

```sh
.venv/bin/python -m lab_runtime --mode hardware --port 8876
```

1. Inspect hardware status and **Capture registered pair** at the calibrated camera pose. Verify identities, framing and the slide, and compare against the live bench.
2. Choose **Preview pump-off rehearsal**, inspect both physical routes, and approve the rehearsal. It cannot dispense.
3. Request the drying-drop experiment. Verify its outlet, working height, slide, paths, and single-dose preset in the physical setup before approving that run. Nano protocol acknowledgement alone establishes neither delivered volume nor motor rotation. Confirm deposition from the images.

## Verification

```sh
.venv/bin/python -m unittest discover -s tests -v
node --test tests/test_browser.cjs
```

The Python suite covers durable recovery, plan revision checks, signed device previews, one-shot dosing, reference/footprint evidence, and MCP. It replays archived two-drop, three-drop, blank-slide, and reflection captures, plus synthetic drying trajectories. The separate browser test uses Playwright and Chromium with a temporary service and data directory; install those dependencies to enable it. It exercises a closed tab, a separate MCP client, bilingual views, reports and equipment checks. The default test suite sends no commands to physical instruments.

### Lab Mac verification, December 16, 2026

- The signed-in Codex Scientist completed an accelerated four-observation simulation. It requested intervals of 10, 5, then 4 seconds as the rendered drop contracted. A separate wall-clock simulation completed through the running website service and produced a downloadable footprint CSV. A separate Codex CLI session retrieved that completed run by ID through MCP.
- Chromium exercised English and Armenian views, closing and reopening the tab during a run, reading the same experiment through an independent MCP client, downloading a report, and approving a pump-off rehearsal. The Python suite also exercises stale approvals, unavailable devices, restart recovery, interrupted doses, and stereo fixture replays.
- The instrument workspace was exercised with a simulated printer and four-channel Nano. Tests cover the Armenian home command, timed reverse pumping, continuous control and stopping from the parent dashboard. A three-drop stereo replay exercises detection, signed Raman XY conversion and an approach preview.
- Raman acquisition remains unavailable on hardware. Archived images and synthetic data verify software behavior. Absolute footprint accuracy and drying dynamics require a physical reference measurement.
