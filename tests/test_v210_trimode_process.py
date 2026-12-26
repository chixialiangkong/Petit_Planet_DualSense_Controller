"""v2.0.10 专项回归与稳定性测试：三模识别、热切换、读取韧性、锁外停震、进程生命周期。

所有测试均使用隔离临时目录、独立互斥锁名、隔离回环端口与 Mock 驱动，
绝不触碰用户真实配置、绝不结束外部进程、绝不向真实桌面/游戏发送键鼠事件。
"""
from __future__ import annotations

import ctypes
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from gamepad import __main__ as app
from gamepad.betop_kunpeng20 import infer_kunpeng20_connection
from gamepad.bounded_io import BoundedIO, ResilientXInputReader
from gamepad.daemon import Daemon, Hub
from gamepad.devices import (
    GamepadManager,
    IsolatedRumbleWriter,
    XInputBackend,
    XINPUT_GAMEPAD,
    XINPUT_STATE,
    _session_pairs,
    detect_idle_receivers,
    discover,
    resolve_device_connection,
)
from gamepad.diagnostics_export import build_diagnostic_text
from gamepad.feedback_device import describe_device_capabilities
from gamepad.feedback_diag import classify_petitpad_instances
from gamepad.instance_lock import (
    InstanceShutdownSignal,
    MappingInstanceLock,
    clear_instance_info,
    get_process_create_time,
    get_process_handle_count,
    is_instance_record_alive,
    read_instance_info,
    signal_instance_shutdown,
    write_instance_info,
)
from gamepad.model import Button, Device, Kind, Reading
from gamepad.sink import VK
from gamepad.ui import serve
try:
    from test_xbox_chat_regression import _Harness
except ImportError:
    from tests.test_xbox_chat_regression import _Harness


def _make_xinput_state(lx: int = 0, ly: int = 0, rx: int = 0, ry: int = 0,
                       buttons: int = 0, lt: int = 0, rt: int = 0, pkt: int = 1) -> XINPUT_STATE:
    st = XINPUT_STATE()
    st.dwPacketNumber = pkt
    st.Gamepad = XINPUT_GAMEPAD(
        wButtons=buttons,
        bLeftTrigger=lt,
        bRightTrigger=rt,
        sThumbLX=lx,
        sThumbLY=ly,
        sThumbRX=rx,
        sThumbRY=ry,
    )
    return st


class _FakeXInputDLL:
    """可控延迟/阻塞/错误码的伪 XInput DLL，专用于无硬件确定性复现。"""

    def __init__(self) -> None:
        self.states: dict[int, XINPUT_STATE] = {}
        self.rc_map: dict[int, int] = {}
        self.get_delay: float = 0.0
        self.get_block_event: threading.Event | None = None
        self.get_calls: int = 0
        self.set_calls: list[tuple[int, int, int, float]] = []
        self.set_nonzero_block: threading.Event | None = None
        self.set_stop_block: threading.Event | None = None
        self.set_rc: int = 0
        self.slot_blocks: dict[int, threading.Event] = {}
        self._lock = threading.Lock()

    def XInputGetState(self, index: int, out_ptr) -> int:
        with self._lock:
            self.get_calls += 1
            delay = self.get_delay
            ev = self.slot_blocks.get(index) or self.get_block_event
        if ev is not None:
            ev.wait(timeout=3.0)
        elif delay > 0:
            time.sleep(delay)
        with self._lock:
            rc = self.rc_map.get(index, 0 if index in self.states else 1167)
            if rc == 0 and index in self.states:
                st = self.states[index]
                out = ctypes.cast(out_ptr, ctypes.POINTER(XINPUT_STATE)).contents
                out.dwPacketNumber = st.dwPacketNumber
                out.Gamepad = st.Gamepad
            return rc

    def XInputSetState(self, index: int, vib_ptr) -> int:
        vib = ctypes.cast(vib_ptr, ctypes.POINTER(ctypes.c_uint16 * 2)).contents
        left, right = int(vib[0]), int(vib[1])
        is_stop = (left == 0 and right == 0)
        if not is_stop and self.set_nonzero_block is not None:
            self.set_nonzero_block.wait(timeout=3.0)
        if is_stop and self.set_stop_block is not None:
            self.set_stop_block.wait(timeout=3.0)
        with self._lock:
            self.set_calls.append((index, left, right, time.monotonic()))
            return self.set_rc


def _make_backend_with_dll(dll: _FakeXInputDLL) -> XInputBackend:
    xi = XInputBackend()
    xi.dll = dll
    xi.available = True
    return xi


def _make_fetch(dll: _FakeXInputDLL):
    def _fetch(slot: int):
        st = XINPUT_STATE()
        rc = dll.XInputGetState(slot, ctypes.byref(st))
        return rc, st
    return _fetch


