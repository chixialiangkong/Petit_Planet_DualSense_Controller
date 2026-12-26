"""V2.0.4 稳定性修复回归测试。

针对代码审查中独立复核确认的缺陷，先写失败测试，再修复：
1. XInput 槽位与 HID/WinMM 设备错误配对（虚拟槽位被误标为真实国产手柄）。
2. 两台同型号手柄因 vidpid 身份去重被误删。
3. XInput activity 在断线后未清零，累计计数导致永久无法自动切换。
4. 自动切换只支持 XInput 槽位，且历史 activity>0 永久阻止切换。
5. 滚轮点按（tapped）与长按共用 90ms 节流，快速点按被吞。
"""
from __future__ import annotations

import unittest
from unittest import mock

from gamepad.daemon import Daemon, Hub
from gamepad.devices import (
    GamepadManager,
    XInputBackend,
    _device_identity,
    discover,
    pair_slots,
)
from gamepad.model import Button, Device, Kind, Reading
from gamepad import sink as sm


class FakeXInput:
    """最小 XInput 桩：可控槽位、activity、battery。"""

    def __init__(self, slots, activity=None):
        self._slots = set(slots)
        self._activity = dict(activity or {})

    def state(self, index):
        return object() if index in self._slots else None

    def activity(self, index):
        return int(self._activity.get(index, 0))

    def battery(self, index):
        return None

    def stop_rumble(self, index, **_kw):
        return True


class FakeWinMM:
    def __init__(self, slots, caps=None):
        self.available = True
        self._slots = set(slots)
        self._caps = caps or {}

    def device_count(self):
        return max(self._slots, default=-1) + 1

    def probe(self, index):
        return object() if index in self._slots else None

    def caps(self, index):
        return self._caps.get(index)


class DevicePairingTests(unittest.TestCase):
    def test_virtual_slot_not_labeled_with_unrelated_hid_pad(self):
        """虚拟槽位 0（无实际输入）+ 真实手柄在别处：不得把 HID 枚举序号设备贴到虚拟槽。

        场景：XInput slot0 是 Steam 虚拟手柄（activity=0），slot2 有真实活动；
        HID 枚举[0] 是 BETOP Kunpeng 20。旧 pair_slots 会把 pads[0] 贴到 slot0，
        使虚拟槽被误标为鲲鹏 20。
        """
        pads = [
            {"vid": 0x20BC, "pid": 0x5191, "product": "BTP-KP20EB XINPUT"},
            {"vid": 0x045E, "pid": 0x0B12, "product": "Xbox Controller"},
        ]
        # 传入 activity：slot0=0（虚拟、无输入），slot2=7（真实活动）
        pairs = pair_slots([0, 2], pads, activity={0: 0, 2: 7})
        # 虚拟槽不得被贴成鲲鹏 20 的 vid/pid
        self.assertNotEqual(int(pairs[0].get("vid", 0)), 0x20BC,
                            "虚拟 XInput 槽位不应按 HID 枚举序号认领国产手柄身份")

    def test_unmatched_slots_stay_unknown_when_no_reliable_signal(self):
        """无法可靠匹配时，富余槽位保持未知，而非按序号认领任意设备。"""
        pads = [{"vid": 0x20BC, "pid": 0x5191, "product": "BTP-KP20EB XINPUT"}]
        pairs = pair_slots([0, 1], pads, activity={0: 0, 1: 0})
        # 两台都是虚拟（无活动）时，不应按序号把唯一 HID 设备贴给槽 0
        self.assertEqual(int(pairs[0].get("vid", 0)), 0)

    def test_two_identical_pads_not_deduplicated_by_vidpid(self):
        """两台同型号手柄（相同 vid/pid，不同路径）不得被 vidpid 身份去重删除。"""
        pads = [
            {"vid": 0x20BC, "pid": 0x5191, "product": "KP20", "path": r"\\?\hid#kp20#one"},
            {"vid": 0x20BC, "pid": 0x5191, "product": "KP20", "path": r"\\?\hid#kp20#two"},
        ]
        mgr = GamepadManager(xinput=FakeXInput(set()), winmm=FakeWinMM({0, 1}))
        devs = mgr.scan(pads=pads)
        winmm_devs = [d for d in devs if d.transport == "winmm"]
        # 两个 WinMM 槽位（不同物理槽）都要保留，不能因相同 vidpid 只剩一个
        self.assertEqual(len(winmm_devs), 2,
                         "两台同型号手柄不得因 vidpid 相同被去重")

    def test_device_identity_prefers_stable_serial_over_vidpid(self):
        """有序列号/实例 ID 时，身份应基于稳定标识而非 vidpid。"""
        dev = {"vid": 0x20BC, "pid": 0x5191, "serial": "SN-123",
               "path": r"\\?\hid#kp20#one"}
        kind, value = _device_identity(dev)
        self.assertEqual(kind, "serial")
        self.assertIn("sn-123", str(value))


