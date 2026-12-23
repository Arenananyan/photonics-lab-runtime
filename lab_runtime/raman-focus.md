# Raman focus for each object

The MCP can check the LCU package, estimate an initial height from calibrated stereo data, compare recorded spectra and choose the next verified printer height. The operator controls physical illumination. Automatic exposure and movement together are available in simulation only.

Each physical positioning route needs a local laser-off check in the same `approve_revision` form as the route approval. Keep emission off until all travel ends. After an illuminated stationary sample, use `finish_raman_measurement` to record local shutdown. A new route requires its own check. COM10 traffic and the earlier sample record cannot answer the movement form.

## Try the complete search offline

Run `python start_lab.py` from the project environment. In a fresh Photonics Lab chat, try this prompt.

> Rehearse Raman autofocus in simulation on objects at bed XY (80,100), (100,100) and (120,100) mm. For this simulation use the 9 mm lens, starting printer Z10 and candidate heights 9, 9.5, 10, 10.5 and 11 mm. Show all three focus curves.

Those numbers are synthetic test inputs. Keep them out of hardware plans. The call is `rehearse_raman_autofocus`. It makes no equipment calls and creates no run. Each object starts a new comparison. A power change in this model discards the previous comparison. A clipped reading stops the search. No real voltage, laser current or output can be inferred from the model.

For a short, repeatable **simulation** that exercises a change in power, pass the following to `rehearse_raman_autofocus`.

```json
{
  "targets": [{
    "name": "Synthetic target", "target_xy": [100, 100], "working_distance_mm": 9,
    "actual_z_mm": 10, "verified_z_mm": [9, 9.5, 10, 10.5, 11],
    "power_plan": {"start_pct": 10, "alternatives_pct": [25], "max_scans": 6}
  }],
  "integration_ms": 4, "averages": 1
}
```

The synthetic model tries three heights at each setting. The first comparison lacks a repeated peak. The second resolves a local peak at the middle height. The result lists both trials and identifies which one supports the focus estimate.

For a recorded simulation, pass a successful object's `simulation_sweep` to `preview_raman_focus`, review the ordered positions, return home and both travel speeds, then approve that revision. `read_raman_focus` plots the saved measurements. An approved replay visits the exact listed points. It cannot choose extra positions.

## Check the IPS software

1. Call `lcu_status()`. The Windows package can be under `Desktop/LCU_flash` or the server's absolute `LAB_LCU_MEDIA` folder. A matching package, an installed application, a USB adapter, an online indicator and verified emission are separate observations. Simulation skips USB discovery.
2. The supplied IPS LCU-Software 1.0.0 media contains a Windows LabVIEW installer, drivers and a GUI manual. The setup program and product MSI were unsigned. Check their origin and compatibility with the exact probe and controller with the supplier. The IPS manual discusses different controller families and factory configurations. The MCP does not install software, replace drivers or change the interlock.
3. If locally approved and installed, the service checks the application, INI and aliases in `LaserControllerMarkIV` or `LCU-Software` under Windows Program Files. The checksums compare against the inspected package. They do not authenticate its publisher. `open_lcu` is optional and disabled by default. It requires a matching installation, local server opt-in via `LAB_LCU_ALLOW_GUI=1`, an idle hardware service and explicit shutdown confirmation. It requests only the GUI window. A mismatch blocks launch.
4. On a hardware service, `lcu_status` checks the saved USB adapter and label without opening the serial port. A port may change. Use `raman_status` to check AvaSpec availability separately. A COM number alone never identifies the laser.

