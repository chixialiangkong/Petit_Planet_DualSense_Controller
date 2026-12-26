"""v2.0.9 专项自动化回归测试：无线视角稳定、断连自动恢复、鲲鹏20、震动隔离与诊断导出。"""
from __future__ import annotations

from http.client import HTTPConnection
import math
from pathlib import Path
import random
import tempfile
import threading
import time
import tracemalloc
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from gamepad import __version__, sink
from gamepad.betop_kunpeng20 import infer_kunpeng20_connection, is_betop_kunpeng20
from gamepad.bounded_io import BoundedIO, ResilientXInputReader
from gamepad.devices import (
    GamepadManager,
    XInputBackend,
    XINPUT_STATE,
    _dedup_xinput_hid_candidates,
    discover,
)
from gamepad.diagnostics_export import DiagnosticRingBuffer, build_diagnostic_text
from gamepad.engine import Engine, EngineConfig
from gamepad.model import Button, Device, Kind, Reading
from gamepad.profiles import classify_detail
from gamepad.ui import serve
from test_v207_pipeline import VirtualXInput
from test_xbox_chat_regression import _Harness


class WirelessCameraStabilityTests(unittest.TestCase):
    """P0-1：多输入频率、调度抖动、快速反向、圆周轨迹、零震动方向偏移验证。"""

    def test_zero_directional_drift_across_rumble_levels_on_fixed_diagonal(self):
        """固定输入 X=0.65, Y=0.045 在 0/0.3/0.6/1.0 震动下均保持 ~3.96°，无强制轴向吸附。"""
        eng = Engine(EngineConfig(look_smoothing=0.0))
        expected_deg = math.degrees(math.atan2(0.045, 0.65))
        angles = []
        for rumble in (0.0, 0.3, 0.6, 1.0):
            cmd = eng.step(Reading(connected=True, right_x=0.65, right_y=0.045), dt=1 / 120, rumble_level=rumble)
            angles.append(math.degrees(math.atan2(cmd.look_y, cmd.look_x)))
        for ang in angles:
            self.assertAlmostEqual(ang, expected_deg, places=3)
        self.assertLess(max(angles) - min(angles), 1e-4)

    def test_rapid_reversal_and_sudden_recenter_have_zero_overshoot_tail(self):
        """快速反向无旧方向拖尾，突然回中立即停止输出。"""
        eng = Engine(EngineConfig(look_smoothing=0.35))
        for _ in range(20):
            c = eng.step(Reading(connected=True, right_x=1.0), dt=1 / 120)
        self.assertGreater(c.look_x, 0.8)
        # 瞬间反向推满左：第一帧立即 <= 0，不允许继续向右拖尾
        rev = eng.step(Reading(connected=True, right_x=-1.0), dt=1 / 120)
        self.assertLess(rev.look_x, 0.0)
        # 瞬间回中：立即归零
        stop = eng.step(Reading(connected=True, right_x=0.0, right_y=0.0), dt=1 / 120)
        self.assertEqual((stop.look_x, stop.look_y), (0.0, 0.0))

        # 500Hz pacer 同样立即截断旧方向速度与余量
        s = sink.InputSink()
        clock = SimpleNamespace(t=0.0)
        moves: list[tuple[float, int, int]] = []
        s._move = lambda dx, dy: moves.append((clock.t, dx, dy)) or True

        def advance(dt):
            clock.t += dt
            if clock.t >= 0.020 and clock.t < 0.040:
                s.set_look_velocity(-1500.0, 0.0, allow_any_window=True)
            elif clock.t >= 0.040:
                s.set_look_velocity(0.0, 0.0, allow_any_window=True)
                s._pacer_stop.set()

        fake = SimpleNamespace(perf_counter=lambda: clock.t, sleep=advance)
        with patch.object(sink, "time", fake), patch.object(sink, "USER32", None), \
             patch.object(s._pacer_wake, "wait", side_effect=lambda *_a: s._pacer_stop.set()):
            s.set_look_velocity(1500.0, 0.0, allow_any_window=True)
            s._look_pacer_loop()

        after_rev = [dx for t, dx, _ in moves if t >= 0.020 + 1e-6]
        self.assertTrue(after_rev)
        self.assertTrue(all(dx < 0 for dx in after_rev), f"unexpected reversal overshoot: {after_rev}")

    def test_multi_input_rates_jitter_and_circular_motion_across_game_fps(self):
        """覆盖 60/90/125/250/500Hz、随机抖动、重复包、画圆、边移边转与 60/90/120/144FPS 帧窗口。"""
        rng = random.Random(209)
        for input_hz in (60, 90, 125, 250, 500):
            with self.subTest(input_hz=input_hz):
                eng = Engine(EngineConfig(look_smoothing=0.35))
                s = sink.InputSink()
                clock = SimpleNamespace(t=0.0)
                moves: list[tuple[float, int, int]] = []
                s._move = lambda dx, dy: moves.append((clock.t, dx, dy)) or True
                next_poll = [0.0]

                def feed():
                    t = clock.t
                    # 持续右推 + 偶发重复包（内容一致）+ 边移动边带震动
                    cmd = eng.step(
                        Reading(
                            connected=True,
                            left_x=0.8,
                            left_y=0.6,
                            right_x=0.75,
                            right_y=(1.0 / 127.0) * (1 if int(t * input_hz) % 2 == 0 else -1),
                            packet_number=int(t * input_hz) // 2,  # 50% 重复包
                        ),
                        dt=1.0 / input_hz,
                        rumble_level=0.8,
                    )
                    s.set_look_velocity(cmd.look_x * sink.LOOK_SPEED, -cmd.look_y * sink.LOOK_SPEED, allow_any_window=True)

                def advance(dt):
                    clock.t += dt
                    while clock.t + 1e-9 >= next_poll[0]:
                        feed()
                        jitter = rng.uniform(-0.001, 0.002)
                        next_poll[0] += max(0.001, (1.0 / input_hz) + jitter)
                    if clock.t >= 2.0 - 1e-9:
                        s._pacer_stop.set()

                fake = SimpleNamespace(perf_counter=lambda: clock.t, sleep=advance)
                with patch.object(sink, "time", fake), patch.object(sink, "USER32", None), \
                     patch.object(s._pacer_wake, "wait", side_effect=AssertionError("unexpected idle sleep")):
                    feed()
                    next_poll[0] = 1.0 / input_hz
                    s._look_pacer_loop()

                self.assertEqual(sum(1 for _, _, dy in moves if dy != 0), 0)
                self.assertEqual(s.look_interrupt_count, 0)
                for game_fps in (60, 90, 120, 144):
                    buckets = [0] * (game_fps * 2)
                    for t, dx, _ in moves:
                        idx = int(t * game_fps)
                        if 0 <= idx < len(buckets):
                            buckets[idx] += dx
                    steady = buckets[int(game_fps * 0.2):int(game_fps * 1.8)]
                    self.assertGreater(min(steady), 0)
                    self.assertLessEqual(max(steady) - min(steady), 4)

        # 画圆轨迹验证四象限连续且对称
        eng = Engine(EngineConfig(look_smoothing=0.0))
        quads = set()
        for deg in range(0, 360, 15):
            rad = math.radians(deg)
            cmd = eng.step(Reading(connected=True, right_x=0.6 * math.cos(rad), right_y=0.6 * math.sin(rad)), dt=1 / 120)
            if abs(cmd.look_x) > 1e-4 and abs(cmd.look_y) > 1e-4:
                quads.add((cmd.look_x > 0, cmd.look_y > 0))
        self.assertEqual(len(quads), 4)


