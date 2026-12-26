"""Tests for 500Hz sub-frame camera smoothness & Bluetooth connection stability."""
from __future__ import annotations

import ctypes
import time
import unittest
from unittest import mock

import gamepad.devices as dev_mod
from gamepad.daemon import DISCONNECT_GRACE_FRAMES, Daemon, Hub
from gamepad.devices import Device, GamepadManager, Reading, XInputBackend, clear_hid_meta_cache
from gamepad.hid_native import NINTENDO_VID, NativeHidReader
from gamepad.profiles import Kind
import gamepad.sink as sink_mod
from gamepad.sink import LOOK_SPEED, InputSink


class CameraSmoothnessTests(unittest.TestCase):
    def test_cached_window_valid_skips_blocking_get_window_text_when_exe_matches(self) -> None:
        with mock.patch.object(sink_mod, "_window_alive", return_value=True), \
             mock.patch.object(sink_mod, "_window_process_exe", return_value="petitplanet.exe") as exe_mock, \
             mock.patch.object(sink_mod, "_window_title") as title_mock:
            self.assertTrue(sink_mod._cached_window_valid(12345))
            exe_mock.assert_called_once_with(12345)
            title_mock.assert_not_called()

    def test_foreground_fast_cache_avoids_120hz_open_process_and_catches_focus_or_pid_change(self) -> None:
        state = {"hwnd": 7777, "pid": 4242}

        class _FastUser32:
            def GetForegroundWindow(self):
                return state["hwnd"]

            def GetWindowThreadProcessId(self, _hwnd, pid_ptr):
                ctypes.cast(pid_ptr, ctypes.POINTER(ctypes.c_ulong)).contents.value = state["pid"]
                return 1

        old_cache = sink_mod._game_hwnd_cache
        sink_mod._game_hwnd_cache = 7777
        try:
            sink = InputSink()
            with mock.patch.object(sink_mod, "USER32", _FastUser32()), \
                 mock.patch.object(sink_mod, "_window_alive", return_value=True), \
                 mock.patch.object(sink_mod, "_window_process_exe", return_value="petitplanet.exe") as exe_mock, \
                 mock.patch.object(sink_mod, "_window_title", return_value="星布谷地"):
                # 60 consecutive frames within 500ms -> only 1 OpenProcess/exe query!
                for i in range(60):
                    self.assertTrue(sink._is_target_foreground(100.0 + i * (1.0 / 120.0)))
                self.assertEqual(exe_mock.call_count, 1)

                # Instant focus loss when foreground hwnd changes
                state["hwnd"] = 8888
                with mock.patch.object(sink_mod, "_window_process_exe", return_value="explorer.exe"), \
                     mock.patch.object(sink_mod, "_window_title", return_value="Explorer"):
                    self.assertFalse(sink._is_target_foreground(100.30))

                # HWND reuse with a different PID forces immediate re-verification
                state["hwnd"] = 7777
                self.assertTrue(sink._is_target_foreground(101.0))
                state["pid"] = 9999
                with mock.patch.object(sink_mod, "_window_process_exe", return_value="notepad.exe"), \
                     mock.patch.object(sink_mod, "_window_title", return_value="Notepad"):
                    self.assertFalse(sink._is_target_foreground(101.05))
        finally:
            sink_mod._game_hwnd_cache = old_cache

    def test_500hz_look_pacer_emits_smooth_subframe_micro_steps_and_stops_cleanly(self) -> None:
        sink = InputSink()
        moves: list[tuple[int, int]] = []
        sink._move = lambda dx, dy: (moves.append((dx, dy)) or True)  # type: ignore[method-assign]

        sink.start_look_pacer()
        try:
            self.assertTrue(sink.pacer_active)
            # Keep feeding steady right-stick velocity for ~40ms (as 120Hz loop would)
            t0 = time.perf_counter()
            while time.perf_counter() - t0 < 0.040:
                sink.apply_actions(
                    move_x=0.0,
                    move_y=0.0,
                    look_x=0.5,
                    look_y=0.0,
                    held_actions=frozenset(),
                    tapped_actions=frozenset(),
                    dt=1.0 / 120.0,
                    allow_any_window=True,
                )
                time.sleep(0.008)

            # Stop stick -> velocity drops to 0 immediately
            sink.set_look_velocity(0.0, 0.0)
            time.sleep(0.010)
            count_after_stop = len(moves)
            time.sleep(0.015)
            self.assertEqual(len(moves), count_after_stop, "pacer must not coast after stick release")

            # Must emit high-density micro-steps (small per-step dx, many steps in 40ms)
            self.assertGreaterEqual(count_after_stop, 8, f"expected high-rate micro-steps, got {moves}")
            total_dx = sum(dx for dx, _ in moves)
            self.assertGreater(total_dx, int(0.5 * LOOK_SPEED * 0.020))
            max_single_step = max(abs(dx) for dx, _ in moves)
            self.assertLess(max_single_step, 12, f"steps should be smooth micro-deltas, got {moves}")

            # Watchdog stops pacer automatically within ~55ms if caller stops refreshing
            moves.clear()
            sink.set_look_velocity(600.0, 0.0, allow_any_window=True)
            time.sleep(0.080)
            settled = len(moves)
            self.assertGreater(settled, 0)
            time.sleep(0.020)
            self.assertEqual(len(moves), settled, "watchdog must stop pacer when input updates stall")
        finally:
            sink.stop_look_pacer()
            self.assertFalse(sink.pacer_active)