class AutoSwitchTests(unittest.TestCase):
    def _daemon(self, devices, backend, selected_id):
        hub = Hub()
        d = Daemon(hub)
        d.devices = devices
        d._selected_device_id = selected_id
        d.manager.xinput = backend
        return d

    def test_activity_cleared_on_disconnect(self):
        """XInput 槽位读取失败（断线）后，activity 计数必须清零。"""
        backend = XInputBackend()
        packets = [1, 2, 3]

        class Dll:
            def XInputGetState(self, index, out):
                if packets:
                    out._obj.dwPacketNumber = packets.pop(0)
                    return 0
                return 1  # 断线

        backend.dll = Dll()
        backend.available = True
        backend.state(0)
        backend.state(0)  # activity=1
        backend.state(0)  # activity=2
        self.assertGreater(backend.activity(0), 0)
        backend.state(0)  # packets 已耗尽 -> 断线
        self.assertEqual(backend.activity(0), 0, "断线后 activity 必须清零")

    def test_switch_allowed_even_if_current_slot_had_prior_activity(self):
        """当前槽位历史 activity>0 但已断线/无输入时，仍应允许切换到活动设备。"""
        dev0 = Device(index=0, kind=Kind.XBOX, name="Stale", transport="xinput")
        dev1 = Device(index=1, kind=Kind.XBOX, name="Live", transport="xinput")
        backend = mock.Mock()
        backend.activity.side_effect = lambda i: 0 if i == 0 else 9
        backend.rumble.return_value = False
        d = self._daemon([dev0, dev1], backend, dev0.device_id)
        backend.read.return_value = Reading(connected=True, left_x=.9)
        # 当前槽位断线（connected=False），即便历史累计 activity>0 也应允许切换
        switched = d._maybe_switch_xinput_slot(
            100.0, dev0, Reading(connected=False, activity=12)
        )
        self.assertTrue(switched, "断线/无输入时不应被历史 activity 永久阻止切换")

    def test_switch_considers_winmm_candidate(self):
        """自动切换候选应包含 WinMM 通道的真实设备，而非仅 XInput 槽位。"""
        dev0 = Device(index=0, kind=Kind.XBOX, name="Stale", transport="xinput")
        win = Device(index=3, kind=Kind.XBOX, name="WinMM Live", transport="winmm")
        backend = mock.Mock()
        backend.activity.return_value = 0
        backend.rumble.return_value = False
        d = self._daemon([dev0, win], backend, dev0.device_id)
        # 给 WinMM 设备标记最近有效输入
        win.activity = 8
        d.manager.winmm.read = mock.Mock(return_value=Reading(connected=True, pressed=frozenset({Button.SOUTH})))
        switched = d._maybe_switch_xinput_slot(
            100.0, dev0, Reading(connected=True, activity=0)
        )
        self.assertTrue(switched, "应能切换到有有效输入的 WinMM 候选设备")

    def test_manual_selection_not_overridden(self):
        """用户手动选择的设备不应被自动切换覆盖。"""
        dev0 = Device(index=0, kind=Kind.XBOX, name="Manual", transport="xinput")
        dev1 = Device(index=1, kind=Kind.XBOX, name="Live", transport="xinput")
        backend = mock.Mock()
        backend.activity.side_effect = lambda i: 0 if i == 0 else 9
        d = self._daemon([dev0, dev1], backend, dev0.device_id)
        d._device_manually_selected = True
        switched = d._maybe_switch_xinput_slot(
            100.0, dev0, Reading(connected=True, activity=0)
        )
        self.assertFalse(switched, "手动选择的设备不应被自动切换覆盖")