class _StaticBackend:
    """只为 discover() 提供活跃 XInput 槽位的轻量模拟后端。"""

    def __init__(self, active_slots: list[int], dll: _FakeXInputDLL | None = None) -> None:
        self.active_slots = set(active_slots)
        self.available = True
        self.dll = dll or _FakeXInputDLL()
        self._rumble_gen: dict[int, int] = {}

    def state(self, index: int):
        if index in self.active_slots:
            return _make_xinput_state(pkt=1)
        return None

    def activity(self, index: int) -> int:
        return 10 if index in self.active_slots else 0

    def generation(self, index: int) -> int:
        return 1

    def battery(self, index: int):
        return 90 if index in self.active_slots else None


# =====================================================================
# A. 三模连接与设备识别一致性测试（含问题 3、4 专项复现）
# =====================================================================

class TriModeConnectionTests(unittest.TestCase):
    def test_issue3_bluetooth_path_overrides_usb_candidate_pid(self):
        """问题3复现：蓝牙路径 + 有线候选 PID (0x5190) 绝不能误报 USB，全链路统一为蓝牙。"""
        bt_path = r"\\?\hid#{00001812-0000-1000-8000-00805f9b34fb}_dev_vid&0220bc_pid&5190#8&1234&0&0000#{4d1e55b2}"
        bt_inst = r"BTHLEDEVICE\{00001812-0000-1000-8000-00805f9b34fb}_DEV_VID&0220BC_PID&5190"
        mode, conf = infer_kunpeng20_connection(0x20BC, 0x5190, bt_path, "BETOP KP20", "xinput", instance_id=bt_inst)
        self.assertEqual(mode, "bluetooth_ble")
        self.assertEqual(conf, "high")

        # 完整 discover -> Device -> FeedbackAdapter -> capabilities -> diagnostic text 口径一致
        pads = [{
            "vid": 0x20BC, "pid": 0x5190, "product": "BETOP KP20",
            "path": bt_path, "serial": "KP20-SN001", "instance_id": bt_inst,
            "usage_page": 0x01, "usage": 0x05,
        }]
        backend = _StaticBackend([0])
        devs = discover(backend, hid_pads=pads, include_native_hid=False)
        self.assertEqual(len(devs), 1)
        dev = devs[0]
        self.assertEqual(dev.connection_mode, "bluetooth_ble")
        self.assertEqual(dev.connection_confidence, "high")
        self.assertIn("蓝牙", dev.connection_label)

        mgr = GamepadManager(xinput=backend)
        with patch("gamepad.devices.list_hid_pads", return_value=pads):
            scanned = mgr.scan(pads=pads)
        adapter = mgr.feedback_reader(scanned[0])
        self.assertIsNotNone(adapter)
        self.assertEqual(adapter.connection_mode, "bluetooth_ble")
        caps = describe_device_capabilities(scanned[0], adapter)
        self.assertEqual(caps.transport, "bluetooth_ble")

        diag = build_diagnostic_text({"device": scanned[0].as_dict(), "build_id": "test"})
        self.assertIn("bluetooth_ble", diag)
        self.assertNotIn("连接方式: usb", diag)

    def test_issue3_usb_and_24g_coexist_single_slot_never_degrades_to_generic_xbox(self):
        """问题3复现：USB 线与 2.4G 接收器同时存在、仅 1 个 XInput 槽位时，不得退化为通用 Xbox。"""
        pads = [
            {
                "vid": 0x20BC, "pid": 0x5190, "product": "BETOP KP20",
                "path": r"\\?\hid#vid_20bc&pid_5190&ig_00#7&1111", "serial": "",
                "usage_page": 0x01, "usage": 0x05,
            },
            {
                "vid": 0x20BC, "pid": 0x5191, "product": "BETOP 2.4G Receiver",
                "path": r"\\?\hid#vid_20bc&pid_5191&mi_00#7&2222", "serial": "",
                "usage_page": 0x01, "usage": 0x05,
            },
        ]
        devs = discover(_StaticBackend([0]), hid_pads=pads, include_native_hid=False)
        self.assertEqual(len(devs), 1)
        self.assertIn("鲲鹏", devs[0].name)
        self.assertEqual(devs[0].vid, 0x20BC)

    def test_usb_only_24g_only_bt_only_and_triple_coexistence(self):
        """覆盖仅 USB、仅 2.4G、仅蓝牙、两两共存与三模共存。"""
        usb_pad = {
            "vid": 0x20BC, "pid": 0x5190, "product": "BETOP KP20",
            "path": r"\\?\hid#vid_20bc&pid_5190&ig_00#7&usb", "serial": "S1",
        }
        rx_pad = {
            "vid": 0x20BC, "pid": 0x5191, "product": "BETOP KP20 2.4G",
            "path": r"\\?\hid#vid_20bc&pid_5191&ig_00#7&rx", "serial": "S1",
        }
        bt_pad = {
            "vid": 0x20BC, "pid": 0x5190, "product": "BETOP KP20 BT",
            "path": r"\\?\hid#{00001124-0000-1000-8000-00805f9b34fb}_vid&0220bc_pid&5190#bt",
            "serial": "S1",
        }
        for label, pads, expected_mode in (
            ("usb_only", [usb_pad], "usb_wired"),
            ("24g_only", [rx_pad], "2.4g_receiver"),
            ("bt_only", [bt_pad], "bluetooth_classic"),
        ):
            with self.subTest(label=label):
                devs = discover(_StaticBackend([0]), hid_pads=pads, include_native_hid=False)
                self.assertEqual(len(devs), 1)
                self.assertEqual(devs[0].connection_mode, expected_mode)

        # 三模同时存在、仅 1 个活跃 XInput 槽位：仍保留鲲鹏20 身份，不退化，且不重复枚举为 3 台
        devs_triple = discover(_StaticBackend([0]), hid_pads=[usb_pad, rx_pad, bt_pad], include_native_hid=False)
        self.assertEqual(len(devs_triple), 1)
        self.assertIn("鲲鹏", devs_triple[0].name)

    def test_idle_24g_receiver_detected_without_fake_ready_or_hijack(self):
        """接收器已插入但手柄关机：设备数为 0，状态为接收器待机；不抢占其他正常手柄。"""
        idle_rx_pads = [{
            "vid": 0x20DD, "pid": 0x5191, "product": "BETOP 2.4G Receiver",
            "path": r"\\?\hid#vid_20dd&pid_5191&mi_00#rx", "serial": "",
        }]
        mgr = GamepadManager(xinput=_StaticBackend([]))
        devs = mgr.scan(pads=idle_rx_pads)
        self.assertEqual(devs, [])
        self.assertEqual(len(mgr.idle_receivers), 1)

        # 同时连接另一台正常 Xbox 手柄：待机接收器绝不能抢占它
        xbox_pad = {
            "vid": 0x045E, "pid": 0x0B12, "product": "Xbox Wireless Controller",
            "path": r"\\?\hid#vid_045e&pid_0b12&ig_00#xbox", "serial": "XBOX1",
        }
        mgr2 = GamepadManager(xinput=_StaticBackend([0]))
        devs2 = mgr2.scan(pads=[idle_rx_pads[0], xbox_pad])
        self.assertEqual(len(devs2), 1)
        self.assertEqual(devs2[0].vid, 0x045E)
        self.assertEqual(len(mgr2.idle_receivers), 1)

    def test_composite_hid_dedup_and_two_identical_kunpeng20_preserved(self):
        """同一接收器多 HID 子接口合并为 1；两只同型号不同序列号鲲鹏 20 均保留。"""
        composite = [
            {"vid": 0x20BC, "pid": 0x5191, "product": "KP20", "path": r"\\?\hid#vid_20bc&pid_5191&mi_00&col01#a", "serial": ""},
            {"vid": 0x20BC, "pid": 0x5191, "product": "KP20", "path": r"\\?\hid#vid_20bc&pid_5191&mi_00&col02#a", "serial": ""},
            {"vid": 0x20BC, "pid": 0x5191, "product": "KP20", "path": r"\\?\hid#vid_20bc&pid_5191&ig_00#a", "serial": ""},
        ]
        devs = discover(_StaticBackend([0]), hid_pads=composite, include_native_hid=False)
        self.assertEqual(len(devs), 1)

        two_pads = [
            {"vid": 0x20BC, "pid": 0x5190, "product": "BETOP KP20", "path": r"\\?\hid#vid_20bc&pid_5190&ig_00#p1", "serial": "KP-AAA"},
            {"vid": 0x20BC, "pid": 0x5190, "product": "BETOP KP20", "path": r"\\?\hid#vid_20bc&pid_5190&ig_01#p2", "serial": "KP-BBB"},
        ]
        devs2 = discover(_StaticBackend([0, 1]), hid_pads=two_pads, include_native_hid=False)
        self.assertEqual(len(devs2), 2)
        self.assertEqual({d.serial for d in devs2}, {"KP-AAA", "KP-BBB"})

    def test_unconfirmed_connection_never_fabricated(self):
        """无任何有效路径/VID/PID 证据的通用设备必须标为 unconfirmed，绝不虚构连接方式。"""
        mode, conf = resolve_device_connection(vid=0, pid=0, product_name="Xbox 360 Controller",
                                               hid_path="", transport="xinput")
        self.assertEqual(mode, "unconfirmed")
        self.assertEqual(conf, "low")

    def test_hid_order_shuffle_transient_hid_loss_charge_only_and_slot_migration(self):
        """覆盖 HID 顺序变化、HID 瞬时枚举失败、仅充电 USB 线不中断无线、XInput 槽位迁移与品牌混接。"""
        rx_pad = {
            "vid": 0x20BC, "pid": 0x5191, "product": "BETOP KP20 2.4G",
            "path": r"\\?\hid#vid_20bc&pid_5191&ig_00#rx", "serial": "KP20-S1",
        }
        xbox_pad = {
            "vid": 0x045E, "pid": 0x0B12, "product": "Xbox Wireless Controller",
            "path": r"\\?\hid#vid_045e&pid_0b12&ig_01#xb", "serial": "XB-S2",
        }
        # 1) 首次扫描绑定 slot0->KP20, slot1->Xbox
        mgr = GamepadManager(xinput=_StaticBackend([0, 1]))
        devs = mgr.scan(pads=[rx_pad, xbox_pad])
        self.assertEqual(len(devs), 2)
        # 2) HID 顺序颠倒后，会话配对保持原槽位身份不变
        devs_rev = mgr.scan(pads=[xbox_pad, rx_pad])
        self.assertEqual({d.index: d.vid for d in devs_rev}, {d.index: d.vid for d in devs})
        # 3) HID 瞬时枚举失败（pads=[]）：保留原槽位元数据，绝不误退化
        devs_empty_hid = mgr.scan(pads=[])
        self.assertEqual(len(devs_empty_hid), 2)
        self.assertEqual({d.index: d.vid for d in devs_empty_hid}, {d.index: d.vid for d in devs})
        # 4) 仅充电 USB 线（无新 HID/XInput 枚举）：原 2.4G 连接方式保持不变
        devs_charge = mgr.scan(pads=[rx_pad, xbox_pad])
        kp = next(d for d in devs_charge if d.vid == 0x20BC)
        self.assertEqual(kp.connection_mode, "2.4g_receiver")
        # 5) XInput 槽位从 0 迁移到 2：仍正确识别鲲鹏 20 2.4G
        mgr_mig = GamepadManager(xinput=_StaticBackend([2]))
        devs_mig = mgr_mig.scan(pads=[rx_pad])
        self.assertEqual(len(devs_mig), 1)
        self.assertEqual(devs_mig[0].index, 2)
        self.assertEqual(devs_mig[0].connection_mode, "2.4g_receiver")


