"""A searchable index of the actual registered MCP tools. No probe or command dispatch."""

from typing import Annotated, Literal

from pydantic import Field

from .api import READ_ONLY

GROUPS = {
    "lab": """
        lab_commands quick_status lab_status show_lab_connections discover_lab_devices
        check_experiment_readiness reservation_status calibration_summary
        open_instrument_controls close_instrument_controls
    """,
    "printer": """
        printer_status printer_position bed_mesh_status start_printer_sign_in calculate_tool_coordinates
        tool_positions tool_locations preview_head_move preview_home preview_mesh_clear preview_jog
        preview_move_axes preview_waypoints preview_circle preview_camera_position revise_motion_preview
        refresh_motion_preview preview_measured_center stop_motion
    """,
    "pumps": """
        list_pump_ports pump_status pump_position preview_pump_position preview_pump preview_dispense
        preview_droplet preview_pump_sequence preview_dispense_on_droplets preview_pump_off_rehearsal
        preview_four_pump_cycle stop_pump all_pumps_off
    """,
    "cameras": """
        live_camera_view live_camera_status stop_live_cameras camera_view list_cameras camera_status camera_calibration calibrate_cameras camera_exposure_status
        set_camera_exposure raise_camera_exposure capture_camera_pair capture_registered_pair
        preview_camera_capture list_camera_captures view_experiment_images detect_markers detect_glass
        detect_droplets measure_camera_targets inspect_slide pixels_to_bed bed_to_pixels preview_target_move
    """,
    "raman": """
        raman_status get_raman_sop finish_raman_measurement laser_status read_laser_controller_id identify_laser_controller preview_laser_spectrum
        lcu_status lcu_visa_status connect_lcu read_lcu_visa open_lcu simulate_lcu_signals simulate_lcu_capture
        rehearse_lcu_controls preview_lcu_sequence stop_lcu_sequence
        calibrate_raman_z estimate_raman_z plan_raman_focus rehearse_raman_autofocus
        preview_raman_focus read_raman_focus compare_raman_focus
        list_spectrometers avasoft8_status open_avasoft8 list_avasoft_spectra
        read_avasoft_spectrum preview_raman_position preview_raman_points preview_raman_on_droplets
        preview_spectrum stop_spectrum list_spectra read_spectrum spectrum_peaks convert_raman_axis
        offline_spectral_fixture
    """,
    "runs": """
        list_experiments create_experiment preview_cycle preview_repeat run_status inspect_experiment
        show_run_review experiment_report experiment_events approve_revision answer_question cancel_preview
        control_experiment pause_current_run resume_current_run stop_current_run reconcile_interruption
        delete_experiment_chat
    """,
}
CATEGORIES = {name: category for category, words in GROUPS.items() for name in words.split()}
Category = Literal["lab", "printer", "pumps", "cameras", "raman", "runs"]
ALIASES = {"տպիչ": "printer", "պոմպ": "pump", "տեսախցիկ": "camera", "ռաման": "raman",
           "կաթիլ": "drop", "տուն": "home", "ապակի": "glass", "փորձ": "experiment",
           "կանգ": "stop", "սպեկտր": "spectr", "շարժ": "move", "shift": "offset", "ramman": "raman"}


def register_catalog(mcp, service):
    @mcp.tool(annotations=READ_ONLY)
    async def lab_commands(category: Category | None = None, search: Annotated[str, Field(max_length=100)] = "",
                           details: bool = False) -> dict:
        """List available commands by instrument or search their names and help. Use only for help or unknown commands."""
        terms = search.strip().lower().replace("_", " ").split()
        terms = [ALIASES.get(t, t) for t in terms]
        groups = {}
        for tool in await mcp.list_tools():
            group = CATEGORIES.get(tool.name, "lab")
            if category and group != category:
                continue
            description = tool.description or ""
            words = f"{tool.name} {group} {description}".lower()
            if any(term not in words for term in terms):
                continue
            item = tool.name
            if details:
                schema = tool.parameters
                item = {"tool": tool.name, "help": description.strip().splitlines()[0],
                        "required": schema.get("required", []),
                        "parameters": list(schema.get("properties", {}))}
            groups.setdefault(group, []).append(item)
        return {"mode": service.runner.mode, "count": sum(map(len, groups.values())), "commands": groups}
