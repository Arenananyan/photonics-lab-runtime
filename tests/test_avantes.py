import ctypes
import unittest
from unittest.mock import Mock, patch

from lab_runtime.hardware import avantes


class AvantesDiscovery(unittest.TestCase):
    def test_reads_identities_then_releases_library(self):
        def get_list(size, required, identities):
            self.assertEqual(size, 75)
            ctypes.cast(required, ctypes.POINTER(ctypes.c_uint32))[0] = size
            identities[0] = avantes._Identity(b"01234567", b"Spectrometer", 3)
            return 1

        sdk = Mock(spec=["AVS_Init", "AVS_UpdateUSBDevices", "AVS_GetList", "AVS_Done"])
        sdk.AVS_Init.return_value = 1
        sdk.AVS_UpdateUSBDevices.return_value = 1
        sdk.AVS_GetList.side_effect = get_list
        self.assertEqual(avantes._usb_devices(sdk), [
            {"serial": "01234567", "name": "Spectrometer", "status": "in_use_by_other"},
        ])
        sdk.AVS_Init.assert_called_once_with(0)
        sdk.AVS_Done.assert_called_once_with()

    def test_failed_discovery_releases_library(self):
        sdk = Mock()
        sdk.AVS_Init.return_value = 1
        sdk.AVS_UpdateUSBDevices.return_value = -24
        with self.assertRaisesRegex(RuntimeError, "error -24"):
            avantes._usb_devices(sdk)
        sdk.AVS_GetList.assert_not_called()
        sdk.AVS_Done.assert_called_once_with()

    def test_optional_sdk_error_expires_and_discovery_retries(self):
        device = {"serial": "01234567", "name": "Spectrometer", "status": "available"}
        with (
            patch.object(avantes, "_cached_status", None),
            patch.object(avantes, "_expires_at", 0),
            patch.object(avantes, "_discover", side_effect=[OSError("missing SDK"), [device]]) as scan,
            patch.object(avantes.time, "monotonic", return_value=0) as clock,
        ):
            self.assertEqual(avantes.spectrometer_status()["error"], "missing SDK")
            self.assertFalse(avantes.spectrometer_status()["connected"])
            scan.assert_called_once()
            clock.return_value = 6
            result = avantes.spectrometer_status()
            self.assertTrue(result["connected"])
            self.assertFalse(result["acquisition_available"])
            self.assertEqual(result["devices"], [device])
            self.assertNotIn("error", result)