class WheelTapTests(unittest.TestCase):
    def test_rapid_wheel_taps_each_emit_one_event(self):
        """快速连续点按滚轮：每次有效点按都应产生滚轮事件，不得因节流吞掉。"""
        caps = []

        def fake(n, p, cb):
            item = sm.INPUT()
            it = __import__("ctypes").cast(p, __import__("ctypes").POINTER(sm.INPUT)).contents
            if it.type == sm.INPUT_MOUSE and it.mi.dwFlags == sm.MOUSEEVENTF_WHEEL:
                caps.append(it.mi.mouseData)
            return 1

        sink = sm.InputSink()
        sink._is_target_foreground = lambda _ts: True
        call = dict(
            move_x=0.0, move_y=0.0, look_x=0.0, look_y=0.0,
            held_actions=frozenset(),
        )
        with mock.patch.object(sm.USER32, "SendInput", fake):
            # 两次独立点按（模拟快速连点，间隔小于 90ms）
            t = 100.0
            sink.apply_actions(tapped_actions={"wheel_down"}, now=t, **call)
            sink.apply_actions(tapped_actions={"wheel_down"}, now=t + 0.02, **call)
        self.assertGreaterEqual(len(caps), 2,
                                "两次快速点按滚轮应产生至少两次滚轮事件")

    def test_wheel_hold_accelerates(self):
        """长按滚轮渐进加速：多帧持续按住应发送多格且间隔逐步缩短。"""
        sink = sm.InputSink()
        sink._is_target_foreground = lambda _ts: True
        sink._wheel = lambda d: setattr(sink, "wheel_down_sent", sink.wheel_down_sent + 1) or True
        call = dict(move_x=0.0, move_y=0.0, look_x=0.0, look_y=0.0,
                    held_actions=frozenset({"wheel_down"}), tapped_actions=frozenset())
        t0 = 100.0
        # 持续按住 600ms（30 帧 × 20ms）：加速后应发出明显多于固定 90ms 节流的格数
        for i in range(30):
            sink.apply_actions(now=t0 + i * 0.02, **call)
        self.assertGreaterEqual(sink.wheel_down_sent, 8,
                                "持续按住滚轮应逐步加速滚动多格")

    def test_wheel_reverse_immediate(self):
        """快速反向：上滚切下滚应立即改变方向，不继承旧节流。"""
        sink = sm.InputSink()
        sink._is_target_foreground = lambda _ts: True
        directions = []
        sink._wheel = lambda d: directions.append(d) or True
        base = dict(move_x=0.0, move_y=0.0, look_x=0.0, look_y=0.0, tapped_actions=frozenset())
        sink.apply_actions(now=100.0, held_actions=frozenset({"wheel_up"}), **base)
        sink.apply_actions(now=100.01, held_actions=frozenset({"wheel_down"}), **base)
        self.assertEqual(directions[-2:], [1, -1],
                         "上/下快速切换应立即改变滚轮方向")


class RumblePauseTests(unittest.TestCase):
    def test_repeated_reset_does_not_rewrite_zero_report(self):
        """暂停期间重复 set(RESET) 不应反复写零报文（相同状态去重）。"""
        import time as _time
        from gamepad.feedback_device import Writer, RESET, Output

        class Recorder:
            connection_generation = 1
            rumble_refresh = 0

            def __init__(self):
                self.writes = []

            def write_output(self, state):
                self.writes.append((state.left, state.right, state.audio))
                return True

        reader = Recorder()
        writer = Writer()
        writer.thread.start()
        try:
            writer.set(reader, Output(0.3, 0.2))
            deadline = _time.monotonic() + 2.0
            while _time.monotonic() < deadline and not any(w[0] > 0 for w in reader.writes):
                _time.sleep(0.01)
            self.assertTrue(any(w[0] > 0 for w in reader.writes))
            zero_before = sum(1 for w in reader.writes if w[0] == 0 and w[1] == 0)
            # 模拟暂停：连续 30 次 set(RESET)（相当于 120Hz 下 0.25s）
            for _ in range(30):
                writer.set()
            _time.sleep(0.15)
            zero_after = sum(1 for w in reader.writes if w[0] == 0 and w[1] == 0)
            # 只应新增极少量零报文（1~2 次），而非 30 次
            self.assertLessEqual(zero_after - zero_before, 2,
                                 "暂停期间不得持续重复写入相同的零强度报文")
        finally:
            writer.close()