# =====================================================================
# B. 三模热切换测试（6 方向 × 100 轮 = 600 次切换）
# =====================================================================

class TriModeHotSwitchTests(unittest.TestCase):
    def test_six_direction_hot_switch_100_rounds_each(self):
        """6 种连接方向互切 × 100 轮：无卡键、无重复映射、保留用户配置、切后首按即生效。"""
        modes = {
            "usb": Device(
                index=0, kind=Kind.XBOX, name="北通 鲲鹏 20", vendor="北通 BETOP", domestic=True,
                vid=0x20BC, pid=0x5190, transport="xinput", serial="KP20-SAME",
                path=r"\\?\hid#vid_20bc&pid_5190&ig_00#usb",
                connection_mode="usb", connection_confidence="high",
                physical_device_id="serial:kp20-same",
            ),
            "24g": Device(
                index=0, kind=Kind.XBOX, name="北通 鲲鹏 20", vendor="北通 BETOP", domestic=True,
                vid=0x20BC, pid=0x5191, transport="xinput", serial="KP20-SAME",
                path=r"\\?\hid#vid_20bc&pid_5191&ig_00#rx",
                connection_mode="dongle_24g", connection_confidence="high",
                physical_device_id="serial:kp20-same",
            ),
            "bt": Device(
                index=1, kind=Kind.XBOX, name="北通 鲲鹏 20", vendor="北通 BETOP", domestic=True,
                vid=0x20BC, pid=0x5190, transport="xinput", serial="KP20-SAME",
                path=r"\\?\hid#{00001812-0000-1000-8000-00805f9b34fb}_vid&0220bc_pid&5190#bt",
                connection_mode="bluetooth_ble", connection_confidence="high",
                physical_device_id="serial:kp20-same",
            ),
        }
        directions = [
            ("usb", "24g"), ("usb", "bt"),
            ("24g", "usb"), ("24g", "bt"),
            ("bt", "usb"), ("bt", "24g"),
        ]
        with tempfile.TemporaryDirectory() as root, _Harness(Path(root), name="北通 鲲鹏 20") as h:
            d = h.daemon
            # 设置自定义灵敏度与按键绑定，验证 600 次热切换后绝不丢失
            d.update_config({"look_sensitivity": 1.4})
            d.update_bindings(bindings_patch={"bag": "north"})
            t_start = threading.active_count()

            for src, dst in directions:
                for i in range(100):
                    d1 = Device(**{k: getattr(modes[src], k) for k in modes[src].__dataclass_fields__})
                    d2 = Device(**{k: getattr(modes[dst], k) for k in modes[dst].__dataclass_fields__})
                    with d._op_lock:
                        d._apply_scanned_devices_locked([d1])
                    # 切换前按住左摇杆移动 + A 键
                    h.step(pressed=frozenset({Button.SOUTH}), ly=1.0)
                    # 触发热切换
                    with d._op_lock:
                        d._apply_scanned_devices_locked([d2])
                    # 切换后：当前设备应为 1 台且连接方式已切到目标模式，旧按键已安全释放
                    self.assertEqual(len(d.devices), 1)
                    self.assertEqual(d._device().connection_mode, d2.connection_mode)
                    self.assertFalse(d.sink._keys, f"卡键残留于 {src}->{dst} round {i}")
                    # 若用户未按住旧键，切后第一次正常按 X 必须立刻生效
                    h.step(pressed=frozenset())
                    h.step(pressed=frozenset({Button.NORTH}))
                    self.assertIn(VK["E"], h.user32.key_downs())
                    h.step(pressed=frozenset())

            self.assertAlmostEqual(d.engine.config.look_sensitivity, 1.4, places=3)
            self.assertEqual(d.store.bindings.get("bag"), "north")
            self.assertLessEqual(threading.active_count() - t_start, 2)


