"""Camera timing with fake endpoints. No OS mouse input or motor writes."""
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, PropertyMock, patch

from gamepad import sink
from gamepad.devices import GamepadManager, XInputBackend
from gamepad.engine import (
    AXIAL_BASE_THRESHOLD,
    AXIAL_MAX_RUMBLE_BOOST,
    AXIAL_RELEASE_DECAY_SEC,
    AXIAL_RUMBLE_ACTIVE_FLOOR,
    Engine,
    EngineConfig,
    RumbleAwareAxialSuppressor,
)
from gamepad.model import Reading
from gamepad.winmm_axes import StickSession
from test_xbox_chat_regression import _Harness
import math


class CameraGapTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.h = self.enterContext(_Harness(Path(temp)))
        self.d = self.h.daemon
        self.s = self.d.sink
        self.enterContext(patch.object(sink.InputSink, "pacer_active",
                                       new_callable=PropertyMock, return_value=True))
        self.enterContext(patch.object(sink.time, "perf_counter", lambda: self.h.now))
        self.h.step(rx=1.)

    def test_one_missing_poll_keeps_velocity_but_never_renews_it(self):
        vx, vy, expiry, _ = self.s._pacer_target
        self.assertGreater(vx, 0.)
        last = self.h.now
        self.h.step(connected=False)
        self.assertEqual(self.s._pacer_target[:2], (vx, vy))
        self.assertLess(self.s._pacer_target[2], expiry)
        self.assertAlmostEqual(self.s._pacer_target[2], last + .020)
        self.h.step(rx=1.)
        self.assertGreater(self.s._pacer_target[0], vx)
        self.assertAlmostEqual(self.s._pacer_target[2], self.h.now + .045)
        self.h.step(rx=0.)
        self.assertEqual(self.s._pacer_target[:2], (0., 0.))
        self.assertEqual(self.h.user32.events, [])

    def test_second_gap_or_late_first_gap_stops_immediately(self):
        self.h.step(connected=False)
        self.h.step(connected=False)
        self.assertEqual(self.s._pacer_target[0], 0.)
        self.h.step(rx=1.)
        self.h.step(connected=False, dt=.021)
        self.assertEqual(self.s._pacer_target[0], 0.)

    def test_focus_loss_during_first_gap_stops(self):
        self.h.user32.foreground_ok = False
        self.h.step(connected=False)
        self.assertEqual(self.s._pacer_target[0], 0.)

    def test_explicit_hid_removal_during_first_gap_stops(self):
        self.h.device.native_hid = True
        self.d.manager.read = lambda _: Reading(connected=False, data_ok=False)
        self.h.step()
        self.assertEqual(self.s._pacer_target[0], 0.)

    def test_mouse_mode_does_not_coast(self):
        self.d._mouse_mode = True
        self.h.step(connected=False)
        self.assertEqual(self.s._pacer_target[0], 0.)

    def test_pause_and_capture_cancel_target(self):
        self.d.set_enabled(False)
        self.assertEqual(self.s._pacer_target[0], 0.)
        self.d.set_enabled(True)
        self.h.step(rx=1.)
        self.assertGreater(self.s._pacer_target[0], 0.)
        self.d.set_capture(True)
        self.h.step(connected=False)
        self.assertEqual(self.s._pacer_target[0], 0.)

    def test_same_nonzero_speed_wakes_after_expiry(self):
        self.s._pacer_wake.clear()
        self.h.now += .060
        self.h.step(rx=1.)
        self.assertTrue(self.s._pacer_wake.is_set())
        self.s._pacer_wake.clear()
        self.h.step(rx=1.)
        self.assertFalse(self.s._pacer_wake.is_set())


