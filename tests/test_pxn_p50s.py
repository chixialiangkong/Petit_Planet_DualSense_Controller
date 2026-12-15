import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from gamepad.betop_kunpeng50 import device_profile_key, resolve_device_preset
from gamepad.devices import Device, XInputBackend, XInputFeedbackAdapter
from gamepad.feedback_config import Presets
from gamepad.feedback_device import OFF, RESET, Output, describe_reader_capabilities
from gamepad.feedback_service import FeedbackService
from gamepad.pxn_p50s import (
    PXN_P50S_DISPLAY,
    PXN_P50S_ID,
    PXN_TEST_PRESETS,
    PxnP50sRumbleAdapter,
    infer_connection_transport,
    match_pxn_p50s,
    normalize_vid_pid,
    parse_vid_pid_pairs,
)


class FakeXInputBackend:
    """Deterministic fake XInputBackend recording exact XInputSetState writes."""

    def __init__(self, *, available=True, fail_slots=()):
        self.available = available
        self.fail_slots = set(fail_slots)
        self.writes = []  # list of (slot, left_u16, right_u16)
        self.stops = []   # list of slot
        self.last_code = {}

    def set_motors(self, index: int, left: float, right: float) -> bool:
        if not self.available or index in self.fail_slots:
            self.last_code[index] = 1167  # ERROR_DEVICE_NOT_CONNECTED
            return False
        lw = int(round(max(0.0, min(1.0, left)) * 65535))
        rw = int(round(max(0.0, min(1.0, right)) * 65535))
        self.writes.append((index, lw, rw))
        self.last_code[index] = 0
        return True

    def stop_rumble(self, index: int, *, force=False, retries=1) -> bool:
        self.stops.append(index)
        return self.set_motors(index, 0.0, 0.0)


class FakeDualSenseReader:
    """Minimal USB DualSense reader mock to verify DualSense compatibility is untouched."""

    feedback_ready = True
    usb_feedback_ready = True
    supports_hd_audio = True
    supports_triggers = True
    feedback_kind = "dualsense"
    feedback_name = "DualSense Wireless Controller"
    name = "DualSense Wireless Controller"
    path = r"\\?\hid#vid_054c&pid_0ce6#mock"
    vid = 0x054C
    pid = 0x0CE6
    transport = "hid-usb"

    def __init__(self):
        self.outputs = []

    def write_output(self, state: Output):
        self.outputs.append(state)
        return True


class FakePxnXInputReader:
    """Mock XInputFeedbackAdapter representing a PXN-P50S on XInput."""

    feedback_kind = "xinput"
    supports_hd_audio = False
    supports_triggers = False
    auto_boost = False

    def __init__(
        self,
        *,
        index=0,
        name="PXN-P50S Controller",
        vid=0,
        pid=0,
        hid_path=r"\\?\hid#vid_11ff&pid_3331#mock",
        ready=True,
        activity=12,
    ):
        self.index = index
        self.feedback_name = name
        self.name = name
        self.vid = vid
        self.pid = pid
        self.hid_path = hid_path
        self.path = hid_path
        self.feedback_ready = ready
        self.activity = activity
        self.motor_error = ""
        self.last_xinput_code = 0
        self.write_error_count = 0
        self.target_left = 0.0
        self.target_right = 0.0
        self.written_left = 0.0
        self.written_right = 0.0
        self.outputs = []

    def write_output(self, state: Output):
        if not self.feedback_ready:
            self.write_error_count += 1
            self.last_xinput_code = 1167
            self.motor_error = "设备已断开"
            return False
        if state.direct_motors is not None:
            l, r = state.direct_motors
        else:
            l, r = state.left, state.right
        self.target_left = self.written_left = float(l)
        self.target_right = self.written_right = float(r)
        self.outputs.append((float(l), float(r), state))
        return True


class FakeNullAudio:
    """Fake audio engine with no loopback capture so tests run offline deterministically."""

    def __init__(self):
        self.lib = None
        self.stats = (0, 0, 0, 0)

    def endpoint(self, path, open_render=False):
        raise OSError("no audio endpoint in unit test")

    def capture(self, pid):
        raise OSError("capture unavailable in unit test")

    def stop_capture(self):
        pass

    def stop_render(self):
        pass

    def close(self):
        pass


