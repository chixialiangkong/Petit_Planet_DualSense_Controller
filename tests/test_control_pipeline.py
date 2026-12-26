"""Device discovery through the Windows SendInput boundary, without injecting OS events."""
import ctypes
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from gamepad.daemon import DISCONNECT_GRACE_FRAMES
from gamepad.devices import GamepadManager, JOYCAPSW
from gamepad.diagnostics_export import build_diagnostic_text
from gamepad.hid_native import NativeHidReader
from gamepad.model import Button, Device, Kind, Reading
from gamepad.sink import VK

if __package__:
    from .test_xbox_chat_regression import _Harness
else:
    from test_xbox_chat_regression import _Harness


class PipelineTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.h = self.enterContext(_Harness(Path(tmp)))
        self.d = self.h.daemon

    def test_first_press_on_other_pad_survives_switch(self):
        alt = Device(2, Kind.XBOX, "pad", transport="winmm")
        self.d.devices.append(alt)
        first = Reading(connected=True, pressed=frozenset({Button.SOUTH}))
        frames = iter([first, Reading(connected=True)])
        self.d.manager.read = lambda dev: next(frames) if dev is alt else self.h.reading
        self.h.step()
        self.assertIs(self.d._device(), alt)
        self.assertTrue(any(e.get("down") for e in self.h.user32.events))
        self.assertTrue(self.d.hub.snapshot()["output_allowed"])

    def test_rescan_does_not_suppress_same_button_on_another_pad(self):
        held = frozenset({Button.SOUTH})
        self.h.step(pressed=held)
        self.d.set_enabled(False)
        self.d._apply_scanned_devices_locked([])
        self.d._apply_scanned_devices_locked([Device(1, Kind.XBOX, "second")])
        self.d.set_enabled(True)
        self.h.user32.events.clear()
        self.h.step(pressed=held)
        self.assertTrue(any(e.get("down") for e in self.h.user32.events))

    def test_oserror_switches_to_live_pad_even_during_cooldown(self):
        alt = Device(1, Kind.XBOX, "alt")
        self.d.devices.append(alt)
        self.d._auto_switch_at = self.h.now
        def read(dev):
            if dev is alt:
                return Reading(connected=True, left_y=1)
            raise OSError("device removed")
        self.d.manager.read = read
        self.h.advance_idle(DISCONNECT_GRACE_FRAMES)
        self.assertIs(self.d._device(), alt)
        self.assertIn(VK["W"], self.d.sink._keys)

    def test_focus_pause_capture_and_recovery(self):
        self.h.user32.foreground_ok = False
        self.h.step(ly=1)
        self.assertFalse(self.d.hub.snapshot()["output_allowed"])
        self.h.user32.foreground_ok = True
        self.d.set_capture(True)
        self.h.step(ly=1)
        self.d.set_capture(False)
        self.d.set_enabled(False)
        self.h.step(ly=1)
        self.assertEqual(self.h.user32.events, [])
        self.d.set_enabled(True)
        self.h.step(ly=1)
        self.assertIn(VK["W"], self.d.sink._keys)
        self.h.user32.foreground_ok = False
        self.h.step()
        self.assertFalse(self.d.sink._keys)

    def test_failed_send_is_retained_after_retry_and_focus_loss(self):
        self.h.step()
        self.assertEqual(self.d.hub.snapshot()["send_stats"]["accepted"], 0)
        def fail(*args):
            ctypes.set_last_error(5)
            return 0
        with patch.object(self.h.user32, "SendInput", fail):
            self.h.step(ly=1)
        self.assertNotIn(VK["W"], self.d.sink._keys)
        self.h.step(ly=1)
        self.assertIn(VK["W"], self.d.sink._keys)
        self.h.user32.foreground_ok = False
        self.h.step()
        snapshot = self.d.hub.snapshot()
        stats = snapshot["send_stats"]
        self.assertGreater(stats["accepted"], 0)
        self.assertGreater(stats["rejected"], 0)
        self.assertEqual(stats["error"], 5)
        self.assertIn("最近失败错误码: 5", build_diagnostic_text(snapshot))

    def test_browser_and_launcher_never_match_even_with_cached_title(self):
        import gamepad.sink as sink
        for exe in ("msedge.exe", "PetitPlanetLauncher.exe", ""):
            with patch.object(sink, "_window_process_exe", return_value=exe), \
                 patch.object(sink, "_window_title", return_value="星布谷地 - Petit Planet"), \
                 patch.object(sink, "_window_class", return_value="chrome_widgetwin_1"), \
                 patch.object(sink, "_window_alive", return_value=True):
                self.assertFalse(sink._matches_game(11))
                self.assertFalse(sink._cached_window_valid(11))

    def test_focus_race_never_caches_an_unrelated_window(self):
        import gamepad.sink as sink
        with patch.object(sink, "is_game_foreground", sink._DEFAULT_IS_GAME_FOREGROUND), \
             patch.object(sink, "_matches_game", side_effect=lambda hwnd: hwnd == 22), \
             patch.object(self.h.user32, "GetForegroundWindow", side_effect=[11, 22, 22, 11, 11]):
            self.assertFalse(self.d.sink._is_target_foreground(100))
            self.assertFalse(self.d.sink._is_target_foreground(100.01))
            self.assertEqual(self.d.sink._fg_ok_hwnd, 0)

    def test_hid_enumeration_failure_still_polls_other_backends(self):
        stop = Mock()
        stop.is_set.side_effect = lambda: stop.wait.call_count >= 1
        self.d.manager.scan = Mock(return_value=[self.h.device])
        with patch("gamepad.daemon.list_hid_pads", side_effect=OSError), \
             patch("gamepad.daemon._log_runtime_error"), \
             patch("gamepad.daemon.other_petitpad_count", return_value=0), \
             patch("gamepad.daemon.game_status", return_value={}):
            self.d._background_monitor(stop)
        self.d.manager.scan.assert_called_once_with(pads=[])