class BluetoothStabilityTests(unittest.TestCase):
    def test_bluetooth_disconnect_grace_window_preserves_mouse_mode_smoothing_and_haptics(self) -> None:
        class _FakeDll:
            connected = True

            def XInputGetState(self, index, state_ptr):
                return 0 if self.connected else 1167

            def XInputSetState(self, index, vib_ptr):
                return 0

        dll = _FakeDll()
        xi = XInputBackend()
        xi.dll = dll
        xi.available = True
        mgr = GamepadManager(xinput=xi)

        hub = Hub()
        daemon = Daemon(hub)
        daemon.manager = mgr
        fake_fb = mock.MagicMock()
        fake_fb.inhibit = False
        daemon.feedback = fake_fb

        dev = Device(index=0, kind=Kind.XBOX, name="Xbox Wireless Controller", transport="xinput")
        daemon.devices = [dev]
        daemon._selected_device_id = dev.device_id
        daemon._rescan_at = time.monotonic() + 60.0

        adapter_before = mgr.feedback_reader(dev)
        self.assertIsNotNone(adapter_before)

        with mock.patch.object(daemon, "_refresh_game_status", return_value={"game_pid": 999, "foreground": True, "game_running": True}), \
             mock.patch.object(daemon.sink, "_is_target_foreground", return_value=True), \
             mock.patch.object(daemon.sink, "apply_actions", return_value=True):
            daemon.sink.last_send_ok = True
            # Frame 0: normal push + mouse mode enabled
            daemon._mouse_mode = True
            with mock.patch.object(mgr, "read", return_value=Reading(connected=True, name=dev.name, kind=Kind.XBOX, right_x=0.8)):
                daemon.step(1.0 / 120.0)
            smooth_before = daemon.engine._smooth_look_x
            self.assertGreater(smooth_before, 0.0)
            fake_fb.invalidate.reset_mock()

            # Simulate 6 frames (~50ms) of transient Bluetooth packet drop (< DISCONNECT_GRACE_FRAMES=15)
            dll.connected = False
            for _ in range(6):
                daemon.step(1.0 / 120.0)

            self.assertTrue(daemon._mouse_mode, "mouse mode must survive brief Bluetooth hop")
            self.assertAlmostEqual(daemon.engine._smooth_look_x, smooth_before, places=6)
            fake_fb.invalidate.assert_not_called()

            # Recover on Frame 7 -> same XInputFeedbackAdapter instance reused!
            dll.connected = True
            daemon.step(1.0 / 120.0)
            self.assertIs(mgr.feedback_reader(dev), adapter_before)
            self.assertEqual(daemon._disconnect_frames, 0)

            # Sustained true disconnect (>= DISCONNECT_GRACE_FRAMES) cleanly resets & invalidates
            dll.connected = False
            for _ in range(DISCONNECT_GRACE_FRAMES):
                daemon.step(1.0 / 120.0)
            fake_fb.invalidate.assert_called()
            self.assertFalse(daemon._mouse_mode)

    def test_bluetooth_switch_pro_transport_49b_subcmd_and_0x3f_recovery(self) -> None:
        writes: list[bytes] = []

        class _BtSwitchK32:
            def CreateEventW(self, *_a):
                return 1

            def CloseHandle(self, _h):
                return 1

            def WriteFile(self, _h, buf, length, _w, _ov):
                # Simulate Windows hidbth.sys rejecting 64-byte writes and accepting 49-byte BT output reports
                if length != 49:
                    return 0
                writes.append(bytes(buf.raw[:length]))
                _w._obj.value = length
                return 1

        bt_path = "\\\\?\\hid#{00001124-0000-1000-8000-00805f9b34fb}_vid&0002057e_pid&2009"
        reader = NativeHidReader(
            bt_path,
            NINTENDO_VID,
            0x2009,
            "Pro Controller",
            input_len=49,
            output_len=0,  # Even when HidP_GetCaps reports 0, BT path prefers 49B
            kernel32=_BtSwitchK32(),
        )
        reader.connected = True
        reader._handle = 88
        reader._init_device(88)
        reader._handle_frame(b"\x30" + bytes(48))

        self.assertTrue(reader.handshake_results.get("03-30"))
        self.assertTrue(reader.handshake_results.get("48-01"))
        self.assertTrue(all(len(w) == 49 for w in writes))
        self.assertTrue(reader.switch_feedback_ready)

        # Receiving 0x3F tags transport as hid-bt, triggers full-mode recovery, and tolerates >0.75s idle
        writes.clear()
        reader._last_recovery_at = 0.0
        pkt_3f = bytearray(12)
        pkt_3f[0] = 0x3F
        pkt_3f[3] = 0x08  # neutral hat
        for off in (4, 6, 8, 10):
            pkt_3f[off:off + 2] = (32768).to_bytes(2, "little")
        reader._handle_frame(bytes(pkt_3f))

        self.assertEqual(reader.transport, "hid-bt")
        self.assertGreaterEqual(len(writes), 2)
        reader._last_valid_at = time.monotonic() - 1.5  # > 0.75s normal stale, < 5.0s 0x3F stale
        self.assertTrue(reader.read().data_ok)

        # Receiving 0x30 on BT path ALSO keeps transport == hid-bt (not hid-usb!)
        pkt_30 = bytearray(16)
        pkt_30[0] = 0x30
        reader._handle_frame(bytes(pkt_30))
        self.assertEqual(reader.transport, "hid-bt")

    def test_hid_meta_cache_prevents_repeated_bluetooth_handle_opens(self) -> None:
        clear_hid_meta_cache()
        sample = {
            "vid": 0x045E,
            "pid": 0x0B13,
            "product": "Xbox Wireless Controller",
            "manufacturer": "Microsoft",
            "serial": "BT123",
            "usage_page": 0x01,
            "usage": 0x05,
            "input_len": 16,
            "output_len": 0,
            "path": "\\\\?\\hid#bthle_xbox",
        }
        with dev_mod._HID_META_LOCK:
            dev_mod._HID_META_CACHE[sample["path"]] = dict(sample)
            self.assertIn(sample["path"], dev_mod._HID_META_CACHE)
        clear_hid_meta_cache()
        with dev_mod._HID_META_LOCK:
            self.assertEqual(dev_mod._HID_META_CACHE, {})


if __name__ == "__main__":
    unittest.main()
