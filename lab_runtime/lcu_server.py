"""Standalone MCP server for the LCU. Simulated unless LAB_LCU_PORT is set.

Run: python -m lab_runtime.lcu_server
It does not replace the interlock, and it never reports the beam as verified off.
"""
import os
import secrets

from fastmcp import Context, FastMCP
from mcp_types import ElicitRequest, ElicitRequestFormParams, ElicitResult, InputRequiredResult

from .hardware.lcu_stream import Lcu, SerialPort, SimPort


def build(lcu, mode):
    mcp = FastMCP("PhotonicsAI LCU")

    def state():
        return {"mode": mode, "cap": lcu.cap, **lcu.status()}

    @mcp.tool
    def laser_status() -> dict:
        """Requested PWM value and faults. Optical emission is always unknown."""
        return state()

    @mcp.tool
    def set_power(pwm: int) -> dict:
        """Set raw PWM 25..cap (not mW). Turn off before raising it."""
        lcu.set_power(pwm)
        return {**state(), "setting": lcu.setting}

    pending = {}  # one-use approval key -> PWM value shown to the person

    @mcp.tool
    async def laser_on(ctx: Context) -> dict | InputRequiredResult:
        """Ask the person at the computer to approve, then stream the set power."""
        value = lcu.setting
        message = (f"{mode.upper()}: turn laser ON at PWM {value}/255? Accept only if the beam is enclosed, "
                   "goggles are on, the interlock works and the stage is still.")
        if ctx._is_modern_protocol():  # same approach as lab_runtime/api.py
            responses = ctx.input_responses or {}
            key = next((k for k in responses if k in pending), None)
            if key is None:
                key = "laser_on_" + secrets.token_hex(8)
                pending.clear()
                pending[key] = value
                schema = {"type": "object", "properties": {"value": {"type": "boolean", "title": "Turn on"}},
                          "required": ["value"]}
                return InputRequiredResult(input_requests={key: ElicitRequest(
                    params=ElicitRequestFormParams(message=message, requested_schema=schema))})
            value, reply = pending.pop(key), responses[key]
            approved = (isinstance(reply, ElicitResult) and reply.action == "accept"
                        and (reply.content or {}).get("value") is True)
        else:
            reply = await ctx.elicit(message, response_type=bool, response_title="Turn on")
            approved = reply.action == "accept" and reply.data is True
        lcu.confirm = lambda wanted: approved and wanted == value
        try:
            lcu.laser_on()
        finally:
            lcu.confirm = lambda wanted: False
        return state()

    @mcp.tool
    def laser_off() -> dict:
        """Request PWM 0. This cannot verify that the beam is off."""
        lcu.laser_off()
        return state()

    return mcp


def main():
    name = os.getenv("LAB_LCU_PORT")
    lcu = Lcu(SerialPort(name) if name else SimPort())
    try:
        build(lcu, "hardware" if name else "simulation").run()
    finally:
        lcu.close()


if __name__ == "__main__":
    main()