class BackendTests(unittest.TestCase):
    def setUp(self):
        self.x = Mock()
        self.x.state.return_value = None
        self.x.activity.return_value = 0
        self.w = Mock(available=True)
        self.w.device_count.return_value = 2
        self.w.probe.return_value = None
        self.m = GamepadManager(xinput=self.x, winmm=self.w)
        self.sony = dict(vid=0x054C, pid=0x0CE6, path="fake", product="DualSense")

    def test_worker_dies_and_next_scan_reopens(self):
        reader = NativeHidReader("fake", 0x054C, 0x0CE6, "DualSense")
        reader.connected = True
        self.m._hid_readers["fake"] = reader
        with patch.object(reader, "_read_loop", side_effect=OSError), self.assertRaises(OSError):
            reader._loop()
        self.assertFalse(reader.connected)
        with patch.object(NativeHidReader, "start", return_value=False) as start:
            self.m.scan([self.sony])
            start.assert_called_once()

    def test_switch_control_reply_does_not_change_input_timeout(self):
        reader = NativeHidReader("fake", 0x057e, 0x2009, "Pro")
        reader.connected = True
        reader._writable = False
        reader._opened_at = 90
        reader._handle = 1
        reader._thread = __import__("threading").current_thread()
        reader._read_heartbeat = 102
        reader.read_timeouts = 10
        with patch("gamepad.hid_native.time.monotonic", return_value=100):
            reader._handle_frame(bytes([0x3f, 0, 0, 8]) + b"\x00\x80" * 4)
            reader._handle_frame(bytes([0x09]) + bytes(15))
        self.assertEqual(reader.last_report_id, 9)
        with patch("gamepad.hid_native.time.monotonic", return_value=102):
            self.assertTrue(reader.read().data_ok)
        reader._read_heartbeat = 119.9
        self.assertFalse(reader.input_stalled(120))

    def test_silent_stream_recovery_is_rate_limited(self):
        reader = NativeHidReader("fake", 0x054C, 0x0CE6, "DualSense")
        reader.connected = True
        reader._opened_at = 100
        reader.read_timeouts = 60
        self.m._hid_readers["fake"] = reader
        self.assertFalse(reader.input_stalled(105))
        # A lone malformed prefix cannot identify a change-only pad. The
        # preceding test covers a successfully parsed, long-held 0x3F input.
        reader._handle_frame(b"\x3f")
        self.assertEqual(reader.frames_received, 0)
        self.assertTrue(reader.input_stalled(200))
        reader.last_report_id = 0
        with patch("gamepad.devices.time.monotonic", return_value=110), \
             patch.object(NativeHidReader, "start", return_value=False) as start:
            self.m.scan([self.sony])
            reader.connected = True
            self.m._hid_readers["fake"] = reader
            self.m.scan([self.sony])
            start.assert_called_once()

    def test_one_bad_slot_or_battery_query_does_not_block_others(self):
        self.x.state.side_effect = [OSError(), object(), None, None]
        self.x.battery.side_effect = OSError()
        self.x.read.return_value = Reading(connected=True, left_x=1)
        self.w.probe.side_effect = [OSError(), None]
        with patch.object(NativeHidReader, "start", side_effect=OSError):
            devices = self.m.scan([self.sony])
        dev = next(d for d in devices if d.transport == "xinput")
        self.assertEqual(dev.index, 1)
        self.assertEqual(self.m.read(dev).left_x, 1)

    def test_hid_and_winmm_different_orders_and_identical_models(self):
        twin = dict(vid=0x20bc, pid=0x5500, product="Twin USB Joystick")
        self.w.probe.return_value = object()
        self.w.caps.return_value = JOYCAPSW(wMid=twin["vid"], wPid=twin["pid"])
        with patch.object(NativeHidReader, "start", return_value=False):
            devices = self.m.scan([self.sony, twin])
        self.assertEqual([(d.index, d.usb_id) for d in devices if d.transport == "winmm"],
                         [(0, "20BC:5500"), (1, "20BC:5500")])
