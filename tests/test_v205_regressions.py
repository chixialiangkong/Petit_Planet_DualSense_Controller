"""Windows stability regressions. Use isolated stores and simulated I/O."""
import gc
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock
import weakref

from gamepad.devices import GamepadManager, pair_slots
from gamepad.diagnostics_export import build_diagnostic_text
from gamepad.feedback_device import Writer, Output
from gamepad.hid_native import NativeHidReader
from gamepad.model import Device, Button, Reading, Kind
from gamepad.sink import VK
if __package__:
    from .test_xbox_chat_regression import _Harness
else:
    from test_xbox_chat_regression import _Harness


class MappingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.h = _Harness(Path(temp.name))
        self.h.__enter__()
        self.addCleanup(self.h.__exit__, None, None, None)
        self.d = self.h.daemon

    def test_pause_has_one_stop_per_transition(self):
        d = self.d
        dev = self.h.device
        dev.native_hid, dev.path, dev.transport = True, "unit", "hid"
        reader = NativeHidReader("unit", 0x054c, 0x0ce6, "DualSense")
        reader.connected = True
        reader._handle = 1
        reader._write_raw = Mock(return_value=True)
        d.manager = GamepadManager(xinput=Mock(), winmm=Mock())
        d.manager._hid_readers[dev.path] = reader
        try:
            d.set_enabled(False)
            self.h.advance_idle(120)
            reader._write_raw.assert_called_once()
        finally:
            reader._handle = None

    def test_no_hid_ping_pong_or_idle_packet_takeover(self):
        d = self.d
        dev = self.h.device
        dev.native_hid, dev.transport, dev.frames = True, "hid", 40
        other = Device(1, Kind.PLAYSTATION, "second", transport="hid", native_hid=True, frames=80)
        d.devices.append(other)
        sample = Reading(connected=True, activity=100, frames=80, left_x=.01)
        d.manager.read = lambda pad: self.h.reading if pad is dev else sample
        for _ in range(4):
            self.h.step(pressed=frozenset({Button.SOUTH}), lx=1, dt=1.6)
            self.assertIs(d._device(), dev)
        self.h.step(dt=2)
        self.assertIs(d._device(), dev)
        sample.right_trigger = .95
        self.h.step(dt=.1)
        self.assertIs(d._device(), other)

    def test_unplug_manual_device_unlocks_live_winmm(self):
        d = self.d
        win = Device(3, Kind.XBOX, "win", transport="winmm")
        manual = Device(2, Kind.XBOX, "manual")
        d.devices.extend([win, manual])
        d.select_device(manual.device_id)
        d._apply_scanned_devices_locked([self.h.device, win])
        d.manager.read = lambda pad: Reading(connected=True, activity=50, left_x=.9 if pad is win else 0)
        self.h.step()
        self.assertIs(d._device(), win)

    def test_disconnect_grace_then_switch_without_scan(self):
        from gamepad.daemon import DISCONNECT_GRACE_FRAMES
        alt = Device(1, Kind.XBOX, "alt")
        self.d.devices.append(alt)
        self.d.manager.read = lambda dev: Reading(connected=dev is alt, right_x=.9)
        for _ in range(DISCONNECT_GRACE_FRAMES - 1):
            self.h.step()
        self.assertIs(self.d._device(), self.h.device)
        self.h.step()
        self.assertIs(self.d._device(), alt)

    def test_alt_failure_times_out_without_late_escape(self):
        sink = self.d.sink
        sink._keys.add(VK["LALT"])
        sink._key = Mock(return_value=False)
        args = dict(move_x=0, move_y=0, look_x=0, look_y=0, held_actions=set())
        sink.apply_actions(**args, tapped_actions={"close_ui"}, now=100)
        sink.apply_actions(**args, tapped_actions=set(), now=100.6)
        sink._key.return_value = True
        sink.apply_actions(**args, tapped_actions=set(), now=101)
        self.assertIsNone(sink._pending_enter_job)
        self.assertFalse(any(c.args == (VK["ESC"], True) for c in sink._key.call_args_list))

    def test_failed_alt_release_defers_esc(self):
        sink = self.d.sink
        sink._keys.add(VK["LALT"])
        sink._key = Mock(side_effect=lambda vk, down: vk != VK["LALT"])
        args = dict(move_x=0, move_y=0, look_x=0, look_y=0, held_actions=set(), hold_alt_override=True)
        sink.apply_actions(**args, tapped_actions={"close_ui"}, now=100)
        self.assertNotIn(VK["ESC"], sink._keys)
        self.assertFalse(sink._enter_is_pending_or_active())
        sink._key.side_effect = lambda *_: True
        sink.apply_actions(**args, tapped_actions=set(), now=100.01)
        sink.apply_actions(**args, tapped_actions=set(), now=100.09)
        self.assertIn(VK["ESC"], sink._keys)
        self.assertNotIn(VK["LALT"], sink._keys)

    def test_build_follows_successful_retry(self):
        original = self.h.user32.SendInput
        failures = [1]
        def send(*args):
            original(*args)
            if self.h.user32.events[-1].get("vk") == VK["K"] and failures:
                failures.pop()
                return 0
            return 1
        self.h.user32.SendInput = send
        self.h.step(pressed=frozenset({Button.NORTH}))
        self.assertNotIn(VK["K"], self.h.user32.key_downs())  # LB+Y grace
        self.h.step()  # released Y, first K delivery fails
        self.assertFalse(failures)
        self.assertFalse(self.d._build_mode)
        self.h.step()
        self.assertTrue(self.d._build_mode)

    def test_esc_not_counted_as_enter(self):
        self.d.input_tracer.set_enabled(True)
        for _ in range(6):
            self.h.step(pressed=frozenset({Button.EAST}))
        self.h.advance_idle()
        self.assertTrue(any(e.get("vk") == VK["ESC"] for e in self.h.user32.events))
        self.assertEqual(self.d.input_tracer.snapshot()["stats"]["enter_events"], 0)

    def test_sparse_slot(self):
        pad = {"vid": 0x20bc, "pid": 0x5191}
        self.assertEqual(pair_slots([2], [pad], activity={2: 0}), {2: pad})
        self.assertEqual(pair_slots([0, 2], [pad], activity={0: 0, 2: 0}), {0: {}, 2: {}})


