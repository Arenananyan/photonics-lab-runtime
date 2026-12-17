The printer transport, policy and on-printer watchdog are from the lab project's printer-control module and retain its MIT license. The serial framing/acknowledgement helpers and outlet XY data are from its pump-control and profiles modules. The archived outlet data describe offsets only. Supply a separately verified absolute deposition Z for the installed slide and outlet.

### Running on the lab Mac

Configure `SSH_HOST` and an authenticated `SSH_CONTROL_PATH` (default `/tmp/photonics-printer-control`) as the user running the service. Keep the shared connection open in another terminal:

```sh
ssh -M -S "${SSH_CONTROL_PATH:-/tmp/photonics-printer-control}" -o ServerAliveInterval=15 -o ServerAliveCountMax=3 -N "root@${SSH_HOST:?set SSH_HOST first}"
```

Use the registered printer capture pose and camera identities. The transport verifies the printer query through the shared socket. Home the axes and configure the bed mesh on the printer before previewing a path. A preview reports any state that prevents movement.

Set `LAB_PUMP_PORT` to the commissioned Nano device (for example, the corresponding `/dev/cu.usbserial-…` path). The Nano resets on opening some serial adapters. Close the Arduino Serial Monitor and release the port before commissioning. Output count and pulse modes come from the firmware handshake. Fixed-output sketches require a 100% pulse. PWM sketches support a bounded forward pulse at the chosen percent. Set `LAB_PUMP_CHANNEL`, `LAB_PUMP_PERCENT`, and `LAB_PUMP_SECONDS` for the verified setup. Each web or Codex run uses its approved dose once.

`LAB_DEVICE_PROFILE` points to a local JSON file. Enter `pump_working_z_mm` as an object keyed by pump number (string) with the **measured absolute printer Z in mm** for that outlet over this slide. Optional `pump_offsets_xy_mm` overrides the stored outlet offset for the numbered channel. Keep a channel absent until its working Z is verified. A preview shows the chosen bed XY, the actual nozzle path and pulse. `PRINTER_ALLOW_MOTION=1` enables approved physical movement and `LAB_ALLOW_DISPENSE=1` enables an approved timed dose. Use `LAB_RAMAN_XY_PROFILE` to override the saved XY calibration if the optical head is changed. Retarget uses the registered observation height and the measured XY offset, with focus Z unknown.

When an action is interrupted, check the physical state and the run journal. An emergency motion stop requests Klipper shutdown. PWM firmware acknowledges its stop command but cannot read motor state or delivered volume.
