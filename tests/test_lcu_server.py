import asyncio
import unittest

from fastmcp import Client

from lab_runtime.hardware.lcu_stream import Lcu, SimPort
from lab_runtime.lcu_server import build


class LcuServerTests(unittest.TestCase):
    def run_case(self, answer):
        port = SimPort()
        lcu = Lcu(port)

        async def elicit(message, response_type, params, context):
            return response_type(value=answer)

        async def case():
            async with Client(build(lcu, "simulation"), elicitation_handler=elicit) as client:
                await asyncio.sleep(0.15)
                result = await client.call_tool("laser_on", raise_on_error=False)
                await asyncio.sleep(0.15)
                on = port.output()
                await client.call_tool("laser_off")
                await asyncio.sleep(0.15)
                return result.is_error, on, port.output()

        try:
            return asyncio.run(case())
        finally:
            lcu.close()

    def test_approved(self):
        self.assertEqual(self.run_case(True), (False, 25, 0))

    def test_refused(self):
        self.assertEqual(self.run_case(False), (True, 0, 0))


if __name__ == "__main__":
    unittest.main()