class WriterTests(unittest.TestCase):
    class Reader:
        connection_generation = 1
        def write_output(self, state):
            return True

    def test_pause_before_first_worker_tick_stops_previous_reader(self):
        from gamepad.feedback_service import FeedbackService
        from gamepad.feedback_config import Presets
        with tempfile.TemporaryDirectory() as folder:
            svc = FeedbackService(Presets(Path(folder)))
            reader = self.Reader()
            reader.write_output = Mock(return_value=True)
            svc.publish(reader, {}, set(), False, False, False)
            svc.invalidate()
            svc.invalidate()
            reader.write_output.assert_called_once()

    def test_old_forced_retry_cannot_cancel_new_generation(self):
        writer = Writer()
        reader = self.Reader()
        writes = []
        reader.write_output = lambda state: writes.append(state.left) or True
        with writer._lock:
            writer._queue_stop_locked(reader, force=True, now=time.perf_counter(), delay=.05)
        reader.connection_generation += 1
        writer.set(reader, Output(.3, .2))
        writer.thread.start()
        try:
            end = time.monotonic() + 1
            while writer.pending_stop_count() and time.monotonic() < end:
                writer.set(reader, Output(.3, .2))
                time.sleep(.005)
            self.assertEqual(writer.pending_stop_count(), 0)
            self.assertEqual(writes, [0, .3])
            self.assertEqual(writer.written_motors(reader), (.3, .2))
        finally:
            writer.close()

    def test_telemetry_does_not_retain_reader(self):
        writer = Writer()
        reader = self.Reader()
        writer.force_stop([reader])
        ref = weakref.ref(reader)
        del reader
        gc.collect()
        self.assertIsNone(ref())
        self.assertFalse(writer._written)

    def test_diagnostic_values_and_private_error(self):
        for blocked in (True, False):
            error = str(OSError(2, "file", r"C:\Users\private name\secret.txt"))
            report = build_diagnostic_text({"uipi_blocked": blocked}, {
                "stopRetrying": True, "lastWriteError": error, "lastStop": {"error": error}})
            self.assertIn(f"权限匹配: {not blocked}", report)
            self.assertIn("停震重试中: True", report)
            self.assertNotIn("private", report)
            self.assertNotIn("secret.txt", report)