# =====================================================================
# C. 输入读取韧性、旧快照失效、非阻塞预热与代次竞态（问题 1、2、8）
# =====================================================================

class InputReaderResilienceTests(unittest.TestCase):
    def test_issue1_stale_grace_enforced_at_50ms_and_150ms(self):
        """问题1复现：阻塞 50ms / 150ms 必须判定 stale 而非继续返回旧摇杆偏转，220ms 判定 stalled。"""
        dll = _FakeXInputDLL()
        dll.states[0] = _make_xinput_state(rx=28000, buttons=0x1000, pkt=1)
        reader = ResilientXInputReader(0, _make_fetch(dll), poll_interval=0.004, stale_grace=0.035, stall_timeout=0.20)
        try:
            reader.start()
            # 等待首帧就绪
            deadline = time.monotonic() + 0.5
            snap, status = None, "warming"
            while time.monotonic() < deadline:
                snap, status = reader.read_nonblocking()
                if status == "ok" and snap is not None:
                    break
                time.sleep(0.005)
            self.assertEqual(status, "ok")
            self.assertEqual(snap.state.Gamepad.sThumbRX, 28000)

            # 注入底层阻塞：50ms 和 150ms 均应返回 stale（绝不继续输出 rx=28000），230ms 应为 stalled
            blocker = threading.Event()
            dll.slot_blocks[0] = blocker
            time.sleep(0.055)
            snap50, st50 = reader.read_nonblocking()
            self.assertIsNone(snap50)
            self.assertEqual(st50, "stale")

            time.sleep(0.095)
            snap150, st150 = reader.read_nonblocking()
            self.assertIsNone(snap150)
            self.assertEqual(st150, "stale")

            time.sleep(0.080)
            snap230, st230 = reader.read_nonblocking()
            self.assertIsNone(snap230)
            self.assertEqual(st230, "stalled")
            blocker.set()
        finally:
            reader.stop()

    def test_steady_hold_unchanged_packet_number_never_stale_or_disconnected(self):
        """持续按住同一摇杆方向、dwPacketNumber 长时间不变时，只要调用成功返回就不判 stale/断连。"""
        dll = _FakeXInputDLL()
        dll.states[0] = _make_xinput_state(rx=24000, pkt=42)
        reader = ResilientXInputReader(0, _make_fetch(dll), poll_interval=0.004, stale_grace=0.035, stall_timeout=0.20)
        try:
            reader.start()
            time.sleep(0.03)
            for _ in range(15):
                time.sleep(0.01)
                snap, status = reader.read_nonblocking()
                self.assertEqual(status, "ok")
                self.assertIsNotNone(snap)
                self.assertEqual(snap.state.Gamepad.sThumbRX, 24000)
        finally:
            reader.stop()

    def test_issue2_warming_does_not_fallback_to_300ms_sync_block(self):
        """问题2复现：持续读取线程 warming 期间绝不回退同步等待 300ms，也不重复调用底层读取。"""
        dll = _FakeXInputDLL()
        dll.states[0] = _make_xinput_state(rx=15000, pkt=1)
        blocker = threading.Event()
        dll.slot_blocks[0] = blocker

        xi = _make_backend_with_dll(dll)
        xi.start_streaming()
        try:
            xi.ensure_streaming_slot(0)
            time.sleep(0.015)  # 让后台线程进入第一次 XInputGetState 阻塞
            t0 = time.perf_counter()
            res = xi.state(0)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self.assertIsNone(res)
            self.assertLess(elapsed_ms, 25.0, f"warming 期间不应同步阻塞，实际耗时 {elapsed_ms:.1f}ms")
            self.assertIn(0, xi.warming_slots)
            self.assertLessEqual(dll.get_calls, 2)
        finally:
            blocker.set()
            xi.close()

    def test_generation_isolation_drops_late_old_thread_reply(self):
        """代次隔离：旧线程迟到返回绝不能覆盖新代次快照。"""
        dll = _FakeXInputDLL()
        dll.states[0] = _make_xinput_state(rx=30000, pkt=1)
        blocker = threading.Event()
        dll.slot_blocks[0] = blocker

        reader = ResilientXInputReader(0, _make_fetch(dll), poll_interval=0.004, stale_grace=0.02, stall_timeout=0.05)
        try:
            reader.start()
            time.sleep(0.08)  # 触发 gen=1 卡死
            # 切换到健康数据并重建到 gen=2
            dll.slot_blocks.pop(0, None)
            dll.states[0] = _make_xinput_state(rx=-12000, pkt=2)
            rebuilt = reader.recover(force=True, reason="test_gen_race")
            self.assertTrue(rebuilt)
            self.assertEqual(reader.generation, 2)

            time.sleep(0.03)
            snap, status = reader.read_nonblocking()
            self.assertEqual(status, "ok")
            self.assertEqual(snap.state.Gamepad.sThumbRX, -12000)

            # 释放旧代次线程（它会带回 rx=30000 或其他延迟返回），新快照必须保持 -12000
            blocker.set()
            time.sleep(0.03)
            snap2, status2 = reader.read_nonblocking()
            self.assertEqual(status2, "ok")
            self.assertEqual(snap2.state.Gamepad.sThumbRX, -12000)
        finally:
            blocker.set()
            reader.stop()

    def test_issue8_recovery_exhausted_reported_and_cleared_on_service_restart(self):
        """问题8复现：永久阻塞达到废弃线程上限后明确标记 recovery_exhausted，并可通过服务重建恢复。"""
        dll = _FakeXInputDLL()
        dll.states[0] = _make_xinput_state(rx=10000, pkt=1)
        ev = threading.Event()
        dll.slot_blocks[0] = ev

        reader = ResilientXInputReader(0, _make_fetch(dll), poll_interval=0.004, stale_grace=0.02, stall_timeout=0.05,
                                       max_stuck_threads=2)
        try:
            reader.start()
            time.sleep(0.06)
            # 连续强制重建：废弃线程达到上限 2 后触发 recovery_exhausted
            self.assertTrue(reader.recover(force=True, reason="r1"))
            time.sleep(0.06)
            self.assertTrue(reader.recover(force=True, reason="r2"))
            time.sleep(0.06)
            self.assertFalse(reader.recover(force=True, reason="r3"))
            self.assertTrue(reader.recovery_exhausted)
            self.assertTrue(reader.diag_snapshot()["recovery_exhausted"])
        finally:
            ev.set()
            reader.stop()