class PxnIdentificationTests(unittest.TestCase):
    def test_explicit_name_matching(self):
        self.assertTrue(match_pxn_p50s(product_name="PXN-P50S"))
        self.assertTrue(match_pxn_p50s(product_name="PXN P50S Wireless Controller"))
        self.assertTrue(match_pxn_p50s(product_name="莱仕达 PXN-P50S"))
        self.assertTrue(match_pxn_p50s(product_name="pxn-p50s"))

    def test_generic_xbox_and_unrelated_models_never_misclassified(self):
        self.assertFalse(match_pxn_p50s(0x045E, 0x028E, "Xbox 360 Controller"))
        self.assertFalse(match_pxn_p50s(0x045E, 0x02EA, "Xbox Wireless Controller"))
        self.assertFalse(match_pxn_p50s(0x0079, 0x18D2, "PXN-9607X"))
        self.assertFalse(match_pxn_p50s(0, 0, ""))

    def test_configurable_vid_pid_validation_and_matching(self):
        self.assertEqual(normalize_vid_pid("0x12ab:0x34cd"), "12AB:34CD")
        self.assertEqual(normalize_vid_pid(" 045e:028e "), "045E:028E")
        with self.assertRaises(ValueError):
            normalize_vid_pid("invalid")
        with self.assertRaises(ValueError):
            normalize_vid_pid("123:4567")

        pairs = parse_vid_pid_pairs(["12AB:34CD", "bad", "0x0079:0x1800"])
        self.assertEqual(pairs, {(0x12AB, 0x34CD), (0x0079, 0x1800)})
        # Even if Windows reports generic name, explicit user-configured VID:PID matches.
        self.assertTrue(
            match_pxn_p50s(0x12AB, 0x34CD, "Xbox 360 Controller", custom_ids=["12AB:34CD"])
        )
        self.assertFalse(
            match_pxn_p50s(0x12AB, 0x9999, "Xbox 360 Controller", custom_ids=["12AB:34CD"])
        )

    def test_transport_inference_usb_bluetooth_xinput_winmm(self):
        self.assertEqual(
            infer_connection_transport(r"\\?\hid#vid_1234&pid_5678#7&123", "xinput"),
            "usb",
        )
        self.assertEqual(
            infer_connection_transport(r"\\?\hid#{00001124-0000-1000-8000-00805f9b34fb}_vid&00021234", "xinput"),
            "bluetooth",
        )
        self.assertEqual(
            infer_connection_transport(r"\\?\bthport#dev_1234", "xinput"),
            "bluetooth",
        )
        self.assertEqual(infer_connection_transport("", "xinput"), "xinput")
        self.assertEqual(infer_connection_transport("", "winmm"), "winmm")
        self.assertEqual(infer_connection_transport("", "hid-bt"), "bluetooth")
        self.assertEqual(infer_connection_transport("", "hid-usb"), "usb")

    def test_capabilities_report_honest_unverified_flags(self):
        usb_reader = FakePxnXInputReader(
            name="PXN-P50S",
            hid_path=r"\\?\hid#vid_1234&pid_5678#mock",
        )
        caps = describe_reader_capabilities(usb_reader)
        self.assertEqual(caps.device_kind, "xinput")
        self.assertEqual(caps.profile_id, PXN_P50S_ID)
        self.assertEqual(caps.transport, "usb")
        self.assertIn("XInput", caps.output_protocol)
        self.assertTrue(caps.rumble_supported)
        self.assertTrue(caps.independent_grips)
        self.assertFalse(caps.hd_haptics)
        self.assertFalse(caps.adaptive_triggers)
        self.assertFalse(caps.requires_quad_verify)
        self.assertFalse(caps.hardware_verified)

        # Also works when recognized via user-configured customIds
        generic_pxn = FakePxnXInputReader(name="Xbox 360 Controller", vid=0x12AB, pid=0x34CD)
        caps_custom = describe_reader_capabilities(generic_pxn, custom_ids=["12AB:34CD"])
        self.assertEqual(caps_custom.profile_id, PXN_P50S_ID)
        self.assertFalse(caps_custom.hardware_verified)

        bt_reader = FakePxnXInputReader(
            name="PXN-P50S",
            hid_path=r"\\?\hid#{00001812-0000-1000-8000-00805f9b34fb}#mock",
        )
        bt_caps = describe_reader_capabilities(bt_reader)
        self.assertEqual(bt_caps.transport, "bluetooth")
        self.assertFalse(bt_caps.hardware_verified)


