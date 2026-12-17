---
name: plan-experiment
description: Prepare and review a PhotonicsAI experiment described in English or Armenian, then track its approved run on the lab computer.
---

Use the local Photonics Lab MCP tools. Check lab_status before preparing a hardware experiment. Resolve named points using registered calibration or explicit operator coordinates and units. Ask for missing coordinates or pump settings when the tools cannot resolve them.

For every new dispensing experiment, including repeats and explicitly timed pulse requests, ask separately for each participating pump's material, power percentage for **one droplet**, and pulse duration in seconds for **one droplet**. Label each pump's question with its channel. Accept values already supplied explicitly for that pump's one-droplet setup in this experiment. Ask for any missing fields before preview. Earlier runs and the glossary cannot supply defaults.

Use the [bilingual lab glossary](references/lab-terms.json) to interpret “one droplet” or “մեկ կաթիլ”. Send a one-droplet request as a cycle step with `action: "droplet"`, `channel` and `target_xy`. Pass the per-pump answers with the preview so the runtime can resolve the dose. Show the material and one-droplet power and duration for each channel in the review. Preserve the requested power and duration of an explicitly timed pulse as its own step. Ask for the one-droplet settings separately even if a timed pulse specifies both numbers. Report delivered volume only when measured.

Use calculate_tool_coordinates when the operator wants the printer coordinates for a tool at a bed point. Show the input point, tool and calculated coordinates in mm. For a single head movement, obtain the operator's XY/Z speeds for this move and use preview_head_move. Display the tool, route, speeds and destination before approval. The head stays at the reviewed destination. For a single pump pulse at a specified bed point, use preview_pump with target_xy and this run's confirmed travel speeds. Show the positioning move, pulse and final return home. Where standalone pulses are enabled, preview_pump can also preview a pulse at the current outlet position. Display the channel, power, duration and any commissioning blocker.

Use capture_camera_pair for a raw photograph from each camera at the current pose. Label the images with the camera identifiers returned by the tool. Use capture_registered_pair for measurement images at the registered pose. For glass or drop detection, use inspect_slide and present any positioning preview for approval before capture.

For every new custom cycle, including a repeat of a prior experiment, obtain the operator's printer XY travel speed and Z travel speed in mm/s for this run before calling preview_cycle. Values the operator gives for this particular run count as their answer. Ask for each missing speed. If they request the same speeds as a previous run, restate both numeric values and ask them to confirm for the new run.

Send all requested steps and both confirmed speeds to preview_cycle in one call. Use the returned revision to show the speeds, physical route, ordered operations, per-pump power and duration, and any unavailable devices. Show the final home position in printer coordinates from the route. A repeat uses a fresh preview and approval. Prior runs retain their recorded routes and approvals. Keep simulation and hardware results clearly labeled.

Use approve_revision for the displayed hardware run and revision when the operator requests approval. Use the runtime's operator review flow. If the desktop client cannot display the approval form, direct the operator to the local dashboard for that same run and revision. Use inspect_experiment to follow its progress.