The IPS *LCU Operations Manual* (2014, pp. 3–5 and 7–8) describes a GUI connection indicator, PWM slider and toggle. The raw slider index is neither volts nor calibrated mW. The [Avantes probe manual, §§5–5.2](https://www.avantes.com/content/uploads/2022/02/021023-785nm-Integrated-Raman-Probe-Operation-Manual.pdf#page=9) distinguishes front-panel current, external analog control and USB PWM. A generic LabVIEW setting supplies no verified device command, emission readback or independent cutoff. The MCP sends no laser commands. Software stop cannot switch off this laser.

The Windows check in `lcu_status` looks for the 32-bit VISA runtime and serial support files without loading them or opening a port. `files_present` is a software inventory result. If the full IPS package is available, the service can compare the two source files in the extracted `Probe LCU` folder specified by `LAB_LCU_MEDIA`. The original installer-only copy can match under `media` while `reference_sources` remains `incomplete`. A source match verifies the files on disk only. No source is executed or uploaded. Keep the vendor package outside Git.

The IPS Probe LCU reference firmware has no communication timeout. Its last setting can persist when the host or USB link fails and the controller stays powered without a reset. The host receives no command acknowledgement, applied setting, optical power, beam state or interlock feedback. A heartbeat, silence and a software stop all leave physical beam-off unverified. Run approval cannot provide that feedback. Automated physical control stays blocked without independent shutdown and verification. The [probe manual](https://www.avantes.com/content/uploads/2022/02/021023-785nm-Integrated-Raman-Probe-Operation-Manual.pdf#page=9) describes the separate hardware interlock.

## Check the hardware connection

Ask “Find the saved laser adapter.” The hardware service calls `lcu_visa_status()`. This loads NI's 64-bit Windows runtime from the system directory, opens only the local resource manager and checks the current COM number against the saved FTDI USB identity and IPS model. A changed COM number is allowed between checks. A missing label, duplicate identity, pump assignment or ambiguous VISA alias blocks a connection. The 32-bit files checked by `lcu_status()` belong to the Windows GUI. In simulation these checks skip USB and VISA.

Windows and NI-VISA can number the same port differently. The MCP checks the local alias in both directions. NI explains why the [port binding in NI MAX](https://knowledge.ni.com/KnowledgeArticleDetails?id=kA03q000000YIfPCAW&l=en-US) must still be verified. A matching alias alone cannot prove controller identity.

For commissioning, the trained operator can request `connect_lcu()` for the saved adapter's current port. The legacy `read_lcu_visa()` stays pinned to COM10. Opening a serial port can [reset some Arduino interfaces](https://support.arduino.cc/hc/en-us/articles/4839084114460-If-your-board-runs-the-sketch-twice). The effect on this controller is unverified. Decline unless laser power is physically isolated so emission is impossible regardless of USB activity, LCU is closed and the operator has verified the exact COM binding in NI MAX.

The idle service rechecks the USB identity, model, COM number and VISA mapping after a single-use approval that expires in 90 seconds. Any change requires a fresh review. It requests exclusive access, keeps the driver's serial settings, waits up to 1.5 seconds for incoming bytes, reads at most 64 bytes once and closes the session. It never sends a query or retries automatically.

| Result | Meaning |
| --- | --- |
| `disconnected` | The saved USB adapter is absent. Check discovery again after connection. |
| `adapter_matched` | VISA and the local USB record agree. The serial port remains unopened. |
| `usb_not_matched` or `mapping_mismatch` | The assigned adapter, model or alias needs local verification. |
| `gui_busy` or `resource_busy` | Another application may own the port. The service leaves it alone. |
| `silent` | The session opened and closed without unsolicited data. No state can be inferred. |
| `bytes_received` | `rx_evidence` is `consistent_with_legacy_heartbeat` only for repeated matching input at the reference rate. A single byte, mixed input or a different rate is inconclusive. Identity, firmware and beam state remain unverified. |
| `close_unconfirmed` | The driver reported a close error. Stop and verify the session locally. |

The [VISA API](https://www.ni.com/docs/en-US/bundle/ni-visa/page/usb-and-visa-background.html) handles transport. The diagnostic has no transmit path. Connecting USB never starts a read, a measurement or laser control.

## Rehearse the controls without equipment

`rehearse_lcu_controls` accepts one ordered list. This example is a numerical test only.

```json
{"steps":[{"action":"set_power","power_pct":25},{"action":"on","duration_ms":50},{"action":"off"}]}
```

The result separates the selected setting from simulated output. Each call starts fresh. Set power only while simulated output is off and close every interval explicitly. A missing final off is an error. On the simulation service, uniform intervals also return arguments for a separate `preview_lcu_sequence`. No run is created by the rehearsal. The MCP never accepts captured serial traffic as an action list. A virtual reply cannot establish real power or shutdown.

To rehearse loss of communication, replace the last `off` with `{"action":"disconnect"}`. This must be the final action during an active simulated interval. The result marks the output and total emission duration unknown. It offers no approval or continuation. This calculation works offline in either service mode.

## Simulate the LCU panel

`simulate_lcu_signals` estimates a signal from a sequence of virtual panel observations. It works in memory without a file. Use strictly increasing timestamps and the raw GUI slider scale. For example, these are synthetic panel observations.

```json
{"samples":[
  {"at_ms":0,"toggle":"off","slider_index":90},
  {"at_ms":1000,"toggle":"on","slider_index":90},
  {"at_ms":2000,"toggle":"on","slider_index":115},
  {"at_ms":3000,"toggle":"off","slider_index":115}
]}
```

The tool accepts up to 240 observations. For an optional comparison with a saved virtual recording, pass its `capture_id` and one aligned observation per read. The tool makes its predictions first, then scores the last value in each read in order. It flags mixed reads. This model describes the GUI only. It produces no device commands, calibration, or evidence of a physical beam. It creates no run.

## Simulate a saved virtual COM recording

Use `simulate_lcu_capture()` to chart the latest local `Compare-YYYYMMDD-HHMMSS-ffffff.txt` produced by the offline comparison recorder. The optional `capture_id` is the filename without its extension. The tool accepts no path, port, payload or device command. It looks in the service data folder's `lcu-captures` directory if present, otherwise in the adjacent `LCU-Offline/captures` directory of a source checkout. Keep captures local and out of Git.

The first uniform reply is the model's OFF baseline. Other observed symbols count as simulated ON. Repeated symbols share a label assigned in order of first appearance. These labels have no power scale. Mixed reads retain the original order of changes at one Windows timestamp. The plot ends at the last observed read. A reset after the last read is local to the simulator and never adds an OFF transition to the trace.

Use `include_events=true` for ordered changes. Use `through_read` to simulate interruption after a particular read, starting at 1. The plot uses every selected read. The text reports up to 32 intervals and 100 events with any omitted counts.

Optional paired recorder marks bracket manual actions in the virtual app. The tool compares the previous two steady reads with the last two of up to three following reads, stopping before another mark. For toggles it checks the direction of a single model switch. For slider changes it compares the order of observed symbol values while the model stays active. A consistent mark describes this test only. It cannot identify a hardware protocol, prove shutdown, or calibrate power. The tool never opens LCU, a device or a reservation.

## Review an LCU sequence in simulation

Try “Simulate stationary Raman spectra at 10%, 30% and 20% PWM, 100 ms each with two averages. Stop once the peak reaches 350 counts.” The illustrative numbers below apply only to the synthetic model.

1. Call `preview_lcu_sequence(powers_pct=[10, 30, 20], integration_ms=100, averages=2, stop_at_counts=350)`. The service signs the ordered list, stopping rule, controller, pose, detector and timing. It previews up to three readings and 600 ms total modeled emission. A hardware service returns a block before reserving or probing anything.
2. Review the preview and use `approve_revision` for that exact revision once. Each entry sets the simulated power while off, turns on only during its stationary acquisition and returns to off before the next entry. The runner checks the pose and authorization before each reading. A failed or interrupted reading cannot be replayed automatically.
3. Use `run_status` or `experiment_report`. This example ends after the second spectrum. Omit `stop_at_counts` to try all approved entries. Simulated 16-bit saturation always stops further readings. The optional target can only shorten the list.
4. Use `read_spectrum(run_id, spectrum_id)` for each saved trace. Inspect the per-scan power, peak, duration and final state in the journal. Repeated powers have distinct spectrum IDs. Simulated exposures are ineligible as real shielded darks or samples.

Use `cancel_preview` before approval or `stop_lcu_sequence(run_id, revision)` for an active simulation. Neither stops physical emission. For a real laser a trained local operator handles shutdown and verifies the actual state.

For a failure test, add `simulate_usb_loss_at_scan=2` to the three-scan preview. The failure point is part of the revision and appears in its review. If the second scan is reached, the runner stops before saving that spectrum. The first spectrum remains available, the third scan never starts and the report shows `simulated_usb_loss` with `final_state=unknown`. The simulator releases its own resources. That cleanup provides no evidence of physical shutdown. If an earlier scan already reached the target or saturated, its stop reason is preserved.

## Calibrate a local starting estimate

Use `get_raman_sop` first. Confirm the fitted lens and reference surface. Lens working distance, object height and absolute printer Z are different quantities. A distance with uncertain units cannot seed a search.

- Register A–D with `calibrate_cameras` first. Four coplanar marks establish the bed plane. Depth requires independent measurements.
- With the same camera pose, use at least three synchronized saved pairs of the same local feature at different independently measured focus heights. For each pair give `run_id`, `capture_id`, the matching original `first_px` and `second_px` coordinates, and `focus_z_mm` in absolute printer coordinates. For a reliably matched drop, `drop_id` can replace the two pixel coordinates. A rim can lie away from the optical feature of interest.
- Pass these `references` and the fitted `working_distance_mm` to `calibrate_raman_z`. It fits local parallax against known printer focus Z and checks each reference against a fit excluding that point. The content-addressed result lives under the service data directory in `raman-z/`. The active A–D profile stays unchanged.
- Check an independent pair at a known height with `estimate_raman_z`. Its `observation` contains `calibration_id` and a `point` using the same pair and feature fields, without a reference Z. Compare the result with the independent measurement. The error scale includes the largest held-out residual and a one-pixel allowance per view. It is an estimate, never a clearance guarantee.
- Repeat locally after changing the mount, lens, camera map or viewing geometry. The code rejects extrapolation, ambiguous correspondence, poor fits and mismatched profiles. Without an adequate fit, supply an independently verified `actual_z_mm`.

## Compare supervised measurements

Use this path only for a specifically requested operator-supervised study. A blocked autonomous run stays blocked.

> Plan a supervised Raman focus search for this object. Ask me for the verified starting Z, cleared heights, starting relative power and any other settings I want to consider. Wait for my beam-off confirmation before moving.

1. Call `plan_raman_focus` with one `target`. Give it a unique `name`, bed `target_xy`, fitted `working_distance_mm`, at least three individually cleared absolute `verified_z_mm` values and a verified `actual_z_mm` or local `camera` observation. If both are valid, the verified starting Z takes priority. An optional `band_cm1` narrows the comparison to a known sample feature.
   On the first call the hardware service can ask the operator for the starting percent, optional alternatives in trial order and the total sample scan limit in one MCP form. If the operator already supplied these in chat, pass `target.power_plan` with `start_pct`, `alternatives_pct` and `max_scans`. Keep the returned plan for subsequent calls for this object. The default limit is nine sample scans across all settings. Leaving alternatives blank keeps a single setting.
2. Follow `get_raman_sop` for the approved shielded dark and its quality checks. Keep the same detector, dark, integration, averages, lens, illumination setup and holder across heights. If any change, begin a new comparison.
3. Keep emission off during review and travel. Each separate positioning operation uses `preview_raman_position` with the recommended `target_xyz` and confirmed speeds. Review the route, all clearances and the exact revision. Check alignment and spacing locally.
4. For a stationary sample, put `next_focus_point` inside `preview_spectrum`'s `raman.focus_point`. It includes the target name, XY, absolute Z and `requested_power_pct`. The tool binds the point and setting to the reviewed detector scan. It never sends a laser command. A trained operator manages illumination locally. With `illumination="observed"`, `finish_raman_measurement` collects the actual relative setting and beam-off confirmation in one MCP form. Pass `observed_power_pct` directly only if the operator already reported it. Leave an unknown setting blank. A missing or different setting excludes the spectrum from the search, while the raw record remains available. The legacy raw `lcu_slider` field still supports a fixed-setting study. Never convert a raw slider index to percent or mW.
5. Pass the completed `sample_run_ids` in acquisition order to the same `plan_raman_focus` call. For substrate correction provide `glass_reference` with a separate name, XY and matching blank sample IDs for every compared height. The result shows the measured curve and either the next allowed height or a stop reason. Never substitute guessed positions, a different dark, unconfirmed illumination or simulated data.
6. The search checks the starting point and adjacent heights. It follows the stronger side while comparing a common spectral feature against noise. A usable local maximum must beat measured neighbors on both sides. Clipping, insufficient signal, a close tie or a peak at the verified boundary cannot establish an optimum. Review which feature was measured. A bright substrate may dominate. The search never moves to its chosen Z automatically.

When `review_power_change` appears, the previous trial lacked a reproducible peak. Review the sample and optical setup before considering the next operator-listed choice. A new trial starts at the original height and needs at least three scans left. It compares only measurements at that setting, with separate matched glass scans when applicable. Saturation, an unresolved tie, an exhausted budget or a verified limit stops the search. No power change or motion occurs automatically.

If a supervised sample is interrupted, verify emission off locally and use `reconcile_interruption` to record the check. The service keeps the reservation until the operator confirms. The action never repeats a scan. End the session using the shutdown checks in the SOP. Another object starts a separate comparison.