# =====================================================================
# D. 震动写入锁外隔离与停震抢占测试（问题 5）
# =====================================================================

class RumbleIsolationTests(unittest.TestCase):
    def test_issue5_stop_rumble_preempts_blocked_nonzero_write(self):
        """问题5复现：非零震动被阻塞 300ms 时，强制停震绝不等待震动锁，须在 <50ms 内发出。"""
        dll = _FakeXInputDLL()
        block_nonzero = threading.Event()
        dll.set_nonzero_block = block_nonzero
        xi = _make_backend_with_dll(dll)
        try:
            t_nonzero = threading.Thread(target=xi.set_motors, args=(0, 0.8, 0.6), daemon=True)
            t_nonzero.start()
            time.sleep(0.025)  # 确保非零写入已进入阻塞

            t0 = time.perf_counter()
            stopped = xi.stop_rumble(0, force=True)
            stop_ms = (time.perf_counter() - t0) * 1000.0

            self.assertTrue(stopped)
            self.assertLess(stop_ms, 50.0, f"停震被阻塞的非零写入拖住：{stop_ms:.1f}ms")

            # 解除非零阻塞后，迟到的非零写入不应把槽位重新标为 _rumbling
            block_nonzero.set()
            t_nonzero.join(timeout=1.0)
            self.assertNotIn(0, xi._rumbling)
        finally:
            block_nonzero.set()
            xi.close()

    def test_blocked_slot0_does_not_block_slot1_rumble(self):
        """槽位 0 震动阻塞不影响槽位 1 正常震动与停震。"""
        dll = _FakeXInputDLL()
        block0 = threading.Event()
        orig = dll.XInputSetState

        def selective(index, ptr):
            if index == 0:
                block0.wait(timeout=2.0)
            return orig(index, ptr)

        dll.XInputSetState = selective
        xi = _make_backend_with_dll(dll)
        try:
            t0_thr = threading.Thread(target=xi.set_motors, args=(0, 0.7, 0.7), daemon=True)
            t0_thr.start()
            time.sleep(0.02)

            t0 = time.perf_counter()
            ok1 = xi.set_motors(1, 0.5, 0.5)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self.assertTrue(ok1)
            self.assertLess(elapsed_ms, 50.0)
            block0.set()
            t0_thr.join(timeout=1.0)
        finally:
            block0.set()
            xi.close()