class DiagnosticsExportTests(unittest.TestCase):
    def test_export_includes_key_fields_without_privacy(self):
        from gamepad.diagnostics_export import build_diagnostic_text
        snap = {
            "build_id": "src-2.0.4", "device": {
                "name": "北通鲲鹏 20", "usb_id": "20BC:5191", "transport": "xinput",
                "index": 0, "last_report_id": "0x01", "frames": 42, "data_ok": True,
                "id": "xinput:0", "serial": "SECRET-SN", "path": r"C:\Users\secret\hid",
            },
            "build_mode": False, "mouse_mode": True, "send_ok": True,
            "wheel_down_sent": 3,
        }
        text = build_diagnostic_text(snap, {"outputProtocol": "XInput 双马达", "hidErrors": 0})
        self.assertIn("20BC:5191", text)
        self.assertIn("北通鲲鹏 20", text)
        self.assertIn("滚轮上/下格数", text)
        self.assertNotIn("SECRET-SN", text, "诊断报告不得包含设备序列号")
        self.assertNotIn("C:\\Users", text, "诊断报告不得包含完整文件路径")


class MouseModeAltTests(unittest.TestCase):
    def test_esc_not_sent_while_program_holds_alt(self):
        """鼠标模式持有 Alt 时短按 B 发 Esc：不得同帧形成 Alt+Esc（窗口切换）。"""
        sink = sm.InputSink()
        sink._is_target_foreground = lambda _ts: True
        events = []

        def fake(n, p, cb):
            it = __import__("ctypes").cast(p, __import__("ctypes").POINTER(sm.INPUT)).contents
            if it.type == 1:  # KEYBOARD
                events.append(it.ki.wVk)
            return 1

        base = dict(move_x=0.0, move_y=0.0, look_x=0.0, look_y=0.0,
                    tapped_actions=frozenset(), hold_alt_override=True)
        # 记录每次 ESC 按下那一刻 LALT 是否处于按下态（flag 参数第二位）
        lalt_on_esc = []

        orig_key = sink._key

        def tracked_key(vk, down):
            if vk == 0x1B and down:
                lalt_on_esc.append(0xA4 in sink._keys)
            return orig_key(vk, down)

        sink._key = tracked_key
        with mock.patch.object(sm.USER32, "SendInput", fake):
            sink.apply_actions(now=100.0, held_actions=frozenset(), **base)
            self.assertIn(0xA4, sink._keys, "前置条件：程序持有 LALT")
            # 短按 B 触发 close_ui（Esc）
            sink.apply_actions(now=100.01, held_actions=frozenset(),
                               tapped_actions={"close_ui"}, hold_alt_override=True,
                               move_x=0.0, move_y=0.0, look_x=0.0, look_y=0.0)
            for i in range(2, 30):
                sink.apply_actions(now=100.0 + i * 0.02, held_actions=frozenset(),
                                   hold_alt_override=True,
                                   move_x=0.0, move_y=0.0, look_x=0.0, look_y=0.0,
                                   tapped_actions=frozenset())
        self.assertTrue(lalt_on_esc, "Esc 应被真正发送")
        self.assertFalse(any(lalt_on_esc),
                         "Esc 按下时程序持有的 Alt 必须先释放，避免 Alt+Esc 窗口切换")


class RumbleStopRetryTests(unittest.TestCase):
    def test_permanently_failed_stop_is_eventually_abandoned(self):
        """永久失效设备的停震重试必须有上限，不能无限重试/泄漏对象。"""
        from gamepad.feedback_device import Writer, RESET, Output

        class DeadReader:
            connection_generation = 1
            rumble_refresh = 0

            def __init__(self):
                self.attempts = 0

            def write_output(self, state):
                self.attempts += 1
                return False  # 设备永久失效

        reader = DeadReader()
        writer = Writer()
        writer.thread.start()
        try:
            # 停震失败入队
            with writer._lock:
                writer._queue_stop_locked(reader, force=True, now=__import__("time").perf_counter())
            # 等待重试结束并放弃（上限约 1-2s）
            deadline = __import__("time").monotonic() + 4.0
            while __import__("time").monotonic() < deadline and writer.pending_stop_count() > 0:
                __import__("time").sleep(0.02)
            self.assertEqual(writer.pending_stop_count(), 0,
                             "永久失效设备的停震重试必须有上限并最终放弃")
            self.assertLess(reader.attempts, 30, "不得无限重试同一失效设备")
        finally:
            writer.close()


