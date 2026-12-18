"""A fake driver exercises the native ABI without a connected detector or laser."""

import ctypes
from unittest import TestCase
from unittest.mock import Mock, patch

from lab_runtime.cycle import SpectrumSettings
from lab_runtime.hardware import avantes
from lab_runtime.spectra import resolve_settings


class DetectorTests(TestCase):
    def setUp(self):
        self.settings = SpectrumSettings(serial="AV123456", integration_ms=20, averages=3, excitation_nm=785)
        self.device_status = 1
        self.sdk = Mock()
        self.sdk.AVS_Init.return_value = 1
        self.sdk.AVS_UpdateUSBDevices.return_value = 1
        self.sdk.AVS_Activate.return_value = 42
        self.sdk.AVS_Deactivate.return_value = True
        self.sdk.AVS_PollScan.return_value = 1
        self.sdk.AVS_PrepareMeasure.return_value = 0
        self.sdk.AVS_Measure.return_value = 0

        def get_list(size, required, identities):
            identities[0] = avantes._Identity(b"AV123456", b"Fixture", self.device_status)
            return 1

        def num_pixels(handle, size):
            self.assertEqual(handle, 42)
            ctypes.cast(size, ctypes.POINTER(ctypes.c_uint16))[0] = 3
            return 0

        def get_wave(handle, dest):
            dest[:3] = (800.0, 810.0, 820.0)
            return 0

        def get_counts(handle, time_label, dest):
            ctypes.cast(time_label, ctypes.POINTER(ctypes.c_uint32))[0] = 17
            dest[:3] = (112, 123, 65535)
            return 0

        def get_flags(handle, dest):
            dest[2] = 1
            return 0

        self.sdk.AVS_GetList.side_effect = get_list
        self.sdk.AVS_GetNumPixels.side_effect = num_pixels
        self.sdk.AVS_GetLambda.side_effect = get_wave
        self.sdk.AVS_GetScopeData.side_effect = get_counts
        self.sdk.AVS_GetSaturatedPixels.side_effect = get_flags
        self.enterContext(patch.object(avantes, "_load_sdk", return_value=self.sdk))

    def test_single_scan_config_is_detector_only_and_allocations_are_released(self):
        self.assertEqual(ctypes.sizeof(avantes._Measurement), 41)
        self.assertEqual(ctypes.sizeof(avantes._Identity), 75)
        result = avantes.collect_spectrum(self.settings, lambda: None)
        self.sdk.AVS_Measure.assert_called_once_with(42, None, 1)
        handle, config = self.sdk.AVS_PrepareMeasure.call_args.args
        values = ctypes.cast(config, ctypes.POINTER(avantes._Measurement)).contents
        self.assertEqual((values.first, values.last, values.integration_ms, values.averages), (0, 2, 20, 3))
        self.assertEqual(values.saturation, 1)
        self.assertEqual(bytes(values)[22:], bytes(19))  # trigger, laser, strobe and RAM
        self.assertEqual(result["device_timestamp"], 17)
        self.assertEqual(result["wavelength_nm"], [800, 810, 820])
        self.assertEqual(result["counts"], [112, 123, 65535])
        self.assertEqual(result["saturated"], [0, 0, 1])
        self.sdk.AVS_Deactivate.assert_called_once_with(42)
        self.sdk.AVS_Done.assert_called_once()

    def test_busy_changed_serial_or_invalid_handle_refuses_scan(self):
        self.device_status = 3
        with self.assertRaisesRegex(RuntimeError, "in use"):
            avantes.collect_spectrum(self.settings, lambda: None)
        self.device_status = 1
        with self.assertRaisesRegex(RuntimeError, "absent"):
            avantes.collect_spectrum(self.settings.model_copy(update={"serial": "moved"}), lambda: None)
        self.sdk.AVS_Activate.assert_not_called()
        self.sdk.AVS_Activate.return_value = 1000
        with self.assertRaisesRegex(RuntimeError, "activation"):
            avantes.collect_spectrum(self.settings, lambda: None)
        self.sdk.AVS_Measure.assert_not_called()
        self.assertEqual(self.sdk.AVS_Done.call_count, 3)

    def test_interruption_and_timeout_stop_scans_on_the_owning_thread(self):
        permit = Mock(side_effect=[None, None, None, ValueError("cancelled")])
        with self.assertRaisesRegex(ValueError, "cancelled"):
            avantes.collect_spectrum(self.settings, permit)
        self.sdk.AVS_PollScan.assert_not_called()
        self.sdk.AVS_StopMeasure.assert_called_once_with(42)
        with patch.object(avantes.time, "monotonic", side_effect=[10, 120]), self.assertRaises(TimeoutError):
            avantes.collect_spectrum(self.settings, lambda: None)
        self.assertEqual(self.sdk.AVS_StopMeasure.call_count, 2)
        self.assertEqual(self.sdk.AVS_Deactivate.call_count, 2)
        self.assertEqual(self.sdk.AVS_Done.call_count, 2)

    def test_sdk_errors_incomplete_calibration_and_poll_errors_fail_closed(self):
        self.sdk.AVS_GetLambda.side_effect = None
        self.sdk.AVS_GetLambda.return_value = 0
        with self.assertRaisesRegex(RuntimeError, "wavelength"):
            avantes.collect_spectrum(self.settings, lambda: None)
        self.sdk.AVS_Measure.assert_not_called()
        self.sdk.AVS_GetLambda.side_effect = lambda handle, data: data.__setitem__(slice(None, 3), [800, 815, 826]) or 0
        self.sdk.AVS_PollScan.return_value = -6
        with self.assertRaisesRegex(RuntimeError, "error -6"):
            avantes.collect_spectrum(self.settings, lambda: None)
        self.sdk.AVS_StopMeasure.assert_called_once()
        self.assertEqual(self.sdk.AVS_Done.call_count, 2)

    def test_no_fallback_to_another_serial(self):
        status = {"devices": [{"serial": "AAA", "status": "in_use_by_other"},
                              {"serial": "BBB", "status": "available"}], "acquisition_available": True}
        for serial, error in [(None, "spectrumSelectSerial"), ("CCC", "spectrumNotFound"),
                              ("AAA", "spectrumUnavailable"), ("BBB", None)]:
            settings, issues = resolve_settings({"serial": serial, "integration_ms": 10}, status)
            self.assertEqual(issues, [error] if error else [])
            self.assertEqual(settings.get("serial"), serial)
