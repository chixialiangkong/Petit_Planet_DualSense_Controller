"""Win10 KP20 receiver-only camera tests. All input and output are simulated."""
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import PropertyMock, patch

from gamepad import sink
from gamepad.betop_kunpeng20 import use_receiver_camera
from gamepad.devices import _is_generic_hid_product, discover
from gamepad.engine import Engine, EngineConfig
from gamepad.model import Reading
from test_xbox_chat_regression import _Harness


WIN10 = (10, 0, 19045)
WIN11 = (10, 0, 22631)


class ReceiverCameraTests(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.h = self.enterContext(_Harness(Path(root), name="北通 鲲鹏 20", vid=0x20BC, pid=0x5159))
        self.dev = self.h.device
        self.dev.connection_mode = "2.4g_receiver"
        self.dev.connection_confidence = "high"
        self.d = self.h.daemon
        self.d._windows_version = WIN10
        self.xi = SimpleNamespace(stale_slots=set(), warming_slots=set(), stalled_slots=set())
        self.d.manager.xinput = self.xi
        self.enterContext(patch.object(sink.InputSink, "pacer_active", new_callable=PropertyMock, return_value=True))
        self.enterContext(patch.object(sink.time, "perf_counter", lambda: self.h.now))

    def test_scope(self):
        self.assertTrue(use_receiver_camera(self.dev, WIN10))
        for pid in (0x5159, 0x5191):
            with patch.object(self.dev, "pid", pid):
                self.assertTrue(use_receiver_camera(self.dev, WIN10))
        for os in [(10, 0, 22000), (10, 0, 26300), (0, 0, 0), (6, 3, 9600)]:
            self.assertFalse(use_receiver_camera(self.dev, os))
        for field, value in [("connection_mode", "usb_wired"), ("connection_mode", "bluetooth_ble"),
                             ("pid", 0x5158), ("pid", 0x5190), ("identity_stale", True),
                             ("connection_confidence", "low"), ("connection_mode", "unconfirmed"),
                             ("transport", "winmm"), ("path", "BTHLE#test")]:
            with self.subTest(field=field, value=value), patch.object(self.dev, field, value):
                self.assertFalse(use_receiver_camera(self.dev, WIN10))
        self.dev.vid, self.dev.pid, self.dev.name = 0x045e, 0x028e, "Xbox 360 Controller"
        self.assertFalse(use_receiver_camera(self.dev, WIN10))

    def test_receiver_and_usb_switch(self):
        baseline = Engine()
        wireless = Engine()
        for i in range(48):
            y = .06 * (-1)**(i//6)
            self.h.step(rx=.9, ry=y)
            cmd = wireless.step(Reading(connected=True, right_x=.9, right_y=y), 1/120, receiver_camera=True)
            other = baseline.step(Reading(connected=True, right_x=.9, right_y=y), 1/120)
            self.assertAlmostEqual(self.d.sink._pacer_target[1], -cmd.look_y * sink.LOOK_SPEED)
        self.assertLess(abs(cmd.look_y), abs(other.look_y))
        self.assertTrue(self.d.hub.snapshot()["kp20_receiver_camera"])
        self.dev.pid, self.dev.connection_mode = 0x5158, "usb_wired"
        baseline.reset()
        for i in range(36):
            y = .06 * (-1)**(i//6)
            self.h.step(rx=.9, ry=y)
            cmd = baseline.step(Reading(connected=True, right_x=.9, right_y=y), 1/120)
            self.assertEqual(self.d.sink._pacer_target[:2], (cmd.look_x*1500, -cmd.look_y*1500))

        self.assertFalse(self.d.hub.snapshot()["kp20_receiver_camera"])

    def warm_and_expire(self):
        for _ in range(30):
            self.h.step(rx=.65)
        speed = self.d.sink._pacer_target[0]
        self.assertGreater(speed, 500)
        self.xi.stale_slots.add(0)
        self.h.step(connected=False)
        self.assertEqual(self.d.sink._pacer_target[:2], (0., 0.))
        self.h.step(connected=False)
        self.assertEqual(self.d.sink._pacer_target[:2], (0., 0.))
        self.xi.stale_slots.clear()
        return speed

    def test_resume_only_from_matching_fresh_input(self):
        speed = self.warm_and_expire()
        self.h.step(rx=.65)
        self.assertAlmostEqual(self.d.sink._pacer_target[0], speed, places=3)
        self.warm_and_expire()
        self.h.step()
        self.assertEqual(self.d.sink._pacer_target[:2], (0., 0.))
        self.warm_and_expire()
        self.h.step(rx=-.65)
        self.assertLess(self.d.sink._pacer_target[0], 0.)
        self.assertLess(abs(self.d.sink._pacer_target[0]), speed*.5)

    def test_no_resume_on_generation_change_or_long_gap(self):
        speed = self.warm_and_expire()
        self.dev.session_generation += 1
        self.h.step(rx=.65)
        self.assertLess(self.d.sink._pacer_target[0], speed*.5)
        self.warm_and_expire()
        self.h.now += .2
        self.h.step(rx=.65)
        self.assertLess(self.d.sink._pacer_target[0], speed*.5)

    def test_disconnect_and_warming_stop_immediately_after_stale(self):
        speed = self.warm_and_expire()
        self.xi.warming_slots.add(0)
        self.h.step(connected=False)
        self.assertEqual(self.d.sink._pacer_target[:2], (0., 0.))
        self.xi.warming_slots.clear()
        self.h.step(rx=.65)
        self.assertLess(self.d.sink._pacer_target[0], speed*.5)
        self.warm_and_expire()
        self.h.step(connected=False)
        self.assertEqual(self.d.sink._pacer_target[:2], (0., 0.))
        self.h.step(rx=.65)
        self.assertLess(self.d.sink._pacer_target[0], speed*.5)

    def test_steady_diagonal_reversal_center_and_disabled_smoothing(self):
        for x, y in [(.65, .045), (.045, .65), (-.8, .45), (.9, 0)]:
            e = Engine()
            reading = Reading(connected=True, right_x=x, right_y=y)
            for _ in range(90):
                cmd = e.step(reading, 1/120, receiver_camera=True)
            raw = Engine(EngineConfig(look_smoothing=0)).step(reading, 1/120, receiver_camera=True)
            self.assertAlmostEqual(cmd.look_x, raw.look_x, places=6)
            self.assertAlmostEqual(cmd.look_y, raw.look_y, places=6)
            rev = e.step(Reading(connected=True, right_x=-x, right_y=-y), 1/120, receiver_camera=True)
            self.assertLess(rev.look_x*x+rev.look_y*y, 0.)
            zero = e.step(Reading(connected=True), 1/120, receiver_camera=True)
            self.assertEqual((zero.look_x, zero.look_y), (0., 0.))

    def test_no_resume_after_focus_loss_or_session_change(self):
        speed = self.warm_and_expire()
        self.dev.session_key = "new-controller"
        self.h.step(rx=.65)
        self.assertLess(self.d.sink._pacer_target[0], speed*.5)
        self.warm_and_expire()
        self.h.user32.foreground_ok = False
        self.h.step(rx=.65)
        self.assertEqual(self.d.sink._pacer_target[:2], (0., 0.))

    def test_usb_stale_path_keeps_standard_acceleration(self):
        self.dev.pid, self.dev.connection_mode = 0x5190, "usb_wired"
        speed = self.warm_and_expire()
        self.h.step(rx=.65)
        self.assertAlmostEqual(self.d.sink._pacer_target[0]/speed, .41, delta=.01)

    def test_diagnostics_name_the_active_profile(self):
        from gamepad.diagnostics_export import build_diagnostic_text
        self.h.step(rx=.65)
        self.assertIn("Win10 鲲鹏20 接收器视角优化 已启用", build_diagnostic_text(self.d.hub.snapshot()))

    def test_warming_clears_stale_since_and_focus_loss_clears_receiver_look(self):
        self.warm_and_expire()
        self.assertIsNotNone(self.d._stale_since)
        self.assertIsNotNone(self.d._receiver_look)
        self.xi.warming_slots.add(0)
        self.h.step(connected=False)
        self.assertIsNone(self.d._stale_since)
        self.assertIsNone(self.d._receiver_look)
        self.xi.warming_slots.clear()

        # Real-time focus loss during a stale frame clears _receiver_look even if cached gstat lags.
        self.warm_and_expire()
        self.assertIsNotNone(self.d._receiver_look)
        self.xi.stale_slots.add(0)
        self.h.user32.foreground_ok = False
        self.d._refresh_game_status = lambda _now: {"game_running": True, "game_pid": 4321, "foreground": True, "uipi_blocked": False}
        self.h.step(connected=False)
        self.assertIsNone(self.d._receiver_look)
        self.xi.stale_slots.clear()

    def test_discover_end_to_end_receiver_camera_high_and_medium_confidence(self):
        class _OneSlotXInput:
            def state(self, index):
                return object() if index == 0 else None

            def activity(self, index):
                return 3 if index == 0 else 0

            def generation(self, index):
                return 1

        backend = _OneSlotXInput()

        # 1) Known 2.4G PIDs -> high confidence, enabled on Win10 only.
        for vid, pid in ((0x20BC, 0x5159), (0x20BC, 0x5191), (0x20DD, 0x5191)):
            with self.subTest(vid=hex(vid), pid=hex(pid)):
                devs = discover(
                    backend,
                    hid_pads=[{"vid": vid, "pid": pid, "product": "Controller (Xbox 360 For Windows)",
                               "path": rf"\\?\hid#vid_{vid:04x}&pid_{pid:04x}&ig_00#test"}],
                    include_native_hid=False,
                    query_battery=False,
                )
                self.assertEqual(len(devs), 1)
                self.assertEqual(devs[0].connection_mode, "2.4g_receiver")
                self.assertEqual(devs[0].connection_confidence, "high")
                self.assertTrue(use_receiver_camera(devs[0], WIN10))
                self.assertFalse(use_receiver_camera(devs[0], WIN11))

        # 2) Non-table PID / generic Xbox VID:PID with explicit KP20 2.4G product string -> medium confidence!
        for vid, pid, prod in (
            (0x045E, 0x028E, "BTP-KP20EB"),
            (0x20BC, 0x5199, "BTP-KP20D XINPUT DONGLE"),
            (0x045E, 0x028E, "BETOP Kunpeng 20 2.4G Receiver"),
            (0x045E, 0x028E, "北通鲲鹏20 接收器"),
        ):
            with self.subTest(prod=prod):
                devs = discover(
                    backend,
                    hid_pads=[{"vid": vid, "pid": pid, "product": prod,
                               "path": rf"\\?\hid#vid_{vid:04x}&pid_{pid:04x}&ig_00#test"}],
                    include_native_hid=False,
                    query_battery=False,
                )
                self.assertEqual(len(devs), 1)
                dev = devs[0]
                self.assertEqual(dev.name, "北通鲲鹏 20")
                self.assertEqual(dev.product_name, prod)
                self.assertEqual(dev.connection_mode, "2.4g_receiver")
                self.assertEqual(dev.connection_confidence, "medium")
                self.assertTrue(use_receiver_camera(dev, WIN10))
                self.assertFalse(use_receiver_camera(dev, WIN11))

                # Partial/empty HID scan preserves product_name and keeps Win10 receiver optimization enabled.
                rescan = discover(
                    backend,
                    hid_pads=[],
                    include_native_hid=False,
                    previous_slots={0: dev},
                    query_battery=False,
                )
                self.assertEqual(len(rescan), 1)
                self.assertEqual(rescan[0].product_name, prod)
                self.assertEqual(rescan[0].connection_mode, "2.4g_receiver")
                self.assertTrue(use_receiver_camera(rescan[0], WIN10))

        # 3) Negative controls through discover(): wired, Bluetooth, generic Xbox, KP50, and ambiguous coexistence.
        for label, pads in (
            ("usb_5158", [{"vid": 0x20BC, "pid": 0x5158, "product": "BTP-KP20D XINPUT WIRED",
                           "path": r"\\?\hid#vid_20bc&pid_5158&ig_00#test"}]),
            ("usb_5190", [{"vid": 0x20BC, "pid": 0x5190, "product": "Kunpeng 20",
                           "path": r"\\?\hid#vid_20bc&pid_5190&ig_00#test"}]),
            ("name_wired_en", [{"vid": 0x045E, "pid": 0x028E, "product": "BTP-KP20D XINPUT WIRED",
                                "path": r"\\?\hid#vid_045e&pid_028e&ig_00#test"}]),
            ("name_wired_cn", [{"vid": 0x045E, "pid": 0x028E, "product": "北通鲲鹏20 有线",
                                "path": r"\\?\hid#vid_045e&pid_028e&ig_00#test"}]),
            ("name_bt_cn", [{"vid": 0x045E, "pid": 0x028E, "product": "北通鲲鹏20 蓝牙",
                             "path": r"\\?\hid#vid_045e&pid_028e&ig_00#test"}]),
            ("bt_path_overrides_pid", [{"vid": 0x20BC, "pid": 0x5159, "product": "BTP-KP20EB",
                                        "path": r"\\?\hid#{00001124-0000-1000-8000-00805f9b34fb}#test"}]),
            ("generic_xbox", [{"vid": 0x045E, "pid": 0x028E, "product": "Xbox 360 Controller for Windows",
                               "path": r"\\?\hid#vid_045e&pid_028e&ig_00#test"}]),
            ("kunpeng50", [{"vid": 0x20BC, "pid": 0x5134, "product": "北通鲲鹏 50 2.4G 接收器",
                            "path": r"\\?\hid#vid_20bc&pid_5134&ig_00#test"}]),
            ("usb_and_24g_ambiguous", [
                {"vid": 0x20BC, "pid": 0x5158, "product": "BTP-KP20D XINPUT WIRED",
                 "path": r"\\?\hid#vid_20bc&pid_5158&ig_00#test1"},
                {"vid": 0x20BC, "pid": 0x5159, "product": "BTP-KP20D XINPUT DONGLE",
                 "path": r"\\?\hid#vid_20bc&pid_5159&ig_00#test2"},
            ]),
        ):
            with self.subTest(case=label):
                devs = discover(backend, hid_pads=pads, include_native_hid=False, query_battery=False)
                self.assertEqual(len(devs), 1)
                self.assertFalse(use_receiver_camera(devs[0], WIN10))

    def test_generic_hid_product_filter_preserves_explicit_xinput_model_names(self):
        for generic in (
            "",
            "HID-compliant game controller",
            "符合 HID 标准的游戏控制器",
            "HID 兼容游戏控制器",
            "XINPUT compatible HID device",
            "XInput Controller",
            "XInput Gamepad",
        ):
            with self.subTest(generic=generic):
                self.assertTrue(_is_generic_hid_product(generic))

        for explicit in (
            "BTP-KP20D XINPUT DONGLE",
            "BTP-KP20D XINPUT WIRED",
            "Controller (BTP-KP20D XINPUT DONGLE)",
            "BETOP Kunpeng 20 XInput 2.4G",
            "Flydigi Direwolf 4 XInput",
        ):
            with self.subTest(explicit=explicit):
                self.assertFalse(_is_generic_hid_product(explicit))


class OutputReplayTests(unittest.TestCase):
    @staticmethod
    def replay(receiver, vertical):
        output = sink.InputSink()
        engine = Engine()
        clock = SimpleNamespace(t=1., poll=1)
        frames = [[0, 0] for _ in range(300)]

        def update(i):
            axes = (.9, .06 * (-1)**(i//6))
            x, y = axes[::-1] if vertical else axes
            cmd = engine.step(Reading(connected=True, right_x=x, right_y=y),
                              1/120, receiver_camera=receiver)
            output.set_look_velocity(cmd.look_x*sink.LOOK_SPEED, -cmd.look_y*sink.LOOK_SPEED)

        def advance(dt):
            clock.t += dt
            if clock.t >= 6 - 1e-9:
                output._pacer_stop.set()
            if clock.t + 1e-9 >= 1 + clock.poll/120:
                update(clock.poll)
                clock.poll += 1

        def capture(dx, dy):
            frame = frames[int((clock.t - 1 + 1e-8)*60)]
            frame[0] += dx
            frame[1] += dy
            return True

        output._move = capture
        fake = SimpleNamespace(perf_counter=lambda: clock.t, sleep=advance)
        with patch.object(sink, "time", fake), patch.object(sink, "USER32", None), \
                patch.object(sink, "KERNEL32", None), patch.object(
                    output._pacer_wake, "wait", side_effect=AssertionError("unexpected camera stop")):
            update(0)
            output._look_pacer_loop()
        return tuple(sum(abs(frame[axis]) for frame in frames[60:]) for axis in (0, 1))

    def test_120hz_to_500hz_output_at_60fps(self):
        for vertical in (False, True):
            normal = self.replay(False, vertical)
            fixed = self.replay(True, vertical)
            major = int(vertical)
            self.assertEqual(fixed[major], normal[major])
            self.assertLess(fixed[1-major], normal[1-major]*.5)