class SendStatusTests(unittest.TestCase):
    def test_frame_send_failure_not_hidden_by_later_success(self):
        """同一帧 K 发送失败、随后鼠标发送成功：不得把整帧误判为全部成功。"""
        import ctypes

        sink = sm.InputSink()
        sink._is_target_foreground = lambda _ts: True
        calls = {"n": 0}

        def fake(n, p, cb):
            calls["n"] += 1
            # 第一次（键盘 VK K）失败，第二次（滚轮）成功
            if calls["n"] == 1:
                ctypes.set_last_error(5)
                return 0
            return 1

        with mock.patch.object(sm.USER32, "SendInput", fake):
            sink._frame_send_failed = False
            sink._key(0x4B, True)      # K 失败
            sink._wheel(-1)            # 滚轮成功
        # 即便最后一次发送成功，本帧仍记录过失败，建造状态不能据此切换。
        self.assertTrue(getattr(sink, "_frame_send_failed", False),
                        "本帧出现过发送失败必须被记录，不能被后续成功覆盖")


class Kunpeng20IdentificationTests(unittest.TestCase):
    def test_kunpeng20_pids_identified_independently(self):
        from gamepad.betop_kunpeng20 import is_betop_kunpeng20
        for pid in (0x5190, 0x5191, 0x5172, 0x5158, 0x5159):
            self.assertTrue(is_betop_kunpeng20(0x20BC, pid),
                            f"PID {pid:04X} 应识别为鲲鹏 20")

    def test_kunpeng20_not_confused_with_kunpeng50(self):
        from gamepad.betop_kunpeng20 import is_betop_kunpeng20
        # 鲲鹏 50 的 PID 不得被识别成鲲鹏 20
        self.assertFalse(is_betop_kunpeng20(0x20BC, 0x5134))
        self.assertFalse(is_betop_kunpeng20(0x20BC, 0x514A))
        # 鲲鹏 50 名称即使含 kp20 子串也不误判（token 精确匹配）
        self.assertFalse(is_betop_kunpeng20(0, 0, "BETOP Kunpeng 50"))

    def test_generic_xbox_name_never_matches(self):
        from gamepad.betop_kunpeng20 import is_betop_kunpeng20
        self.assertFalse(is_betop_kunpeng20(0x045E, 0x0B12, "Xbox 360 Controller"))
        self.assertFalse(is_betop_kunpeng20(0x045E, 0x0B12, "Xbox Wireless Controller"))

    def test_profiles_classify_kunpeng20(self):
        from gamepad.profiles import classify_detail
        kind, name, vendor, domestic = classify_detail(0x20BC, 0x5191, "BTP-KP20EB XINPUT")
        self.assertEqual(kind, Kind.XBOX)
        self.assertIn("鲲鹏 20", name)
        self.assertTrue(domestic)

    def test_kunpeng20_uses_generic_xinput_profile_not_kp50(self):
        from gamepad.feedback_device import describe_reader_capabilities
        reader = mock.Mock()
        reader.feedback_kind = "xinput"
        reader.vid = 0x20BC
        reader.pid = 0x5191
        reader.name = "BTP-KP20EB XINPUT"
        reader.feedback_name = "BTP-KP20EB XINPUT"
        reader.transport = "xinput"
        reader.index = 0
        reader.hid_path = ""
        cap = describe_reader_capabilities(reader)
        self.assertTrue(cap.rumble_supported)
        self.assertFalse(cap.hardware_verified, "未经实机验证的型号不得标记为已验证")
        self.assertEqual(cap.profile_id, "generic_xinput", "鲲鹏20不应套用鲲鹏50调校身份")
        self.assertIn("鲲鹏 20", cap.output_protocol)


if __name__ == "__main__":
    unittest.main()