class PxnRumbleAdapterTests(unittest.TestCase):
    def test_independent_and_dual_motor_control_and_dedup(self):
        backend = FakeXInputBackend()
        adapter = PxnP50sRumbleAdapter(
            backend, slot=1, name=PXN_P50S_DISPLAY, hid_path=r"\\?\hid#vid_1234&pid_5678#mock"
        )
        self.assertTrue(adapter.is_rumble_supported())
        caps = adapter.get_rumble_capabilities()
        self.assertTrue(caps.supported)
        self.assertEqual(caps.backend, "xinput")
        self.assertEqual(caps.transport, "usb")
        self.assertEqual(caps.max_motor_value, 65535)
        self.assertFalse(caps.hardware_verified)
        self.assertFalse(caps.supports_hd_haptics)
        self.assertFalse(caps.supports_adaptive_triggers)

        # Left only
        self.assertTrue(adapter.set_rumble(1.0, 0.0))
        self.assertEqual(backend.writes[-1], (1, 65535, 0))
        # Frequent identical write must be deduplicated
        self.assertTrue(adapter.set_rumble(1.0, 0.0))
        self.assertEqual(len(backend.writes), 1)
        # Right only
        self.assertTrue(adapter.set_rumble(0.0, 0.5))
        self.assertEqual(backend.writes[-1], (1, 0, 32768))
        # Dual motors + clamping + NaN protection
        self.assertTrue(adapter.set_rumble(1.5, float("nan")))
        self.assertEqual(backend.writes[-1], (1, 65535, 0))
        # Immediate stop
        self.assertTrue(adapter.stop_rumble())
        self.assertEqual(backend.writes[-1], (1, 0, 0))
        self.assertEqual(adapter.current_left, 0.0)
        self.assertEqual(adapter.current_right, 0.0)

    def test_set_rumble_duration_stops_on_time_without_extra_threads(self):
        backend = FakeXInputBackend()
        adapter = PxnP50sRumbleAdapter(backend, slot=0)
        before_threads = threading.active_count()
        self.assertTrue(adapter.set_rumble_duration(0.4, 0.4, 0.30, now=10.0))
        self.assertEqual(threading.active_count(), before_threads)
        self.assertEqual(backend.writes[-1], (0, round(0.4 * 65535), round(0.4 * 65535)))

        # Still active at 10.20s (deduplicated -> no redundant write)
        self.assertTrue(adapter.tick(10.20))
        self.assertEqual(len(backend.writes), 1)

        # Expires cleanly at 10.31s -> sends zero
        self.assertTrue(adapter.tick(10.31))
        self.assertEqual(backend.writes[-1], (0, 0, 0))
        self.assertIsNone(adapter.sample(10.35))

    def test_fade_rumble_ramps_up_sustains_and_ramps_down(self):
        backend = FakeXInputBackend()
        adapter = PxnP50sRumbleAdapter(backend, slot=0)
        self.assertTrue(adapter.fade_rumble(1.0, 0.5, 1.0, fade_in=0.2, fade_out=0.2, now=0.0))
        # t=0.0 -> start of fade-in (0.0)
        self.assertEqual(backend.writes[-1], (0, 0, 0))
        # t=0.1 -> halfway through fade-in (50%)
        adapter.tick(0.1)
        self.assertAlmostEqual(adapter.current_left, 0.5, places=3)
        self.assertAlmostEqual(adapter.current_right, 0.25, places=3)
        # t=0.5 -> full sustain
        adapter.tick(0.5)
        self.assertAlmostEqual(adapter.current_left, 1.0, places=3)
        self.assertAlmostEqual(adapter.current_right, 0.5, places=3)
        # t=0.9 -> halfway through fade-out (50%)
        adapter.tick(0.9)
        self.assertAlmostEqual(adapter.current_left, 0.5, places=3)
        self.assertAlmostEqual(adapter.current_right, 0.25, places=3)
        # t=1.0 -> auto-stop to 0
        adapter.tick(1.0)
        self.assertEqual(backend.writes[-1], (0, 0, 0))

    def test_disconnect_reconnect_and_slot_rebind(self):
        backend = FakeXInputBackend()
        adapter = PxnP50sRumbleAdapter(backend, slot=0)
        adapter.set_rumble_duration(0.8, 0.8, 1.0, now=1.0)
        self.assertEqual(backend.writes[-1][1], round(0.8 * 65535))

        # Disconnect stops rumble immediately and blocks further writes
        adapter.connected = False
        self.assertEqual(backend.writes[-1], (0, 0, 0))
        self.assertFalse(adapter.is_rumble_supported())
        self.assertFalse(adapter.set_rumble(0.5, 0.5))

        # Reconnect on new XInput slot 2 recovers cleanly
        adapter.rebind_slot(2, connected=True)
        self.assertTrue(adapter.is_rumble_supported())
        self.assertTrue(adapter.set_rumble(0.6, 0.4))
        self.assertEqual(backend.writes[-1], (2, round(0.6 * 65535), round(0.4 * 65535)))

        # Rebinding from active slot 2 to slot 3 zeroes old slot 2 first
        adapter.rebind_slot(3, connected=True)
        self.assertIn(2, backend.stops)

    def test_winmm_directinput_reports_unsupported_cleanly(self):
        backend = FakeXInputBackend()
        adapter = PxnP50sRumbleAdapter(backend, slot=None, transport="winmm")
        self.assertFalse(adapter.is_rumble_supported())
        caps = adapter.get_rumble_capabilities()
        self.assertFalse(caps.supported)
        self.assertEqual(caps.backend, "winmm_none")
        self.assertIn("XInput", caps.reason)
        self.assertFalse(adapter.set_rumble(0.5, 0.5))
        self.assertEqual(backend.writes, [])

    def test_write_error_accounting(self):
        backend = FakeXInputBackend(fail_slots={0})
        adapter = PxnP50sRumbleAdapter(backend, slot=0)
        self.assertFalse(adapter.set_rumble(0.5, 0.5))
        self.assertEqual(adapter.write_errors, 1)
        self.assertIn("写入失败", adapter.last_error)


class PxnServiceIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Presets(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def _make_service(self):
        svc = FeedbackService(
            store=self.store,
            audio_factory=FakeNullAudio,
            os_caps={"processLoopbackSupported": False, "reason": "unit test"},
        )
        # Keep worker non-running and drive _tick() deterministically, but mark worker alive for command() validation
        svc.worker = mock.MagicMock()
        svc.worker.is_alive.return_value = True
        return svc

    def test_config_defaults_and_custom_ids_persistence(self):
        self.assertEqual(self.store.config["pxn"]["intensity"], 1.0)
        self.assertEqual(self.store.config["pxn"]["leftGain"], 1.0)
        self.assertEqual(self.store.config["pxn"]["rightGain"], 1.0)
        self.assertEqual(self.store.config["pxn"]["customIds"], [])

        self.store.update({
            "pxn": {
                "intensity": 0.75,
                "leftGain": 0.9,
                "rightGain": 0.8,
                "customIds": ["0x12ab:0x34cd", "12ab:34cd"],  # deduped + normalized
            }
        })
        reloaded = Presets(Path(self.tmp.name))
        self.assertAlmostEqual(reloaded.config["pxn"]["intensity"], 0.75)
        self.assertEqual(reloaded.config["pxn"]["customIds"], ["12AB:34CD"])

        with self.assertRaises(ValueError):
            self.store.update({"pxn": {"customIds": ["not-a-vid-pid"]}})

    def test_per_device_preset_and_multi_controller_isolation(self):
        pxn_dev = FakePxnXInputReader(index=0, name="PXN-P50S", vid=0x12AB, pid=0x34CD)
        xbox_dev = FakePxnXInputReader(index=1, name="Xbox Wireless Controller", vid=0x045E, pid=0x02EA)

        # Auto detects PXN-P50S, keeps Xbox as generic_xinput
        p1, src1 = resolve_device_preset(self.store.config, reader=pxn_dev)
        p2, src2 = resolve_device_preset(self.store.config, reader=xbox_dev)
        self.assertEqual((p1, src1), (PXN_P50S_ID, "auto"))
        self.assertEqual((p2, src2), ("generic_xinput", "auto"))

        # Generic Xbox name with user-configured VID:PID matches PXN-P50S
        generic_pxn = FakePxnXInputReader(index=0, name="Xbox 360 Controller", vid=0x11FF, pid=0x3331)
        self.store.update({"pxn": {"customIds": ["11FF:3331"]}})
        p3, src3 = resolve_device_preset(self.store.config, reader=generic_pxn)
        self.assertEqual((p3, src3), (PXN_P50S_ID, "auto"))
        # Different Xbox device still stays generic_xinput
        p4, _ = resolve_device_preset(self.store.config, reader=xbox_dev)
        self.assertEqual(p4, "generic_xinput")

    def test_pxn_test_presets_fade_and_stop_through_service(self):
        svc = self._make_service()
        reader = FakePxnXInputReader(index=0, name="PXN-P50S")
        t0 = time.perf_counter()
        svc.latest = (t0, reader, 0, False)
        svc._tick(t0)
        self.assertTrue(svc.status["pxnActive"])
        self.assertEqual(svc.status["activeDevicePreset"], PXN_P50S_ID)

        # Trigger every preset from Section 6 (light, normal, strong, max, left, right)
        for key, spec in PXN_TEST_PRESETS.items():
            svc.command("pxn_test", {"preset": key, "duration": 0.25})
            t_run = time.perf_counter()
            svc.latest = (t_run, reader, 0, False)
            svc._tick(t_run)
            desired_reader, desired_out, _, _ = svc.writer.desired
            self.assertIs(desired_reader, reader)
            self.assertIsNotNone(desired_out.direct_motors)
            self.assertAlmostEqual(desired_out.direct_motors[0], spec["left"], places=3)
            self.assertAlmostEqual(desired_out.direct_motors[1], spec["right"], places=3)

        # Intensity & L/R gain adjustment scales output
        self.store.update({"pxn": {"intensity": 0.5, "leftGain": 0.8, "rightGain": 0.4}})
        svc.command("pxn_test", {"preset": "max", "duration": 0.25})
        t_scaled = time.perf_counter()
        svc.latest = (t_scaled, reader, 0, False)
        svc._tick(t_scaled)
        _, out_scaled, _, _ = svc.writer.desired
        self.assertAlmostEqual(out_scaled.direct_motors[0], 0.40, places=3)
        self.assertAlmostEqual(out_scaled.direct_motors[1], 0.20, places=3)

        # Fade test ramps and stops cleanly after duration
        self.store.update({"pxn": {"intensity": 1.0, "leftGain": 1.0, "rightGain": 1.0}})
        svc.command("pxn_fade", {"left": 0.8, "right": 0.8, "duration": 0.40, "fadeIn": 0.10, "fadeOut": 0.10})
        t_fade = time.perf_counter()
        svc.latest = (t_fade, reader, 0, False)
        svc._tick(t_fade)
        # Midpoint of fade (sustain)
        svc.latest = (t_fade + 0.20, reader, 0, False)
        svc._tick(t_fade + 0.20)
        _, out_mid, _, _ = svc.writer.desired
        self.assertAlmostEqual(out_mid.direct_motors[0], 0.80, places=3)
        # Immediate stop cancels envelope
        svc.command("pxn_stop", {})
        self.assertIsNone(svc._pxn_envelope)
        self.assertIsNone(svc.writer.desired[0])
        self.assertEqual(svc.writer.desired[1], RESET)

        # Switching device mid-rumble clears active PXN envelope immediately
        svc.command("pxn_test", {"preset": "strong", "duration": 1.0})
        t_sw = time.perf_counter()
        svc.latest = (t_sw, reader, 0, False)
        svc._tick(t_sw)
        self.assertIsNotNone(svc._pxn_envelope)
        other = FakeDualSenseReader()
        svc.latest = (t_sw + 0.05, other, 0, False)
        svc._tick(t_sw + 0.05)
        self.assertIsNone(svc._pxn_envelope)
        self.assertFalse(svc.status["pxnActive"])

    def test_game_event_mapping_flows_to_pxn_motors(self):
        svc = self._make_service()
        reader = FakePxnXInputReader(index=0, name="PXN-P50S")
        game = {"game_pid": 4321, "game_running": True, "foreground": True, "game_pid_reason": "ok"}
        # Publish a Vault/Jump action while game is running in fallback/smart mode (audio loopback disabled in mock)
        svc.publish(reader, game, frozenset({"vault"}), False, False, False, move_mag=0.0)
        t = time.perf_counter()
        svc._tick(t)
        # Advance 20 ms past envelope attack ramp so mixer renders peak motor output
        svc.latest = (t + 0.02, reader, 4321, True)
        svc._tick(t + 0.02)
        # Verify smart fallback mapped the game action and routed it to PXN direct_motors
        desired_reader, desired_out, _, _ = svc.writer.desired
        self.assertIs(desired_reader, reader)
        self.assertIsNotNone(desired_out.direct_motors)
        self.assertGreater(max(desired_out.direct_motors), 0.0)
        self.assertEqual(svc.status["output"], "莱仕达 PXN-P50S · XInput 双马达")
        self.assertEqual(svc.last_action, "JumpTakeoff")

        # Also verify tool action flows cleanly and honors pxn intensity scaling
        self.store.update({"pxn": {"intensity": 0.5, "leftGain": 1.0, "rightGain": 1.0}})
        t2 = t + 0.30
        svc.publish(reader, game, frozenset({"use_tool"}), False, False, False, move_mag=0.0)
        svc._tick(t2)
        svc.latest = (t2 + 0.02, reader, 4321, True)
        svc._tick(t2 + 0.02)
        self.assertEqual(svc.last_action, "ToolSwing")
        _, tool_out, _, _ = svc.writer.desired
        self.assertIsNotNone(tool_out.direct_motors)
        self.assertGreater(max(tool_out.direct_motors), 0.0)

        # Game exit / disconnect immediately stops rumble
        svc.publish(None, {"game_pid": 0, "game_running": False, "foreground": False}, frozenset(), False, False, False)
        svc._tick(t + 0.05)
        self.assertIsNone(svc.writer.desired[0])
        self.assertEqual(svc.writer.desired[1], RESET)

    def test_dualsense_compatibility_completely_unaffected(self):
        svc = self._make_service()
        ds = FakeDualSenseReader()
        t = time.perf_counter()
        svc.latest = (t, ds, 0, False)
        svc._tick(t)
        self.assertFalse(svc.status["pxnActive"])
        self.assertFalse(svc.status["betopActive"])
        self.assertTrue(svc.status["supportsHd"])
        self.assertTrue(svc.status["supportsTriggers"])
        self.assertEqual(svc.status["deviceKind"], "dualsense")

    def test_xinput_feedback_adapter_stores_hid_path(self):
        backend = FakeXInputBackend()
        adapter = XInputFeedbackAdapter(
            backend,
            index=0,
            name="PXN-P50S",
            vid=0x12AB,
            pid=0x34CD,
            hid_path=r"\\?\hid#vid_12ab&pid_34cd#mock",
        )
        self.assertEqual(adapter.hid_path, r"\\?\hid#vid_12ab&pid_34cd#mock")
        self.assertTrue(adapter.write_output(Output(0.45, 0.225, direct_motors=(0.75, 0.25))))
        self.assertEqual(backend.writes[-1], (0, round(0.75 * 65535), round(0.25 * 65535)))


if __name__ == "__main__":
    unittest.main()
