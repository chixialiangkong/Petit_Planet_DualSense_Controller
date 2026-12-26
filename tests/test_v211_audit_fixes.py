"""v2.0.11 专项复审 9 项缺陷完整回归测试。

严格覆盖 2.0.10 专项复审报告中复现的全部 9 个问题（5 项 P0 + 4 项 P1），
全部在隔离环境与模拟驱动下运行，绝不向真实桌面或游戏发送输入。
"""
from __future__ import annotations

import ctypes
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from gamepad import bounded_io
from gamepad.bounded_io import ResilientXInputReader, global_stuck_thread_count
from gamepad.daemon import Daemon, Hub
from gamepad.devices import GamepadManager, XInputBackend, XINPUT_GAMEPAD, XINPUT_STATE
from gamepad.model import Button, Device, Kind
from gamepad.sink import InputSink, VK

try:
    from test_xbox_chat_regression import _Harness
except ImportError:
    from tests.test_xbox_chat_regression import _Harness


def _xstate(rx: int = 0, ry: int = 0, pkt: int = 1) -> XINPUT_STATE:
    st = XINPUT_STATE()
    st.dwPacketNumber = pkt
    st.Gamepad = XINPUT_GAMEPAD(0, 0, 0, 0, 0, rx, ry)
    return st


class V211AuditFixesTests(unittest.TestCase):
    # ---- 1. P0: 禁止重启后新旧视角线程同时发送鼠标位移 ----
    def test_01_pacer_restart_never_allows_dual_threads_sending(self):
        sink = InputSink()
        old_entered = threading.Event()
        release_old = threading.Event()
        sends_by_thread: dict[int, int] = {}
        total_dx = 0
        lock = threading.Lock()
        first_tid: list[int] = []

        def fake_move(dx: int, dy: int) -> bool:
            nonlocal total_dx
            tid = threading.get_ident()
            with lock:
                if not first_tid:
                    first_tid.append(tid)
                    old_entered.set()
            if tid == first_tid[0] and not release_old.is_set():
                # 阻塞超过 stop_look_pacer 的 0.5s join 超时
                release_old.wait(timeout=2.0)
            with lock:
                sends_by_thread[tid] = sends_by_thread.get(tid, 0) + 1
                total_dx += dx
            return True

        sink._move = fake_move
        try:
            sink.start_look_pacer()
            sink.set_look_velocity(600.0, 0.0, allow_any_window=True)
            self.assertTrue(old_entered.wait(timeout=1.0))

            # 停止旧线程（超时 0.5s 后放弃等待）并启动新一代视角线程
            sink.stop_look_pacer()
            sink.start_look_pacer()
            with lock:
                sends_by_thread.clear()
                total_dx = 0
            # 启动新速度并释放旧线程阻塞
            sink.set_look_velocity(600.0, 0.0, allow_any_window=True)
            release_old.set()
            time.sleep(0.11)
            sink.set_look_velocity(0.0, 0.0)
            time.sleep(0.02)

            old_tid = first_tid[0]
            # 旧线程解除阻塞后绝不得再发出新事件（最多只记它自己被阻塞的那 1 次返回）
            old_count = sends_by_thread.get(old_tid, 0)
            new_counts = [cnt for tid, cnt in sends_by_thread.items() if tid != old_tid]
            self.assertLessEqual(old_count, 1, f"旧视角线程复活并继续发包：{old_count} 次")
            self.assertEqual(len(new_counts), 1)
            self.assertGreater(new_counts[0], 5)
            # 110ms @ 600px/s 理论位移约 66px，绝不能翻倍到 ~132px
            self.assertLess(total_dx, 100, f"累计位移翻倍，疑似双线程同时发送：total_dx={total_dx}")
        finally:
            release_old.set()
            sink.stop_look_pacer()

    # ---- 2. P0: 一次无线读取失败不得被主循环重复计数导致镜头骤停 ----
    def test_02_single_wireless_read_failure_does_not_stop_camera(self):
        class _OneDropDLL:
            def __init__(self):
                self.mode = "ok"
                self.drop_left = 0
                self.pkt = 1

            def XInputGetState(self, index: int, ptr) -> int:
                if index != 0:
                    return 1167
                if self.drop_left > 0:
                    self.drop_left -= 1
                    return 1167
                out = ctypes.cast(ptr, ctypes.POINTER(XINPUT_STATE)).contents
                self.pkt += 1
                out.dwPacketNumber = self.pkt
                out.Gamepad = XINPUT_GAMEPAD(0, 0, 0, 0, 0, 24000, 0)
                return 0

        dll = _OneDropDLL()
        with tempfile.TemporaryDirectory() as root, _Harness(Path(root), name="北通 鲲鹏 20") as h:
            d = h.daemon
            xi = XInputBackend()
            xi.dll = dll
            xi.available = True
            xi.start_streaming(slots=(0,))
            mgr = GamepadManager(xinput=xi)
            d.manager = mgr
            d.devices = [Device(index=0, kind=Kind.XBOX, name="北通 鲲鹏 20", transport="xinput")]
            d._selected_device_id = d.devices[0].device_id
            d.sink.start_look_pacer()
            try:
                # 预热至正常流式状态
                for _ in range(30):
                    time.sleep(0.004)
                    if xi.state(0) is not None:
                        break
                # 稳定推杆几帧，建立 _was_game_sent 与视角速度
                for _ in range(5):
                    d.step(1 / 120)
                    time.sleep(0.008)
                vx_before = d.sink._pacer_target[0]
                self.assertGreater(vx_before, 100.0)

                # 仅注入 1 次底层失败：即使 120Hz 主循环连续读取同一失败快照，也不得把速度骤降为 0
                dll.drop_left = 1
                min_vx = vx_before
                max_disc_frames = 0
                for _ in range(6):
                    d.step(1 / 120)
                    max_disc_frames = max(max_disc_frames, d._disconnect_frames)
                    if d._disconnect_frames > 0:
                        min_vx = min(min_vx, d.sink._pacer_target[0])
                    time.sleep(0.004)
                self.assertLessEqual(max_disc_frames, 1, f"单次底层失败被重复计为 {max_disc_frames} 帧漏读")
                self.assertGreater(min_vx, 100.0, "单次无线读取失败不应导致视角目标速度归零")

                # 对比：持续失败（>= 2 次独立底层失败）仍必须立即停止视角速度
                dll.drop_left = 20
                stopped = False
                for _ in range(15):
                    d.step(1 / 120)
                    if d.sink._pacer_target[0] == 0.0:
                        stopped = True
                        break
                    time.sleep(0.006)
                self.assertTrue(stopped, "连续多次独立失败时视角必须停止")
            finally:
                d.sink.stop_look_pacer()
                mgr.close()

    # ---- 3. P0: 重启映射服务不得假成功，必须恢复已退出的视角线程并校验存活 ----
    def test_03_restart_mapping_service_revives_dead_pacer_and_verifies(self):
        with tempfile.TemporaryDirectory() as root, _Harness(Path(root), name="北通 鲲鹏 20") as h:
            d = h.daemon
            # 用已退出的线程对象模拟视角线程异常死亡
            dead_thread = threading.Thread(target=lambda: None)
            dead_thread.start()
            dead_thread.join()
            self.assertFalse(dead_thread.is_alive())
            d.sink._pacer_thread = dead_thread

            with patch("gamepad.devices.list_hid_pads", return_value=[]):
                res = d.restart_mapping_service()
            try:
                self.assertTrue(res["ok"])
                self.assertTrue(res["pacer_active"])
                self.assertTrue(d.sink.pacer_active)
            finally:
                d.sink.stop_look_pacer()
                d.manager.close()

            # 若视角线程未能启动，绝不能返回 ok=True 假成功
            d.sink._pacer_thread = dead_thread
            with (patch("gamepad.devices.list_hid_pads", return_value=[]),
                  patch.object(d.sink, "start_look_pacer", return_value=None)):
                res_fail = d.restart_mapping_service()
            d.manager.close()
            self.assertFalse(res_fail["ok"])
            self.assertFalse(res_fail["pacer_active"])

    # ---- 4. P0: 进程级阻塞线程上限约束跨管理器重建 ----
    def test_04_process_wide_stuck_thread_ceiling_across_rebuilds(self):
        blocker = threading.Event()

        class _BlockedDLL:
            def XInputGetState(self, index: int, ptr) -> int:
                blocker.wait(timeout=3.0)
                return 1167

        orig_limit = bounded_io.GLOBAL_MAX_STUCK_THREADS
        backends: list[XInputBackend] = []
        try:
            bounded_io.GLOBAL_MAX_STUCK_THREADS = 3
            for _ in range(4):
                xi = XInputBackend()
                xi.dll = _BlockedDLL()
                xi.available = True
                xi.start_streaming(slots=(0,))
                backends.append(xi)
                time.sleep(0.015)
                xi.close()

            # 跨多次创建/关闭，进程级阻塞线程数被上限约束在 <= 3，且标记 recovery_exhausted
            self.assertEqual(global_stuck_thread_count(), 3)
            xi_extra = XInputBackend()
            xi_extra.dll = _BlockedDLL()
            xi_extra.available = True
            self.assertTrue(xi_extra.recovery_exhausted())
            xi_extra.start_streaming(slots=(0,))
            self.assertEqual(global_stuck_thread_count(), 3)
            xi_extra.close()

            # 此时调用 restart_mapping_service 也必须拒绝继续重建并提示完全重启
            with tempfile.TemporaryDirectory() as root, _Harness(Path(root)) as h:
                res = h.daemon.restart_mapping_service()
                self.assertFalse(res["ok"])
                self.assertTrue(res.get("recovery_exhausted"))
                self.assertTrue(res.get("requires_full_restart"))
        finally:
            blocker.set()
            time.sleep(0.05)
            bounded_io.GLOBAL_MAX_STUCK_THREADS = orig_limit
        # 解除阻塞后旧线程全部退出并被自动回收
        self.assertEqual(global_stuck_thread_count(), 0)

    # ---- 5. P1: 重连槽位互换时优先跟随唯一物理设备身份 ----
    def test_05_reconnect_follows_unique_physical_id_across_slot_swap(self):
        pad_a_slot0 = Device(
            index=0, kind=Kind.XBOX, name="北通 鲲鹏 20", vid=0x20BC, pid=0x5190,
            transport="xinput", serial="SN-AAA", physical_device_id="phys:ser:aaa",
            connection_mode="usb_wired", connection_confidence="high",
        )
        pad_b_slot1 = Device(
            index=1, kind=Kind.XBOX, name="Xbox Controller", vid=0x045E, pid=0x0B12,
            transport="xinput", serial="SN-BBB", physical_device_id="phys:ser:bbb",
            connection_mode="usb_wired", connection_confidence="high",
        )
        # 重连后槽位互换：B 占槽 0，A 移至槽 1
        pad_b_slot0 = Device(
            index=0, kind=Kind.XBOX, name="Xbox Controller", vid=0x045E, pid=0x0B12,
            transport="xinput", serial="SN-BBB", physical_device_id="phys:ser:bbb",
            connection_mode="usb_wired", connection_confidence="high",
        )
        pad_a_slot1 = Device(
            index=1, kind=Kind.XBOX, name="北通 鲲鹏 20", vid=0x20BC, pid=0x5190,
            transport="xinput", serial="SN-AAA", physical_device_id="phys:ser:aaa",
            connection_mode="usb_wired", connection_confidence="high",
        )

        with tempfile.TemporaryDirectory() as root, _Harness(Path(root)) as h:
            d = h.daemon
            with d._op_lock:
                d._apply_scanned_devices_locked([pad_a_slot0, pad_b_slot1])
            self.assertTrue(d.select_device(pad_a_slot0.device_id, manual=True))
            self.assertTrue(d._device_manually_selected)
            self.assertEqual(d._device().serial, "SN-AAA")

            # 槽位互换重扫：必须继续选中 A（槽 1），并保留手动选择标记！
            with d._op_lock:
                d._apply_scanned_devices_locked([pad_b_slot0, pad_a_slot1])
            self.assertEqual(d._device().serial, "SN-AAA")
            self.assertEqual(d._device().index, 1)
            self.assertTrue(d._device_manually_selected)

            # 同名无序列号双设备（物理身份不唯一）时不强行错跟，按槽位安全回退
            dup0 = Device(index=0, kind=Kind.XBOX, name="Generic", transport="xinput", physical_device_id="phys:model:same")
            dup1 = Device(index=1, kind=Kind.XBOX, name="Generic", transport="xinput", physical_device_id="phys:model:same")
            with d._op_lock:
                d._apply_scanned_devices_locked([dup0, dup1])
            d.select_device(dup0.device_id, manual=True)
            with d._op_lock:
                d._apply_scanned_devices_locked([dup0, dup1])
            self.assertEqual(d._device().index, 0)

    # ---- 6. P0: 场景点击发送失败后重试必须重新校验窗口与坐标，绝不盲点 ----
    def test_06_context_click_retry_rechecks_coordinates_never_blind_clicks(self):
        sink = InputSink()
        bounds = (0, 0, 1280, 720)
        cursor_xy = [30, 40]
        check_calls = 0
        send_calls: list[tuple[int, int]] = []
        fail_first = [True]

        def fake_cursor():
            nonlocal check_calls
            check_calls += 1
            return (cursor_xy[0], cursor_xy[1])

        def fake_mouse_button(which: str, down: bool) -> bool:
            send_calls.append((cursor_xy[0], cursor_xy[1]))
            if fail_first[0]:
                fail_first[0] = False
                return False
            return True

        sink._mouse_button = fake_mouse_button
        sink._context_click_target = (bounds, 30, 40)
        sink._left_click_released_at = 0.0

        with (patch("gamepad.sink.foreground_game_client", return_value=bounds),
              patch("gamepad.sink.cursor_pos", side_effect=fake_cursor)):
            # 第 1 次尝试在 (30, 40)：校验通过但 SendInput 失败
            sink._sync_mouse_clicks("left", 1.0, held_down=False)
            self.assertEqual(check_calls, 1)
            self.assertEqual(sink._left_clicks_pending, 1)
            self.assertIsNotNone(sink._context_click_target)

            # 光标被移到 (500, 500) 后重试：必须重新校验坐标并取消点击，绝不能在 (500, 500) 盲点！
            cursor_xy[:] = [500, 500]
            sink._sync_mouse_clicks("left", 1.05, held_down=False)
            self.assertEqual(check_calls, 2)
            self.assertEqual(len(send_calls), 1, "光标偏移后不应在错误位置补发点击")
            self.assertEqual(sink._left_clicks_pending, 0)
            self.assertIsNone(sink._context_click_target)

    # ---- 7. P1: 视角鼠标 SendInput 全被拒绝时主状态与 look_stats 必须如实上报 ----
    def test_07_mouse_send_rejection_reported_in_primary_status_and_look_stats(self):
        with tempfile.TemporaryDirectory() as root, _Harness(Path(root), name="北通 鲲鹏 20") as h:
            d = h.daemon
            sink = d.sink
            # 让模拟 SendInput 对所有鼠标移动返回 0 且错误码 5 (UIPI)
            orig_send = h.user32.SendInput

            def reject_mouse(count, ptr, size):
                # 拦截 MOUSEINPUT 移动事件，返回 0 模拟 UIPI 拒绝
                ctypes.set_last_error(5)
                return 0

            h.user32.SendInput = reject_mouse
            try:
                sink.start_look_pacer()
                sink.set_look_velocity(900.0, 0.0, allow_any_window=True)
                time.sleep(0.05)
                sink.set_look_velocity(0.0, 0.0)
                time.sleep(0.01)

                lstats = sink.look_stats()
                sstats = sink.send_stats()
                self.assertEqual(lstats["accepted"], 0)
                self.assertGreater(lstats["rejected"], 0)
                self.assertEqual(lstats["count"], 0, "全被拒绝时不得上报虚假的 2ms 正常投递间隔")
                self.assertGreater(lstats["interrupts"], 0)
                self.assertFalse(lstats["ok"])
                self.assertEqual(lstats["last_error"], 5)
                self.assertFalse(sstats["look_channel"]["ok"])
                self.assertEqual(sstats["look_channel"]["error"], 5)
                self.assertFalse(sink.effective_send_ok)
                self.assertEqual(sink.effective_last_error, 5)

                # 主循环发布状态时，send_ok 必须为 False、last_error 为 5、uipi_blocked 为 True
                h.user32.SendInput = orig_send
                h.step()
                snap = d.hub.snapshot()
                self.assertFalse(snap["send_ok"])
                self.assertEqual(snap["last_error"], 5)
                self.assertTrue(snap["uipi_blocked"])
                self.assertFalse(snap["look_send_ok"])
            finally:
                h.user32.SendInput = orig_send
                sink.stop_look_pacer()

    # ---- 8. P1: 输入快照过期或预热期间，未完成的鼠标/键盘释放每帧持续重试（无 117ms 空窗） ----
    def test_08_stale_and_warming_retry_pending_releases_every_frame(self):
        with tempfile.TemporaryDirectory() as root, _Harness(Path(root), name="北通 鲲鹏 20") as h:
            d = h.daemon
            sink = d.sink
            # 模拟左/右/中键和修饰键处于按下态
            sink._left = True
            sink._right = True
            sink._middle = True
            sink._keys.add(VK["LALT"])
            sink._keys.add(VK["W"])
            sink.active = True

            # 第 1 帧让所有 release SendInput 失败，从第 2 帧起允许成功
            allow_release = [False]
            orig_send = sink._send

            def gated_send(item, *, update_status: bool = True) -> bool:
                if not allow_release[0]:
                    return False
                return orig_send(item, update_status=update_status)

            sink._send = gated_send
            d.manager.xinput = type("_StubXI", (), {"stale_slots": {0}, "warming_slots": set(), "stalled_slots": set()})()
            d.devices[0].transport = "xinput"

            # 第 1 帧：stale 触发释放但全部失败
            h.step(connected=False)
            self.assertTrue(sink.has_pending_release())

            # 第 2 帧：允许释放，必须当帧立即重试并全部释放（不得等到第 15 帧！）
            allow_release[0] = True
            h.step(connected=False)
            self.assertFalse(sink.has_pending_release(), "第 2 帧未能立即重试释放所有鼠标键与修饰键")
            self.assertFalse(sink._left or sink._right or sink._middle or sink._keys)

            # 同理验证 warming 期间每帧也会重试挂起释放
            sink._left = True
            sink._keys.add(VK["LCTRL"])
            d.manager.xinput.stale_slots.clear()
            d.manager.xinput.warming_slots.add(0)
            h.step(connected=False)
            self.assertFalse(sink.has_pending_release(), "warming 期间未重试挂起释放")

    # ---- 9. P1: 首次非零震动尚未返回期间调用普通 stop_rumble(0) 必须实际归零 ----
    def test_09_default_stop_rumble_silences_inflight_first_nonzero_write(self):
        entered = threading.Event()
        release = threading.Event()
        writes: list[tuple[int, int]] = []
        wlock = threading.Lock()

        class _RumbleDLL:
            def XInputSetState(self, index: int, vib_ptr) -> int:
                vib = ctypes.cast(vib_ptr, ctypes.POINTER(ctypes.c_uint16 * 2)).contents
                pair = (int(vib[0]), int(vib[1]))
                if pair != (0, 0):
                    entered.set()
                    release.wait(timeout=2.0)
                with wlock:
                    writes.append(pair)
                return 0

        xi = XInputBackend()
        xi.dll = _RumbleDLL()
        xi.available = True
        try:
            t = threading.Thread(target=xi.set_motors, args=(0, 1.0, 1.0), daemon=True)
            t.start()
            self.assertTrue(entered.wait(timeout=1.0))

            # 此时首次非零写入仍在驱动中未返回（0 尚未加入 _rumbling），调用默认 force=False 的 stop_rumble(0)
            ok = xi.stop_rumble(0)
            self.assertTrue(ok)
            with wlock:
                self.assertIn((0, 0), writes, "默认 stop_rumble 未针对在途首次震动下发归零指令")

            # 解除首次非零写入阻塞，迟到返回后还应触发补发归零兜底，最终停在 (0, 0)
            release.set()
            t.join(timeout=1.0)
            with wlock:
                self.assertEqual(writes[-1], (0, 0), f"最终马达写入非零，存在残留震动：{writes}")
            self.assertNotIn(0, xi._rumbling)
        finally:
            release.set()
            xi.close()

    # ---- 10. 复审探针 A: 全局阻塞线程达上限后，state() 绝不绕过上限回退同步阻塞 ----
    def test_10_exhausted_global_cap_blocks_sync_fallback(self):
        blocker = threading.Event()

        class _HungDLL:
            def __init__(self):
                self.calls = 0

            def XInputGetState(self, index: int, ptr) -> int:
                self.calls += 1
                blocker.wait(timeout=3.0)
                return 1167

        orig_cap = bounded_io.GLOBAL_MAX_STUCK_THREADS
        try:
            bounded_io.GLOBAL_MAX_STUCK_THREADS = 2
            for _ in range(2):
                xi = XInputBackend()
                xi.dll = _HungDLL()
                xi.available = True
                xi.start_streaming(slots=(0,))
                time.sleep(0.015)
                xi.close()
            self.assertEqual(global_stuck_thread_count(), 2)
            dll3 = _HungDLL()
            xi3 = XInputBackend()
            xi3.dll = dll3
            xi3.available = True
            xi3.start_streaming(slots=(0,))
            t0 = time.perf_counter()
            self.assertIsNone(xi3.state(0))
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            xi3.close()
            self.assertLess(elapsed_ms, 50.0, f"达上限后不应回退同步阻塞：{elapsed_ms:.1f}ms")
            self.assertEqual(dll3.calls, 0, "达上限后不应继续发起底层阻塞调用")
            self.assertEqual(global_stuck_thread_count(), 2)
        finally:
            blocker.set()
            time.sleep(0.05)
            bounded_io.GLOBAL_MAX_STUCK_THREADS = orig_cap

    # ---- 11. 复审探针 B: 按住右键绝不得误清左键的场景按钮坐标校验目标 ----
    def test_11_right_hold_never_clears_left_context_click_target(self):
        sink = InputSink()
        target = ((0, 0, 1280, 720), 30, 40)
        sink._context_click_target = target
        sink._mouse_button = lambda w, d: True
        sink._sync_mouse_clicks("right", 1.0, held_down=True)
        self.assertEqual(sink._context_click_target, target)
        # 按住左键时才清理左键场景目标
        sink._sync_mouse_clicks("left", 1.02, held_down=True)
        self.assertIsNone(sink._context_click_target)

    # ---- 12. 复审探针 C: 恢复预热 warming 遇空扫描不得误清 driver_stalled 与计时 ----
    def test_12_warming_empty_scan_preserves_driver_stall_and_timer(self):
        with tempfile.TemporaryDirectory() as root, _Harness(Path(root)) as h:
            d = h.daemon
            xi_stub = type("_XI", (), {"stalled_slots": set(), "warming_slots": {0}})()
            wm_stub = type("_WM", (), {"stalled_slots": set()})()
            d.manager = type("_M", (), {"xinput": xi_stub, "winmm": wm_stub, "clear_feedback": lambda self, *a: False})()
            d._driver_stalled = True
            t_stall = time.monotonic() - 10.0
            d.hub.driver_delay_since = t_stall
            d._recovery_state = "rediscovering"
            with d._op_lock:
                d._apply_scanned_devices_locked([])
            self.assertTrue(d._driver_stalled)
            self.assertEqual(d.hub.driver_delay_since, t_stall)
            self.assertEqual(d._recovery_state, "rediscovering")

    # ---- 13. 复审探针 D: 震动驱动阻塞时 GamepadManager.close() 必须在时间边界内返回 ----
    def test_13_hung_rumble_close_is_time_bounded(self):
        blocker = threading.Event()

        class _HungSetDLL:
            def XInputGetState(self, index: int, ptr) -> int:
                return 1167

            def XInputSetState(self, index: int, ptr) -> int:
                blocker.wait(timeout=2.0)
                return 0

        from gamepad.devices import XInputFeedbackAdapter
        xi = XInputBackend()
        xi.dll = _HungSetDLL()
        xi.available = True
        xi._rumbling.add(0)
        mgr = GamepadManager(xinput=xi)
        mgr._xinput_adapters[0] = XInputFeedbackAdapter(xi, 0, "Pad")
        try:
            t0 = time.perf_counter()
            mgr.close()
            close_ms = (time.perf_counter() - t0) * 1000.0
            self.assertLess(close_ms, 600.0, f"close() 被阻塞的停震拖住：{close_ms:.1f}ms")
        finally:
            blocker.set()
            time.sleep(0.05)

    def test_14_look_failure_requires_successful_move_to_recover(self):
        with tempfile.TemporaryDirectory() as root, _Harness(Path(root), name="北通 鲲鹏 20") as h:
            d = h.daemon
            sink = d.sink
            sink._move_last_ok = False
            sink._move_rejection_error = 5
            sink._move_last_rejected_at = time.monotonic() - 2.0
            sink._move_fail_since = time.monotonic() - 2.0
            # 正常按 A 键通过 SendInput 成功送达
            h.step(pressed=frozenset({Button.SOUTH}))
            snap = d.hub.snapshot()
            self.assertFalse(snap["send_ok"])
            self.assertFalse(snap["look_send_ok"])
            self.assertTrue(snap["uipi_blocked"])
            self.assertTrue(sink._move(2, 0))
            snap = d.hub.snapshot()
            self.assertTrue(snap["look_send_ok"])
            self.assertTrue(snap["send_ok"])
            self.assertFalse(snap["uipi_blocked"])
            self.assertGreater(sink.send_stats()["key_channel"]["accepted"], 0)
            # 历史 look_channel 拒绝统计仍保留
            self.assertEqual(sink.send_stats()["look_channel"]["error"], 5)

    # ---- 15. 复审探针 F: Daemon 运行中但视角线程为 None 时 /api/health 必须返回 pacer_alive=False ----
    def test_15_health_reports_pacer_alive_false_when_running_daemon_missing_pacer(self):
        from http.client import HTTPConnection
        import json as _json
        from gamepad.ui import serve
        with tempfile.TemporaryDirectory() as root, _Harness(Path(root)) as h:
            d = h.daemon
            d._daemon_running = True
            d.sink._pacer_thread = None
            srv = serve(d.hub, 0)
            self.addCleanup(srv.server_close)
            self.addCleanup(srv.shutdown)
            conn = HTTPConnection("127.0.0.1", srv.server_port, timeout=2.0)
            self.addCleanup(conn.close)
            conn.request("GET", "/api/health")
            data = _json.loads(conn.getresponse().read().decode("utf-8"))
            self.assertIs(data["pacer_alive"], False)

    # ---- 16. 复审 P1: 普通鼠标点击不得无限重试 5 秒后补发，松开事件仍持续重试 ----
    def test_16_normal_mouse_click_expires_without_late_phantom_click_while_release_retries(self):
        sink = InputSink()
        allow_send = [False]
        downs = []
        ups = []

        def fake_mouse_btn(which: str, down: bool) -> bool:
            if not allow_send[0]:
                return False
            (downs if down else ups).append(which)
            return True

        sink._mouse_button = fake_mouse_btn
        sink._queue_mouse_click("left", 10.0)
        # 120Hz 连续拒绝 600 帧（5 秒）
        t = 10.0
        for _ in range(600):
            sink._sync_mouse_clicks("left", t, held_down=False)
            t += 1.0 / 120.0
        # 5 秒后恢复发送：过期点击已被丢弃，绝不得突然补发
        allow_send[0] = True
        sink._sync_mouse_clicks("left", t, held_down=False)
        self.assertEqual(downs, [], "5 秒前的普通点击不应在恢复后补发")
        self.assertEqual(sink._left_clicks_pending, 0)

        # 对比：已按下的鼠标松开事件即使连续失败 20 帧，恢复后仍必须成功松开（防卡键）
        sink._left = True
        sink._left_pulse_until = t
        allow_send[0] = False
        for _ in range(20):
            sink._sync_mouse_clicks("left", t + 0.1, held_down=False)
            t += 1.0 / 120.0
        self.assertTrue(sink._left)
        allow_send[0] = True
        sink._sync_mouse_clicks("left", t + 0.1, held_down=False)
        self.assertFalse(sink._left)
        self.assertEqual(ups, ["left"])

    # ---- 17. 复审 P1: Alt 解锁连续失败时严禁执行场景点击，并在总超时后取消 ----
    def test_17_context_alt_unlock_failure_never_clicks_and_cancels_on_timeout(self):
        sink = InputSink()
        bounds = (0, 0, 1920, 1080)
        ex, ey = 1267, 38
        alt_fails = 0
        moves = []
        clicks = []

        def fail_key(vk: int, down: bool) -> bool:
            nonlocal alt_fails
            if vk == VK["LALT"] and down:
                alt_fails += 1
            return False

        sink._key = fail_key
        sink._move_absolute = lambda x, y: (moves.append((x, y)), True)[1]
        sink._mouse_button = lambda which, down: (clicks.append((which, down)), True)[1]

        with (patch("gamepad.sink.USER32", object()),
              patch("gamepad.sink.foreground_game_client", return_value=bounds),
              patch.object(sink, "cursor_visible", return_value=False),
              patch("gamepad.sink.cursor_pos", return_value=(ex, ey))):
            t = 10.0
            sink.apply_actions(
                move_x=0, move_y=0, look_x=0, look_y=0,
                held_actions=frozenset(), tapped_actions=frozenset({"context_exit"}),
                allow_any_window=True, now=t,
            )
            # 连续 50 帧（~417ms > 350ms 总超时）Alt 全部失败：全程不得移动或点击，且最终取消任务
            for _ in range(50):
                t += 1.0 / 120.0
                sink.apply_actions(
                    move_x=0, move_y=0, look_x=0, look_y=0,
                    held_actions=frozenset(), tapped_actions=frozenset(),
                    allow_any_window=True, now=t,
                )
        self.assertGreaterEqual(alt_fails, 17)
        self.assertEqual(moves, [], "Alt 解锁失败时绝不能移动光标")
        self.assertEqual(clicks, [], "Alt 解锁失败时绝不能执行鼠标左键点击")
        self.assertIsNone(sink._context_alt_job)
        self.assertEqual(sink._left_clicks_pending, 0)

    # ---- 18. 复审 P1: 旧视角线程阻塞在 SendInput 内部后迟到返回，绝不污染新线程失败统计 ----
    def test_18_old_pacer_late_sendinput_return_never_pollutes_new_gen_stats(self):
        sink = InputSink()
        old_entered = threading.Event()
        release_old = threading.Event()
        old_tid_box: list[int] = []

        class _StubUser32:
            def SendInput(self, count, ptr, size):
                tid = threading.get_ident()
                if not old_tid_box:
                    old_tid_box.append(tid)
                    old_entered.set()
                    release_old.wait(timeout=3.0)
                    return 1  # 旧线程迟到返回成功！
                ctypes.set_last_error(5)
                return 0  # 新线程全部失败（错误码 5）

        with patch("gamepad.sink.USER32", _StubUser32()):
            try:
                sink.start_look_pacer()
                sink.set_look_velocity(900.0, 0.0, allow_any_window=True)
                self.assertTrue(old_entered.wait(timeout=1.0))

                # 停止旧代次（0.5s 超时放弃等待），启动新代次并制造连续失败
                sink.stop_look_pacer()
                sink.start_look_pacer()
                sink.set_look_velocity(900.0, 0.0, allow_any_window=True)
                time.sleep(0.06)

                before = sink.look_stats()
                self.assertFalse(before["ok"])
                self.assertGreater(before["consecutive_failures"], 0)
                self.assertEqual(before["last_error"], 5)

                # 释放旧线程，让旧 SendInput 返回成功 (1)
                release_old.set()
                time.sleep(0.03)
                sink.set_look_velocity(0.0, 0.0)

                after = sink.look_stats()
                self.assertFalse(after["ok"], "旧视角线程迟到返回污染了新代次的 ok 状态")
                self.assertGreaterEqual(after["consecutive_failures"], before["consecutive_failures"],
                                        "旧视角线程迟到返回清零了新代次的连续失败计数")
                self.assertEqual(after["accepted"], 0, "旧视角线程迟到返回污染了新代次 accepted 计数")
                self.assertEqual(after["last_error"], 5)
            finally:
                release_old.set()
                sink.stop_look_pacer()

    # ---- 19. 复审 P2: 同帧左键失败 + 相对鼠标移动成功时，震动/日志/菜单确认均感知失败 ----
    def test_19_same_frame_left_fail_plus_move_ok_does_not_trigger_feedback_or_false_trace_ok(self):
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as root, _Harness(Path(root), name="北通 鲲鹏 20") as h:
            d = h.daemon
            d.set_input_trace(enabled=True)
            fb_mock = Mock()
            fb_mock.active_rumble_level = 0.0
            d.feedback = fb_mock
            d.manager.feedback_reader = lambda _dev: object()

            orig_send = h.user32.SendInput

            def reject_left_only(count, ptr, size):
                from gamepad.sink import INPUT, INPUT_MOUSE, MOUSEEVENTF_LEFTDOWN
                item = ctypes.cast(ptr, ctypes.POINTER(INPUT)).contents
                if item.type == INPUT_MOUSE and (item.mi.dwFlags & MOUSEEVENTF_LEFTDOWN):
                    ctypes.set_last_error(5)
                    return 0
                return orig_send(count, ptr, size)

            h.user32.SendInput = reject_left_only
            try:
                # 同一帧按下 RT（触发鼠标左键，SendInput 拒绝）+ 右摇杆移动（同步 _move 成功）
                h.step(rt=0.95, rx=0.6)
                self.assertTrue(d.sink.last_send_ok)          # 最后一次发送（move）成功
                self.assertTrue(d.sink._frame_send_failed)    # 但本帧左键发送失败！
                self.assertFalse(d.sink.effective_send_ok)
                # 1) 输入追踪日志必须记 sendOk=False、lastError=5
                trace = d.input_trace_snapshot()
                self.assertTrue(trace["entries"])
                self.assertFalse(trace["entries"][-1]["sendOk"])
                self.assertEqual(trace["entries"][-1]["lastError"], 5)
                # 2) 反馈服务发布不得把失败的 use_tool 当作已成功动作触发震动
                fb_mock.publish.assert_called()
                pub_args = fb_mock.publish.call_args.args
                self.assertEqual(pub_args[2], frozenset())
                self.assertFalse(pub_args[3])
            finally:
                h.user32.SendInput = orig_send


if __name__ == "__main__":
    unittest.main()