class CameraPacingTests(unittest.TestCase):
    def test_resume_during_clear_cannot_lose_wake(self):
        s = sink.InputSink()
        wake = s._pacer_wake = Mock()
        wake.clear.side_effect = lambda: s.set_look_velocity(1500., 0., allow_any_window=True)
        wake.wait.side_effect = AssertionError("fresh target would wait another 50 ms")
        s._move = Mock(side_effect=lambda x, y: s._pacer_stop.set())
        s._look_pacer_loop()
        s._move.assert_called_once_with(3, 0)

    def test_ten_seconds_at_500hz_with_isolated_missed_polls(self):
        s = sink.InputSink()
        clock = SimpleNamespace(t=100., poll=1)
        steps = []
        s._move = lambda x, y: steps.append((clock.t, x, y))

        def advance(dt):
            clock.t += dt
            if clock.t + 1e-9 >= 100 + clock.poll / 120:
                if clock.poll % 60 == 0:
                    s.limit_look_gap()
                else:
                    s.set_look_velocity(1500., 0.)
                clock.poll += 1
            if clock.t >= 110 - 1e-9:
                s._pacer_stop.set()

        fake = SimpleNamespace(perf_counter=lambda: clock.t, sleep=advance)
        with patch.object(sink, "time", fake), patch.object(sink, "USER32", None), \
             patch.object(s._pacer_wake, "wait", side_effect=AssertionError("unexpected sleep")):
            s.set_look_velocity(1500., 0.)
            s._look_pacer_loop()
        self.assertEqual(len(steps), 5000)
        self.assertAlmostEqual(sum(x for _, x, _ in steps), 15000, delta=1)
        self.assertLess(max(b[0] - a[0] for a, b in zip(steps, steps[1:])), .00201)

    def test_winmm_continuous_end_stops_for_all_layouts(self):
        for pair in ("RU", "ZR", "UV", "ZU", "RV", "ZV"):
            for edge in (0, 65535):
                with self.subTest(pair=pair, edge=edge):
                    session = StickSession((), {a: (0, 65535) for a in "XY"+pair}, {})
                    axis = "dw" + pair[0] + "pos"
                    raw = SimpleNamespace(**{"dw"+a+"pos": 32767 for a in "XY"+pair})
                    for i in range(3):
                        session.sample(raw, i/120)
                    setattr(raw, axis, edge)
                    for i in range(3, 1444):
                        _, right, _, diag = session.sample(raw, i/120)
                        self.assertEqual(right[0], 1 if edge else -1)
                        self.assertFalse(diag["frozen"])
                    self.assertTrue(session.sample(raw, 18.)[3]["frozen"])