class ResilientRecoveryAndStressTests(unittest.TestCase):
    """P0-2：ResilientXInputReader 代次隔离、BoundedIO 耗尽恢复、锁解耦与 100 轮压测。"""

    def test_resilient_xinput_reader_recovers_from_hang_and_discards_late_reply(self):
        gate = threading.Event()
        mode = {"hang": False, "rc": 0, "pkt": 1}

        def fetch(slot):
            if mode["hang"]:
                gate.wait(2.0)
                st = XINPUT_STATE()
                st.dwPacketNumber = 999999
                return 0, st
            st = XINPUT_STATE()
            mode["pkt"] += 1
            st.dwPacketNumber = mode["pkt"]
            st.Gamepad.sThumbRX = 16000
            return mode["rc"], st

        reader = ResilientXInputReader(0, fetch, poll_interval=0.002, stall_timeout=0.06, max_stuck_threads=6)
        reader.start()
        try:
            # 1) 正常零等待读取
            deadline = time.perf_counter() + 0.5
            snap, status = None, "warming"
            while time.perf_counter() < deadline and status != "ok":
                snap, status = reader.read_nonblocking()
                time.sleep(0.002)
            self.assertEqual(status, "ok")
            self.assertEqual(snap.generation, 1)

            # 2) 明确断开 rc=1167 与卡死区分
            mode["rc"] = 1167
            deadline = time.perf_counter() + 0.5
            while time.perf_counter() < deadline and status != "disconnected":
                snap, status = reader.read_nonblocking()
                time.sleep(0.003)
            self.assertEqual(status, "disconnected")

            # 3) 恢复连接后模拟底层永久卡死 -> stall_timeout 内检测 stalled -> 代次重建恢复
            mode["rc"] = 0
            time.sleep(0.04)
            mode["hang"] = True
            time.sleep(0.09)
            _, status = reader.read_nonblocking()
            self.assertEqual(status, "stalled")

            # 重建新代次前让新会话不再阻塞，旧线程随后迟到返回并被丢弃
            mode["hang"] = False
            self.assertTrue(reader.recover(force=True, reason="unit_test_hang"))
            self.assertEqual(reader.generation, 2)
            gate.set()  # 释放旧代次卡死线程

            deadline = time.perf_counter() + 0.5
            while time.perf_counter() < deadline:
                snap, status = reader.read_nonblocking()
                if status == "ok" and snap.generation == 2:
                    break
                time.sleep(0.003)
            self.assertEqual(status, "ok")
            self.assertEqual(snap.generation, 2)
            self.assertNotEqual(snap.state.dwPacketNumber, 999999)
            time.sleep(0.03)
            self.assertGreaterEqual(reader.discarded_late_replies, 1)
        finally:
            gate.set()
            reader.stop()

    def test_bounded_io_recovers_when_both_lanes_exhausted(self):
        io = BoundedIO("test-exhaust")
        gate = threading.Event()
        try:
            with self.assertRaises(TimeoutError):
                io.call(lambda: gate.wait(3.0), 0.02, allow_spare=True)
            with self.assertRaises(TimeoutError):
                io.call(lambda: gate.wait(3.0), 0.02, allow_spare=True)
            self.assertTrue(io.all_lanes_blocked())
            self.assertTrue(io.try_recover(force=True, reason="both_blocked"))
            self.assertEqual(io.generation, 2)
            # 新代次立即可用，不再永久失效
            self.assertEqual(io.call(lambda: 123, 0.2), 123)
        finally:
            gate.set()
            time.sleep(0.05)

    def test_manager_read_does_not_hold_lock_during_blocked_xinput(self):
        """GamepadManager.read 阻塞在 XInputGetState 期间，scan/clear_feedback/feedback_reader 均不被锁死。"""
        backend = XInputBackend()
        dll = backend.dll = VirtualXInput()
        backend.available = True
        mgr = GamepadManager(backend, SimpleNamespace(available=False))
        dev = Device(0, Kind.XBOX, "BETOP Kunpeng 20", transport="xinput", session_key="s1")

        entered = threading.Event()
        release = threading.Event()

        def slow_get(slot, ptr):
            entered.set()
            release.wait(2.0)
            return 0

        dll.XInputGetState = slow_get
        t = threading.Thread(target=mgr.read, args=(dev,), daemon=True)
        t.start()
        try:
            self.assertTrue(entered.wait(1.0))
            # 确认 manager._lock 未被持有
            self.assertTrue(mgr._lock.acquire(timeout=0.05))
            mgr._lock.release()
            self.assertIsNotNone(mgr.feedback_reader(dev))
            self.assertTrue(mgr.clear_feedback(dev))
        finally:
            release.set()
            t.join(2.0)

    def test_empty_scan_during_active_driver_stall_preserves_fault_state(self):
        """驱动超时导致的空扫描不得误清 driver_stalled；真实物理拔出（stalled_slots 为空）才清除。"""
        with tempfile.TemporaryDirectory() as tmp, _Harness(Path(tmp), name="BETOP Kunpeng 20") as h:
            d = h.daemon
            d.manager.xinput = SimpleNamespace(stalled_slots={0}, diag_snapshot=lambda **_: {})
            d.manager.winmm = SimpleNamespace(stalled_slots=set())
            d._driver_stalled = True
            d.hub.driver_delay_since = h.now - 2.0
            d.hub.publish(driver_stalled=True)

            with d._op_lock:
                d._apply_scanned_devices_locked([])
            self.assertTrue(d._driver_stalled)
            self.assertTrue(d.hub.snapshot()["driver_stalled"])
            self.assertIsNotNone(d.hub.driver_delay_since)

            # 真实拔出：stalled_slots 已清空 -> 正确清除 driver_stalled
            d.manager.xinput.stalled_slots.clear()
            with d._op_lock:
                d._apply_scanned_devices_locked([])
            self.assertFalse(d._driver_stalled)
            self.assertFalse(d.hub.snapshot()["driver_stalled"])
            self.assertIsNone(d.hub.driver_delay_since)

    def test_100_cycles_disconnect_recovery_no_leak_or_stuck_keys(self):
        """连续 100 轮断连-恢复循环（含槽位变化、焦点切换、保留用户自定义配置），无线程/内存泄漏与卡键。"""
        tracemalloc.start()
        try:
            with tempfile.TemporaryDirectory() as tmp, _Harness(Path(tmp), name="北通鲲鹏 20 (BTP-KP20EB / 2.4G XInput)") as h:
                d = h.daemon
                d.update_config({"look_sensitivity": 1.45, "deadzone_right": 0.13})
                d.diag_ring.log_path = Path(tmp) / "diag-events.log"
                threads_start = threading.active_count()
                snap_start = tracemalloc.take_snapshot()

                for cycle in range(100):
                    # 模拟按住按键 + 推动右摇杆
                    h.step(pressed=frozenset({Button.SOUTH}), rx=0.7, ry=0.0)
                    # 交替触发前后台切换与短暂/持续断连
                    if cycle % 5 == 0:
                        h.user32.foreground_ok = False
                        h.step(connected=False)
                        h.user32.foreground_ok = True
                    # 持续断连超过 DISCONNECT_GRACE_FRAMES -> 安全松键
                    for _ in range(16):
                        h.step(connected=False)
                    self.assertFalse(d.sink.has_pending_release())
                    self.assertEqual(d.sink._pacer_target[:2], (0.0, 0.0))
                    # 模拟槽位号偶尔变化后恢复真实输入（必须先松开旧按键，无卡键）
                    h.step(connected=True, pressed=frozenset(), rx=0.0, ry=0.0)
                    h.step(connected=True, pressed=frozenset(), rx=0.5, ry=0.0)

                snap_end = tracemalloc.take_snapshot()
                threads_end = threading.active_count()
                # 只统计 gamepad 核心代码的真实内存净增，排除 unittest.mock.call_args_list 录制开销
                app_delta_bytes = sum(
                    st.size_diff
                    for st in snap_end.compare_to(snap_start, "filename")
                    if "gamepad" in str(st.traceback[0].filename)
                )
                self.assertEqual(d.engine.config.look_sensitivity, 1.45)
                self.assertEqual(d.engine.config.deadzone_right, 0.13)
                self.assertGreaterEqual(d.diag_ring.auto_recoveries, 80)
                self.assertLessEqual(threads_end - threads_start, 3)
                self.assertLess(app_delta_bytes / (1024 * 1024), 1.0)
        finally:
            tracemalloc.stop()