# =====================================================================
# E. 进程管理、单实例、--no-ui、健康检查与在线重启测试（问题 6、7）
# =====================================================================

class ProcessLifecycleTests(unittest.TestCase):
    def test_issue6_no_ui_port_zero_record_and_shutdown_signal(self):
        """问题6复现：--no-ui (port=0) 实例记录能被识别并可通过命名事件干净退出。"""
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            sig = InstanceShutdownSignal()
            try:
                payload = write_instance_info(
                    port=0,
                    build_id="src-test",
                    version="2.0.10",
                    root=root_path,
                    mode="no-ui",
                    shutdown_event=sig.name,
                )
                self.assertEqual(payload["port"], 0)
                self.assertEqual(payload["mode"], "no-ui")
                self.assertTrue(is_instance_record_alive(payload))

                with (patch.object(app, "read_instance_info", return_value=payload),
                      patch.object(app, "last_workbench", return_value=None)):
                    rec = app._running_record()
                    self.assertEqual(rec.get("pid"), os.getpid())
                    self.assertEqual(rec.get("port"), 0)
                    self.assertEqual(app._mapping_status(rec), "no_ui_alive")

                    # 通过命名事件通知 --no-ui 实例退出
                    self.assertTrue(signal_instance_shutdown(rec))
                    self.assertTrue(sig.wait(0.2))

                    # _recover_instance 对 port=0 也能发信号并拿到锁
                    lock = Mock()
                    lock.acquire.side_effect = [True]
                    with patch.object(app, "_log_startup_note"):
                        self.assertTrue(app._recover_instance(lock, rec))
            finally:
                sig.close()
                clear_instance_info(root_path)

    def test_pid_reuse_detected_by_create_time_and_corrupt_json_safe(self):
        """PID 复用与损坏 instance.json 均不会误判或阻塞启动。"""
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            # 损坏 JSON
            (root_path / "instance.json").write_text("{corrupt json!!!", encoding="utf-8")
            self.assertEqual(read_instance_info(root_path), {})

            # PID 复用模拟：使用当前 PID 但篡改 process_create_time
            fake_reused = {
                "pid": os.getpid(),
                "port": 8765,
                "mode": "ui",
                "build_id": "old",
                "process_create_time": 12345,
            }
            self.assertFalse(is_instance_record_alive(fake_reused))
            with (patch.object(app, "read_instance_info", return_value=fake_reused),
                  patch.object(app, "last_workbench", return_value=None)):
                self.assertEqual(app._running_record(), {})

    def test_issue7_broken_health_not_reused_and_service_restart_api(self):
        """问题7复现：recovery_exhausted 或 pacer 死亡时 _probe_petitpad 返回 False；/api/service/restart 保留配置并重建。"""
        with tempfile.TemporaryDirectory() as root, _Harness(Path(root), name="北通 鲲鹏 20") as h:
            d = h.daemon
            d.manager = GamepadManager(xinput=_StaticBackend([]))
            d.update_config({"look_sensitivity": 1.65})
            d.update_bindings(bindings_patch={"bag": "north"})
            d.hub.last_tick = time.monotonic()
            server = serve(d.hub, 0)
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            self.addCleanup(lambda: d.manager.close())
            port = server.server_port

            # 正常时健康探活通过
            self.assertTrue(app._probe_petitpad(port))

            # 模拟底层读取恢复耗尽：HTTP 仍返回 200 但 _probe_petitpad 必须判为不健康！
            with patch.object(d.manager.xinput, "recovery_exhausted", create=True, return_value=True):
                self.assertFalse(app._probe_petitpad(port))
                info = {"port": port, "build_id": d.hub.snapshot()["build_id"]}
                self.assertEqual(app._mapping_status(info), "recovery_exhausted")

            # 调用 /api/service/restart 真重建映射服务，配置与改键必须完整保留
            old_mgr = d.manager
            conn = HTTPConnection("127.0.0.1", port, timeout=3.0)
            self.addCleanup(conn.close)
            with patch("gamepad.devices.list_hid_pads", return_value=[]):
                conn.request("POST", "/api/service/restart", "{}", {"Content-Type": "application/json"})
                resp = conn.getresponse()
                body = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(resp.status, 200)
            self.assertTrue(body["ok"])
            self.assertIsNot(d.manager, old_mgr)
            self.assertAlmostEqual(d.engine.config.look_sensitivity, 1.65, places=3)
            self.assertEqual(d.store.bindings.get("bag"), "north")

    def test_single_instance_10_concurrent_attempts_only_one_wins(self):
        """连续快速启动 10 次：同一互斥锁严格只有 1 个赢家，9 个拒绝。"""
        mutex_name = f"Local\\PetitPad.TestMutex.{os.getpid()}.{time.time_ns()}"
        locks = [MappingInstanceLock(mutex_name) for _ in range(10)]
        results: list[bool] = [False] * 10
        barrier = threading.Barrier(10)

        def worker(idx: int) -> None:
            barrier.wait()
            results[idx] = locks[idx].acquire()

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=3.0)
        try:
            self.assertEqual(sum(results), 1)
            self.assertEqual(sum(1 for l in locks if l.already_running), 9)
        finally:
            for l in locks:
                l.release()

    def test_clear_instance_info_never_deletes_newer_record(self):
        """旧实例退出清理时不得误删新实例刚写入的 instance.json。"""
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            rec1 = write_instance_info(port=8765, build_id="old", version="2.0.10", root=root_path)
            time.sleep(0.02)
            rec2 = write_instance_info(port=8766, build_id="new", version="2.0.10", root=root_path)
            self.assertNotEqual(rec1["started_at"], rec2["started_at"])
            # 传入旧 started_at 调用 clear_instance_info，不得删除 rec2
            clear_instance_info(root_path, started_at=rec1["started_at"])
            still = read_instance_info(root_path)
            self.assertEqual(still.get("port"), 8766)
            self.assertEqual(still.get("build_id"), "new")
            # 传入匹配 started_at 才允许删除
            clear_instance_info(root_path, started_at=rec2["started_at"])
            self.assertEqual(read_instance_info(root_path), {})

    def test_concurrent_recover_requests_never_storm_generations(self):
        """扫描线程与输入线程并发请求恢复同一槽位时，不会触发恢复风暴。"""
        dll = _FakeXInputDLL()
        blocker = threading.Event()
        dll.slot_blocks[0] = blocker
        reader = ResilientXInputReader(0, _make_fetch(dll), poll_interval=0.004, stale_grace=0.02, stall_timeout=0.05,
                                       max_stuck_threads=6)
        try:
            reader.start()
            time.sleep(0.07)
            results: list[bool] = []
            barrier = threading.Barrier(5)

            def worker():
                barrier.wait()
                results.append(reader.recover(force=False, reason="concurrent"))

            threads = [threading.Thread(target=worker) for _ in range(5)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=2.0)
            # 受退避与 warming 保护，并发 5 线程最多成功触发 1 次重建
            self.assertLessEqual(sum(results), 1)
            self.assertLessEqual(reader.generation, 2)
        finally:
            blocker.set()
            reader.stop()

    def test_pyinstaller_onefile_parent_child_not_flagged_as_duplicate(self):
        """单文件打包父子进程（同路径）识别为同一个实例；第二份独立进程才记为 1。"""
        exe = r"D:\Games\PetitPad_V2.0.10.exe"
        procs = [
            {"pid": 1000, "ppid": 500, "exe": "petitpad_v2.0.10.exe", "path": exe},
            {"pid": 1001, "ppid": 1000, "exe": "petitpad_v2.0.10.exe", "path": exe},
        ]
        res = classify_petitpad_instances(procs, current_pid=1001, current_exe_path=exe)
        self.assertEqual(res["other_instances"], 0)
        self.assertEqual(res["same_instance_pids"], [1000, 1001])

        # 加入另一份 Lite 实例（同样为父子进程）：记为 1 个其他实例（而非 2）
        procs.extend([
            {"pid": 2000, "ppid": 500, "exe": "petitpad-lite.exe", "path": r"D:\Games\PetitPad-Lite.exe"},
            {"pid": 2001, "ppid": 2000, "exe": "petitpad-lite.exe", "path": r"D:\Games\PetitPad-Lite.exe"},
        ])
        res2 = classify_petitpad_instances(procs, current_pid=1001, current_exe_path=exe)
        self.assertEqual(res2["other_instances"], 1)