class BatteryIsolationTests(unittest.TestCase):
    def test_blocked_query_does_not_hold_either_input_lock(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        h = self.enterContext(_Harness(Path(temp)))
        entered, release, stop = threading.Event(), threading.Event(), threading.Event()
        backend = XInputBackend()
        backend.available = True

        def battery(index, kind, ptr):
            entered.set()
            release.wait(3)
            ptr._obj.BatteryType = 1
            return 0

        backend.dll = SimpleNamespace(XInputGetState=lambda i, p: 0 if i == 0 else 1167,
                                      XInputGetBatteryInformation=battery)
        manager = h.daemon.manager = GamepadManager(backend, SimpleNamespace(available=False))
        with patch("gamepad.daemon.list_hid_pads", return_value=[]), \
             patch("gamepad.daemon.other_petitpad_count", return_value=0), \
             patch("gamepad.daemon.game_status", return_value={}):
            thread = threading.Thread(target=h.daemon._background_monitor, args=(stop,))
            thread.start()
            try:
                self.assertTrue(entered.wait(2))
                for lock in (h.daemon._op_lock, manager._lock):
                    self.assertTrue(lock.acquire(timeout=.1))
                    lock.release()
                dev = h.daemon._device()
                with patch.object(backend, "battery", side_effect=AssertionError("input thread queried battery")):
                    self.assertTrue(manager.read(dev).connected)
            finally:
                stop.set()
                release.set()
                thread.join(3)
            self.assertFalse(thread.is_alive())
            self.assertEqual(dev.battery, 100)
            self.assertEqual(manager.scan([])[0].battery, 100)

    def test_late_result_discarded_after_slot_loss(self):
        backend = XInputBackend()
        backend.available = True

        def battery(index, kind, ptr):
            backend.state(index)
            ptr._obj.BatteryType = 1
            return 0

        backend.dll = SimpleNamespace(XInputGetState=lambda i, p: 1167,
                                      XInputGetBatteryInformation=battery)
        self.assertIsNone(backend.battery(0))
        self.assertNotIn(0, backend._battery_cache)


class CameraJitterRegressionTests(unittest.TestCase):
    """PC 版 v2.0.8 右摇杆视角抖动专项修复回归测试。"""

    def test_horizontal_pan_with_1bit_vertical_noise_zero_unexpected_dy(self):
        """回归测试 1：持续 9 秒向右推摇杆 + 纵轴 127/128 交替跳变，非预期纵向移动降至 0 帧。"""
        # 覆盖 8-bit 摇杆常见两种 127/128 归一化表达：(127-127.5)/127.5 vs (128-127.5)/127.5
        # 以及 center=128 时的 -1/127 vs 0、-1/127 vs +1/127。
        for y_pair in (
            ((127.0 - 127.5) / 127.5, (128.0 - 127.5) / 127.5),
            (-1.0 / 127.0, 0.0),
            (-1.0 / 127.0, 1.0 / 127.0),
        ):
            with self.subTest(y_pair=y_pair):
                eng = Engine(EngineConfig())
                s = sink.InputSink()
                clock = SimpleNamespace(t=0.0)
                moves: list[tuple[float, int, int]] = []
                s._move = lambda dx, dy: moves.append((clock.t, dx, dy)) or True
                poll = [0]

                def feed():
                    ry = y_pair[poll[0] % 2]
                    cmd = eng.step(Reading(connected=True, right_x=1.0, right_y=ry), dt=1.0 / 120.0)
                    s.set_look_velocity(
                        cmd.look_x * sink.LOOK_SPEED,
                        -cmd.look_y * sink.LOOK_SPEED,
                        allow_any_window=True,
                    )
                    poll[0] += 1

                def advance(dt):
                    clock.t += dt
                    while clock.t + 1e-9 >= poll[0] / 120.0:
                        feed()
                    if clock.t >= 9.0 - 1e-9:
                        s._pacer_stop.set()

                fake = SimpleNamespace(perf_counter=lambda: clock.t, sleep=advance)
                with patch.object(sink, "time", fake), patch.object(sink, "USER32", None), \
                     patch.object(s._pacer_wake, "wait", side_effect=AssertionError("unexpected sleep")):
                    feed()
                    s._look_pacer_loop()

                self.assertGreater(len(moves), 4000)
                unexpected_dy_frames = sum(1 for _, _, dy in moves if dy != 0)
                self.assertEqual(unexpected_dy_frames, 0)
                self.assertGreater(sum(dx for _, dx, _ in moves), 13000)

    def test_uniform_rotation_60fps_variance_converges_to_deterministic_bands(self):
        """回归测试 2：按 60 FPS 模拟 25%/50%/75%/100% 匀速转动，验证每帧位移收敛区间。"""
        expected_bands = {
            0.25: (0, 1),
            0.50: (5, 6),
            0.75: (13, 15),
            1.00: (24, 27),
        }
        for ratio, (lo, hi) in expected_bands.items():
            with self.subTest(ratio=ratio):
                eng = Engine(EngineConfig(look_smoothing=0.0))
                cmd = eng.step(Reading(connected=True, right_x=ratio, right_y=0.0), dt=1.0 / 120.0)
                vx = cmd.look_x * sink.LOOK_SPEED
                s = sink.InputSink()
                clock = SimpleNamespace(t=0.0)
                moves: list[tuple[float, int, int]] = []
                s._move = lambda dx, dy: moves.append((clock.t, dx, dy)) or True
                poll = [1]

                def advance(dt):
                    clock.t += dt
                    if clock.t + 1e-9 >= poll[0] / 120.0:
                        s.set_look_velocity(vx, 0.0, allow_any_window=True)
                        poll[0] += 1
                    if clock.t >= 3.0 - 1e-9:
                        s._pacer_stop.set()

                fake = SimpleNamespace(perf_counter=lambda: clock.t, sleep=advance)
                with patch.object(sink, "time", fake), patch.object(sink, "USER32", None), \
                     patch.object(s._pacer_wake, "wait", side_effect=AssertionError("unexpected sleep")):
                    s.set_look_velocity(vx, 0.0, allow_any_window=True)
                    s._look_pacer_loop()

                buckets = [0] * 180
                for t, dx, dy in moves:
                    self.assertEqual(dy, 0)
                    idx = int(t * 60.0)
                    if 0 <= idx < 180:
                        buckets[idx] += dx
                steady = buckets[5:175]
                self.assertGreaterEqual(min(steady), lo, f"ratio={ratio}: steady={steady[:20]}")
                self.assertLessEqual(max(steady), hi, f"ratio={ratio}: steady={steady[:20]}")
                expected_mean = vx / 60.0
                self.assertAlmostEqual(sum(steady) / len(steady), expected_mean, delta=0.15)

    def test_diagonal_micro_adjustment_continuity_at_30_and_45_degrees(self):
        """回归测试 3：低幅度 30°、45° 斜向微调 dx/dy 正常响应且无明显轴向吸附死角。"""
        eng = Engine(EngineConfig(look_smoothing=0.0))
        for deg in (30.0, 45.0):
            rad = math.radians(deg)
            prev_x = prev_y = 0.0
            for radius in (0.18, 0.25, 0.35, 0.50):
                with self.subTest(deg=deg, radius=radius):
                    rx = radius * math.cos(rad)
                    ry = radius * math.sin(rad)
                    cmd = eng.step(Reading(connected=True, right_x=rx, right_y=ry), dt=1.0 / 120.0)
                    self.assertGreater(cmd.look_x, prev_x)
                    self.assertGreater(cmd.look_y, prev_y)
                    if deg == 45.0:
                        self.assertAlmostEqual(cmd.look_x, cmd.look_y, places=6)
                    else:
                        actual_deg = math.degrees(math.atan2(cmd.look_y, cmd.look_x))
                        self.assertGreater(actual_deg, 24.0)
                        self.assertLess(actual_deg, 32.0)
                    prev_x, prev_y = cmd.look_x, cmd.look_y

        # 软死区重映射连续性：刚跨过静态阈值时 y 从 0 连续爬升，无硬截断跳变
        sup = RumbleAwareAxialSuppressor()
        just_above = sup.soft_axis(AXIAL_BASE_THRESHOLD + 0.001, AXIAL_BASE_THRESHOLD)
        self.assertGreater(just_above, 0.0)
        self.assertLess(just_above, 0.002)

    def test_rumble_aware_dynamic_suppression_and_aftershock_decay(self):
        """回归测试 4：默认关闭震动致方向漂移（X=0.65,Y=0.045 在各震动强度下恒为 ~3.96°），显式开启增益仍支持余震衰减。"""
        # 1) 默认 2.0.9 配置：固定斜向输入 X=0.65, Y=0.045 在 0/0.5/1.0 震动强度下方向完全一致（~3.96°，零漂移）
        eng_default = Engine(EngineConfig(look_smoothing=0.0))
        expected_deg = math.degrees(math.atan2(0.045, 0.65))
        for rumble in (0.0, 0.5, 1.0):
            cmd = eng_default.step(Reading(connected=True, right_x=0.65, right_y=0.045), dt=1.0 / 120.0, rumble_level=rumble)
            actual_deg = math.degrees(math.atan2(cmd.look_y, cmd.look_x))
            self.assertAlmostEqual(actual_deg, expected_deg, places=4)

        # 2) 显式启用动态震动增益的抑制器仍具备上升沿抬升与线性余震衰减能力
        sup = RumbleAwareAxialSuppressor(base_axial_threshold=0.016, max_rumble_boost=0.036)
        self.assertAlmostEqual(sup.current_threshold, 0.016, places=6)
        sup.update(AXIAL_RUMBLE_ACTIVE_FLOOR * 0.8, 0.01)
        self.assertAlmostEqual(sup.current_threshold, 0.016, places=6)
        sup.update(1.0, 1.0 / 120.0)
        self.assertAlmostEqual(sup.current_threshold, 0.052, places=6)
        for _ in range(10):
            sup.update(0.0, 0.01)
        expected_mid = 0.016 + 0.036 * (1.0 - 0.10 / AXIAL_RELEASE_DECAY_SEC)
        self.assertAlmostEqual(sup.current_threshold, expected_mid, places=6)
        for _ in range(15):
            sup.update(0.0, 0.01)
        self.assertAlmostEqual(sup.current_threshold, 0.016, places=6)

    def test_pacer_dt_clamp_and_fishing_button_decoupling(self):
        """验证 500Hz 派发循环单步 dt 钳制、归零清余量以及与钓鱼按键的锁解耦。"""
        # 1) 短暂阻塞（80ms stall）恢复后单步 dt 被钳制，不产生补偿性大跳
        s = sink.InputSink()
        clock = SimpleNamespace(t=10.0)
        moves: list[tuple[int, int]] = []

        def record_move(dx, dy):
            moves.append((dx, dy))
            if len(moves) >= 2:
                s._pacer_stop.set()
            return True

        def stall_sleep(_d):
            # 模拟派发线程被短暂阻塞 80ms
            clock.t += 0.080

        s._move = record_move
        s._pacer_target = (1500.0, 0.0, 100.0, True)
        with patch.object(sink, "USER32", None), \
             patch.object(sink.time, "perf_counter", lambda: clock.t), \
             patch.object(sink.time, "sleep", stall_sleep):
            s._look_pacer_loop()

        self.assertEqual(len(moves), 2)
        # 第二步经历 80ms stall，按 LOOK_PACER_MAX_DT (0.010 <= 0.020) 钳制为 15px，绝不是 120px
        self.assertLessEqual(sink.LOOK_PACER_MAX_DT, 0.020)
        self.assertEqual(moves[1][0], round(1500.0 * sink.LOOK_PACER_MAX_DT))

        # 2) 钓鱼按键（左键/RT、E/Space）持有 _send_lock 与 _stats_lock 时，500Hz 视角脉冲无锁直达
        output = sink.InputSink()
        output._pacer_thread = threading.current_thread()
        sent_moves: list[tuple[int, int]] = []

        class _FakeU32:
            def SendInput(self, count, ptr, _size):
                item = ptr._obj
                if item.type == sink.INPUT_MOUSE and (item.mi.dwFlags & sink.MOUSEEVENTF_MOVE):
                    sent_moves.append((int(item.mi.dx), int(item.mi.dy)))
                return int(count)

        with patch.object(sink, "USER32", _FakeU32()):
            with output._send_lock, output._stats_lock:
                self.assertTrue(output._move(4, 0))
        self.assertEqual(sent_moves, [(4, 0)])
        self.assertEqual(output.send_stats()["accepted"], 1)

        # 3) 摇杆回中（dx=0, dy=0）清理残留小数余量，防止下次起手瞬跳
        sync_sink = sink.InputSink()
        sync_moves: list[tuple[int, int]] = []
        sync_sink._move = lambda dx, dy: sync_moves.append((dx, dy)) or True
        dt = 1.0 / 120.0
        sync_sink.apply_actions(
            move_x=0.0, move_y=0.0, look_x=0.4 / (sink.LOOK_SPEED * dt), look_y=0.0,
            held_actions=frozenset(), tapped_actions=frozenset(),
            allow_any_window=True, now=1.0, dt=dt,
        )
        self.assertGreater(sync_sink._carry_x, 0.0)
        sync_sink.apply_actions(
            move_x=0.0, move_y=0.0, look_x=0.0, look_y=0.0,
            held_actions=frozenset(), tapped_actions=frozenset(),
            allow_any_window=True, now=1.0 + dt, dt=dt,
        )
        self.assertEqual((sync_sink._carry_x, sync_sink._carry_y), (0.0, 0.0))
        # 下次轻推 0.2px 不应受残留 +0.4px 影响发生瞬跳
        sync_sink.apply_actions(
            move_x=0.0, move_y=0.0, look_x=0.2 / (sink.LOOK_SPEED * dt), look_y=0.0,
            held_actions=frozenset(), tapped_actions=frozenset(),
            allow_any_window=True, now=1.0 + 2 * dt, dt=dt,
        )
        self.assertEqual(sync_moves, [])