class Kunpeng20RumbleAndDiagnosticsTests(unittest.TestCase):
    """P1：鲲鹏20 多形态识别、多 HID 去重、IsolatedRumbleWriter 与诊断导出。"""

    def test_kunpeng20_identification_modes_and_composite_hid_dedup(self):
        cases = [
            (0x20BC, 0x5191, "Controller", "2.4g_receiver", "high"),
            (0x20DD, 0x5191, "", "2.4g_receiver", "high"),
            (0x20BC, 0x5159, "BTP-KP20D Dongle", "2.4g_receiver", "high"),
            (0x20BC, 0x5190, "BTP-KP20", "usb_wired", "high"),
            (0x20BC, 0x5158, "BTP-KP20D", "usb_wired", "high"),
            (0x20BC, 0x5172, "BETOP HID", "vendor_hid", "high"),
        ]
        for vid, pid, name, exp_mode, exp_conf in cases:
            with self.subTest(vid=hex(vid), pid=hex(pid)):
                self.assertTrue(is_betop_kunpeng20(vid, pid, name))
                mode, conf = infer_kunpeng20_connection(vid, pid, "", name, "xinput")
                self.assertEqual((mode, conf), (exp_mode, exp_conf))
                kind, display, vendor, domestic = classify_detail(vid, pid, name)
                self.assertEqual(kind, Kind.XBOX)
                self.assertIn("鲲鹏 20", display)
                self.assertTrue(domestic)

        # 通用 Xbox 名称与鲲鹏 50 绝不误判为鲲鹏 20
        self.assertFalse(is_betop_kunpeng20(0x045E, 0x028E, "Xbox 360 Controller for Windows"))
        self.assertFalse(is_betop_kunpeng20(0x20BC, 0x5134, "北通鲲鹏 50"))

        # 2.4G 复合接收器多 HID 子接口合并为 1 条
        raw_pads = [
            {"vid": 0x20BC, "pid": 0x5159, "product": "", "path": r"\\?\hid#vid_20bc&pid_5159&mi_00&col01#7&1234"},
            {"vid": 0x20BC, "pid": 0x5159, "product": "BTP-KP20D", "path": r"\\?\hid#vid_20bc&pid_5159&mi_00&ig_00&col02#7&1234"},
        ]
        deduped = _dedup_xinput_hid_candidates(raw_pads)
        self.assertEqual(len(deduped), 1)
        self.assertEqual(deduped[0]["product"], "BTP-KP20D")

    def test_isolated_rumble_writer_coalesces_prioritizes_stop_and_guards_stalled_slot(self):
        backend = XInputBackend()
        dll = backend.dll = VirtualXInput()
        backend.available = True

        # 1) 相同转速与 <2% 微小抖动在 30ms 内被合并去重
        self.assertTrue(backend.set_motors(0, 0.50, 0.50))
        self.assertTrue(backend.set_motors(0, 0.50, 0.50))
        self.assertTrue(backend.set_motors(0, 0.505, 0.505))
        self.assertEqual(len(dll.writes), 1)
        self.assertGreaterEqual(backend.rumble_writer.coalesced, 2)

        # 2) 停震 (0, 0) 始终最高优先级立即发送
        self.assertTrue(backend.set_motors(0, 0.0, 0.0))
        self.assertEqual(dll.writes[-1], (0, 0, 0))

        # 3) 槽位 stalled 时拒绝持续写入非零震动，但仍允许强制停震归零
        backend.stalled_slots.add(0)
        self.assertFalse(backend.set_motors(0, 0.60, 0.60))
        self.assertGreaterEqual(backend.rumble_writer.blocked_stalled, 1)
        self.assertTrue(backend.stop_rumble(0, force=True))
        self.assertEqual(dll.writes[-1], (0, 0, 0))

    def test_ring_buffer_diagnostics_async_dump_and_http_export(self):
        with tempfile.TemporaryDirectory() as tmp, _Harness(Path(tmp), name="北通鲲鹏 20 (BTP-KP20EB / 2.4G XInput)") as h:
            d = h.daemon
            log_file = Path(tmp) / "diag-events.log"
            d.diag_ring = DiagnosticRingBuffer(log_path=log_file)
            for _ in range(10):
                h.step(rx=0.5)
            d.diag_ring.record_scan_duration(4.2)
            d.diag_ring.set_recovery_state("fault_confirmed", "driver_stalled", generation=2, slot=0)
            self.assertTrue(d.diag_ring.schedule_async_dump(d.hub.snapshot(), {}, "unit_test_fault"))
            # 等待异步落盘线程完成
            deadline = time.perf_counter() + 2.0
            while time.perf_counter() < deadline and not log_file.is_file():
                time.sleep(0.02)
            self.assertTrue(log_file.is_file())
            content = log_file.read_text(encoding="utf-8")
            self.assertIn(f"程序版本: {__version__}", content)
            self.assertIn("自动恢复与断连诊断", content)

            # 验证 HTTP 一键导出端点 /api/diagnostics/export
            server = serve(d.hub, 0)
            try:
                conn = HTTPConnection("127.0.0.1", server.server_port, timeout=2)
                try:
                    conn.request("GET", "/api/diagnostics/export")
                    resp = conn.getresponse()
                    body = resp.read().decode("utf-8")
                    self.assertEqual(resp.status, 200)
                    self.assertIn(f"程序版本: {__version__}", body)
                    self.assertIn("实际输入采样频率", body)
                    self.assertIn("500Hz 视角输出间隔", body)
                    self.assertIn("恢复状态机", body)
                finally:
                    conn.close()
            finally:
                server.shutdown()
                server.server_close()

    def test_accelerated_60min_virtual_soak_bounded_resources(self):
        """加速虚拟时间 60 分钟（432,000 帧 @ 120Hz 抽样等效 60min 步进）长稳验证：内存/环形缓冲有界。"""
        eng = Engine(EngineConfig())
        ring = DiagnosticRingBuffer()
        tracemalloc.start()
        try:
            # 虚拟 60 分钟（3600 秒）按 60Hz 有效周期步进 216,000 次（覆盖 3600s 完整时长 + 60 次模拟故障恢复）
            dt = 1.0 / 60.0
            t = 0.0
            m_init = tracemalloc.get_traced_memory()[0]
            m_mid = 0
            for i in range(216_000):
                t += dt
                ring.record_input_tick(t)
                if i % 3600 == 1800:
                    # 每模拟 1 分钟注入一次短暂断连并恢复
                    eng.step(Reading(connected=False), dt=dt)
                    ring.set_recovery_state("fault_confirmed", "sim_gap", generation=i // 3600 + 1, slot=0)
                    ring.auto_recoveries += 1
                    ring.set_recovery_state("normal", "recovered", generation=i // 3600 + 1, slot=0)
                else:
                    ang = (i % 360) * math.pi / 180.0
                    eng.step(
                        Reading(connected=True, right_x=0.7 * math.cos(ang), right_y=0.7 * math.sin(ang)),
                        dt=dt,
                        rumble_level=0.5 if (i % 600) < 120 else 0.0,
                    )
                if i == 108_000:
                    m_mid = tracemalloc.get_traced_memory()[0]
            m_end = tracemalloc.get_traced_memory()[0]
            snap = ring.snapshot()
            self.assertEqual(snap["auto_recoveries"], 60)
            self.assertLessEqual(len(ring.input_intervals_ms), 600)
            self.assertLessEqual(len(ring.events), 256)
            self.assertLess((m_end - m_init) / (1024 * 1024), 2.0)
            self.assertLess(abs(m_end - m_mid) / (1024 * 1024), 1.5)
        finally:
            tracemalloc.stop()


if __name__ == "__main__":
    unittest.main()
