The printer transport, policy and on-printer watchdog are from the lab project's printer-control module and retain its MIT license. The serial framing/acknowledgement helpers and outlet XY data are from its pump-control and profiles modules. The archived outlet data describe offsets only. Supply a separately verified absolute deposition Z for the installed slide and outlet.

### Changing the printer address

For a launcher that passes `--printer-host-file`, edit the named file before starting the service. The Windows lab launcher uses `.lab-data/printer-host.txt`. Put one IPv4 address or hostname on the first line, without a username, port or URL. A stable hostname works across IP changes if the lab PC can resolve it.

To override the file for a launch, set `LAB_PRINTER_HOST` in that launcher’s environment. The file stays unchanged. The service reads the address once at startup so an active run keeps its original destination. If the service is already running, reload it only after the lab is idle, then check `printer_status(refresh=true)`. Launchers without this flag still use their existing `SSH_HOST` or `bench.json` configuration.

### Printer sign-in on Windows

Install [PuTTY Plink](https://www.chiark.greenend.org.uk/~sgtatham/putty/latest.html) on the lab PC. The runtime checks the usual PuTTY installation and the executable search path. For a standalone copy, set `LAB_PLINK_PATH` to the full path of `plink.exe` before starting the service. Set `SSH_HOST` to the printer's IP address or hostname.

Select **Sign in for motion** on the hardware dashboard. In the console, verify the printer's SSH host key against a trusted fingerprint on first connection, then authenticate as the commissioned printer user (`root`). Leave this console open. You can also start it from the same Windows account and environment as the service:

```powershell
.\.venv\Scripts\python -m lab_runtime.hardware.windows_ssh
```

The service and instrument desk send their watchdog requests over the signed-in Plink session. Printer dashboard telemetry can display XYZ while SSH is disconnected. Once signed in, resume a blocked preview to calculate the route from Klipper state. The existing motion enable setting and explicit revision approval apply before execution.

### Printer sign-in on the lab Mac

Configure `SSH_HOST` and an authenticated `SSH_CONTROL_PATH` (default `/tmp/photonics-printer-control`) as the user running the service. Keep the shared connection open in another terminal:

```sh
ssh -M -S "${SSH_CONTROL_PATH:-/tmp/photonics-printer-control}" -o ServerAliveInterval=15 -o ServerAliveCountMax=3 -N "root@${SSH_HOST:?set SSH_HOST first}"
```

### Instrument commissioning

Use the registered printer capture pose and camera identities. The transport verifies the printer query through the authenticated session. Home the axes and configure the bed mesh on the printer before previewing a path. A preview reports any state that prevents movement.

Set `LAB_PUMP_PORT` to the commissioned Nano device (for example, the corresponding `/dev/cu.usbserial-…` path). The Nano resets on opening some serial adapters. Close the Arduino Serial Monitor and release the port before commissioning. Output count and pulse modes come from the firmware handshake. Fixed-output sketches require a 100% pulse. PWM sketches support a bounded forward pulse at the chosen percent. Set `LAB_PUMP_CHANNEL`, `LAB_PUMP_PERCENT`, and `LAB_PUMP_SECONDS` for the verified setup. Each web or Codex run uses its approved dose once.

`LAB_DEVICE_PROFILE` points to a local JSON file. Enter `pump_working_z_mm` as an object keyed by pump number (string) with the **measured absolute printer Z in mm** for that outlet over this slide. Optional `pump_offsets_xy_mm` overrides the stored outlet offset for the numbered channel. Keep a channel absent until its working Z is verified. A preview shows the chosen bed XY, the actual nozzle path and pulse. `PRINTER_ALLOW_MOTION=1` enables approved physical movement and `LAB_ALLOW_DISPENSE=1` enables an approved timed dose. Use `LAB_RAMAN_XY_PROFILE` to override the saved XY calibration if the optical head is changed. Retarget uses the registered observation height and the measured XY offset, with focus Z unknown.

For a custom cycle, a height measured at a single point can be recorded under `pump_sites`. For example, `{"pump_sites":[{"target_xy":[0,0],"pump_working_z_mm":{"1":5,"4":5}}]}` sets printer Z5 for pumps 1 and 4 at bed X0 Y0. A different point needs its own entry or a calibrated channel-wide height.

When an action is interrupted, check the physical state and the run journal. An emergency motion stop requests Klipper shutdown. PWM firmware acknowledges its stop command but cannot read motor state or delivered volume.
