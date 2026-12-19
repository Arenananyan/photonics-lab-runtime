# Set up the same bench on a second computer

Run the server on the computer connected to the instruments. Use Python 3.12+ and the Codex CLI. Run the commands in the checkout with its virtual environment active.

## Connect Codex

1. Run `python start_lab.py`. This starts simulation at `http://127.0.0.1:8876/mcp/`. Keep this terminal open.
2. In a second terminal from this checkout, run `codex plugin marketplace add .` and then `codex plugin add photonics-lab@photonicsai-lab`.
3. In a new Codex chat select **Photonics Lab** and ask “List the Raman tools, show the 785 nm procedure and confirm simulation mode.” The procedure has 13 steps. This check does not operate the instruments.
4. For a direct Codex MCP connection instead of the plugin, use `codex mcp add photonics_lab_hardware --url http://127.0.0.1:8876/mcp/`. Pick one connection so the tools appear once. The separate developer endpoint on port 8874 is for the original CLI default.

## Prepare local settings

Stop the simulation with Ctrl+C before starting another server on the same port. The following steps create files under the ignored `.lab-data` directory. Running `init` again preserves them.

```sh
python start_lab.py init
python start_lab.py check
```

Edit `.lab-data/bench.json`. Leave unused devices blank. You can start with all fields blank to discover candidates. The settings check validates the files offline. It does not prove a connection, focus, clearance or calibration.

| Setting | What to enter |
| --- | --- |
| `printer_host` | This printer's hostname or local IP. Use `start_printer_sign_in` for Windows sign-in. Keep credentials out of this file. |
| `nano_port` | The confirmed local port for the four-channel pump controller. Check `list_pump_ports` before assigning it. |
| `camera_1`, `camera_2` | Two distinct IDs from `list_cameras` in the same physical order as the views below. Escape backslashes as `\\` in JSON. |
| `allow_motion` | Defaults to `false`. Enable locally only after checking printer limits, tool clearance and offsets. |
| `allow_dispense` | Defaults to `false`. Requires motion, a confirmed Nano port and local outlet heights. Standalone pump control stays disabled. |

After editing, run `python start_lab.py check` and `python start_lab.py hardware`. Ask “Show lab connections and list my cameras, pump ports and spectrometers.” Confirm hardware mode and the correct devices. Restart the idle local service to apply later settings. The Windows detector requires a compatible AvaSpec SDK. [Driver and sign-in instructions](../../lab_runtime/hardware/README.md) and [AvaSoft setup](../../README.md#avasoft-8-and-detector-spectra) cover the local dependencies.

## Check the geometry

The values below describe the source bench. Verify them locally before any physical use. All offsets are relative to the printer nozzle in mm. The runtime subtracts the selected offset from a bed target to get printer XY.

| Tool | X offset | Y offset |
| --- | ---: | ---: |
| Pump 1 | −43 | −10 |
| Pump 2 | −43 | −16 |
| Pump 3 | −43 | −23 |
| Pump 4 | −43 | −30 |
| Raman spot | +48.5 | +2 |

The [pump offsets](../../lab_runtime/hardware/tool-offsets.raman-20261205.json) and [Raman offset](../../lab_runtime/hardware/raman-glass-xy-20261210.json) are the runtime defaults. Ask for `calibration_summary` to check what the process loaded. For different geometry use the [custom configuration](../../lab_runtime/hardware/README.md#instrument-commissioning).

[Pump site examples](pump-sites.json) contain 13 bed locations with measured absolute printer Z for specific outlets. The generated `.lab-data/pump-sites.json` starts empty. Add only the entries confirmed on this bench and slide. An omitted height stays unknown. Each run still needs fresh XY and Z speeds and a material and one-drop recipe for each pump used.

## Register both cameras

The [A–D reference](bed-plane.json) contains four physical marks on a 200 mm square, observed in two 1920 × 1080 views. The [template](abcd-marks.png) contains only the small mark crops. Neither file identifies the original cameras.

1. Check the views at the calibrated camera position with all four marks visible. The source cameras used `camera_view(exposure_log2_s=-7)` on Windows. This optional setting changes exposure and must suit the local lighting.
2. Compare A, B, C and D against the reference pixel locations in each view. For matching mounts, stop the idle service and run `python start_lab.py seed-cameras`. This binds the starting map to the two local IDs without overwriting existing files. If the views differ, make a [new camera reference](../../README.md#set-up-your-own-camera-calibration) from the local frames.
3. Restart in hardware mode, take two fresh raw pairs at the camera position and call `calibrate_cameras`. Review the four labels in both views and the repeat error. Confirm the exact proposed revision and check `detect_markers` with a fresh pair before using XY targets. Camera registration never supplies Z.

## Raman measurements

Use `get_raman_sop` at the beginning of a session. The shared [785 nm procedure](../../lab_runtime/raman_785.json) covers the 3D stage and cuvette holder. The source lens had a 9 mm working distance. Check the fitted lens and actual spacing locally. Never enter a working distance as printer Z.

The operator manages the physical laser. USB identification is passive and automated laser exposures are simulation only. A software stop cannot shut down the laser. An approved shielded dark and a matching stationary sample are separate detector runs. The hardware sample stays reserved until the operator reports emission off. No local credentials, approvals, dark references, detector IDs or laser labels transfer with this setup.