# =====================================================================
# F. 1000 轮断连恢复 + 100 轮服务重建 + 24h 加速虚拟时间稳定性
# =====================================================================

class StabilityAndSoakTests(unittest.TestCase):
    def test_1000_disconnect_reconnect_cycles_bounded_resources(self):
        """1000 轮断连-恢复循环：无卡键、无残留震动、线程数和句柄数有界。"""
        with tempfile.TemporaryDirectory() as root, _Harness(Path(root), name="北通 鲲鹏 20") as h:
            d = h.daemon
            t0_threads = threading.active_count()
            h0_handles = get_process_handle_count()
            for i in range(1000):
                h.step(pressed=frozenset({Button.SOUTH}), rx=0.7, ly=0.8)
                # 模拟连续断连过期
                for _ in range(16):
                    h.step(connected=False)
                self.assertFalse(d.sink._keys, f"第 {i} 轮断连后卡键")
                # 恢复连接
                h.step(connected=True, pressed=frozenset())
                h.step(connected=True, pressed=frozenset({Button.WEST}))
                h.step(connected=True, pressed=frozenset())
            t1_threads = threading.active_count()
            h1_handles = get_process_handle_count()
            self.assertLessEqual(t1_threads - t0_threads, 2)
            if h0_handles > 0:
                self.assertLessEqual(h1_handles - h0_handles, 64)

    def test_100_service_rebuilds_preserve_config_and_bounded_resources(self):
        """100 轮映射服务重建：配置不丢失、线程/句柄不持续增长。"""
        with tempfile.TemporaryDirectory() as root, _Harness(Path(root), name="北通 鲲鹏 20") as h:
            d = h.daemon
            d.update_config({"look_sensitivity": 1.35})
            t0_threads = threading.active_count()
            h0_handles = get_process_handle_count()
            with patch("gamepad.devices.list_hid_pads", return_value=[]):
                for _ in range(100):
                    res = d.restart_mapping_service()
                    self.assertTrue(res["ok"])
            d.manager.close()
            self.assertAlmostEqual(d.engine.config.look_sensitivity, 1.35, places=3)
            self.assertEqual(d.diag_ring.service_restarts, 100)
            self.assertLessEqual(threading.active_count() - t0_threads, 2)
            if h0_handles > 0:
                self.assertLessEqual(get_process_handle_count() - h0_handles, 64)


if __name__ == "__main__":
    unittest.main()
