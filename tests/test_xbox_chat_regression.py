"""Comprehensive 32+ scenario regression tests for Xbox A-key / chat / RT input pipeline.

Every test inspects the ACTUAL Win32 INPUT structs prepared for USER32.SendInput
(keyboard VK + keyup/keydown flags and mouse button/move flags), never only
intermediate action names. All tests use isolated temporary directories.
"""
from __future__ import annotations

import ctypes
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest import mock

from gamepad import __main__ as app_main
from gamepad.bindings import (
    BINDINGS_SCHEMA_VERSION,
    BindingStore,
    DEFAULT_BINDINGS,
)
from gamepad.daemon import DISCONNECT_GRACE_FRAMES, Daemon, Hub
from gamepad.devices import BUTTON_BITS, XINPUT_GAMEPAD, XINPUT_STATE, XInputBackend
from gamepad.engine import ConfigStore, EngineConfig
from gamepad.feedback_config import Presets
from gamepad.feedback_service import FeedbackService
from gamepad.instance_lock import MappingInstanceLock
from gamepad.menu_selection import MenuFrame, MenuLayout
from gamepad.model import Button, Device, Kind, Reading
import gamepad.daemon as daemon_mod
import gamepad.sink as sink_mod
from gamepad.sink import (
    INPUT,
    INPUT_KEYBOARD,
    INPUT_MOUSE,
    KEYEVENTF_KEYUP,
    MOUSEEVENTF_LEFTDOWN,
    MOUSEEVENTF_LEFTUP,
    MOUSEEVENTF_MOVE,
    MOUSEEVENTF_RIGHTDOWN,
    MOUSEEVENTF_RIGHTUP,
    VK,
)


class _SendInputCapture:
    """Fake USER32 capturing every real Win32 INPUT struct passed to SendInput."""

    def __init__(self, *, cursor_visible: bool = False, foreground_ok: bool = True) -> None:
        self.cursor_visible_flag = cursor_visible
        self.foreground_ok = foreground_ok
        self.events: list[dict] = []
        self._lock = threading.Lock()
        self.cursor_positions: list[tuple[int, int]] = []
        self.async_keys: dict[int, int] = {}

    def SendInput(self, count, ptr, _size):  # noqa: N802
        item = ctypes.cast(ptr, ctypes.POINTER(INPUT)).contents
        rec: dict
        if item.type == INPUT_KEYBOARD:
            rec = {
                "kind": "key",
                "vk": int(item.ki.wVk),
                "down": not bool(item.ki.dwFlags & KEYEVENTF_KEYUP),
                "flags": int(item.ki.dwFlags),
                "extra": int(item.ki.dwExtraInfo),
            }
        elif item.type == INPUT_MOUSE:
            flags = int(item.mi.dwFlags)
            rec = {
                "kind": "mouse",
                "flags": flags,
                "dx": int(item.mi.dx),
                "dy": int(item.mi.dy),
                "extra": int(item.mi.dwExtraInfo),
            }
        else:
            rec = {"kind": "other", "type": int(item.type)}
        with self._lock:
            self.events.append(rec)
        return int(count)

    def MapVirtualKeyW(self, vk, _mode):  # noqa: N802
        return int(vk) & 0xFF

    def GetCursorInfo(self, info_ptr):  # noqa: N802
        info = ctypes.cast(info_ptr, ctypes.POINTER(sink_mod.CURSORINFO)).contents
        info.flags = 0x00000001 if self.cursor_visible_flag else 0
        return 1

    def GetCursorPos(self, pt_ptr):  # noqa: N802
        pt = ctypes.cast(pt_ptr, ctypes.POINTER(ctypes.wintypes.POINT)).contents
        pt.x, pt.y = self.cursor_positions[-1] if self.cursor_positions else (500, 500)
        return 1

    def SetCursorPos(self, x, y):  # noqa: N802
        self.cursor_positions.append((int(x), int(y)))
        return 1

    def GetAsyncKeyState(self, vk):  # noqa: N802
        return int(self.async_keys.get(int(vk), 0))

    def GetForegroundWindow(self):  # noqa: N802
        return 12345 if self.foreground_ok else 0

    def GetWindowThreadProcessId(self, _hwnd, pid_ptr):  # noqa: N802
        pid = ctypes.cast(pid_ptr, ctypes.POINTER(ctypes.wintypes.DWORD)).contents
        pid.value = 4321 if self.foreground_ok else 0
        return 1

    def key_downs(self) -> list[int]:
        with self._lock:
            return [e["vk"] for e in self.events if e["kind"] == "key" and e["down"]]

    def key_ups(self) -> list[int]:
        with self._lock:
            return [e["vk"] for e in self.events if e["kind"] == "key" and not e["down"]]

    def mouse_left_downs(self) -> int:
        with self._lock:
            return sum(1 for e in self.events if e["kind"] == "mouse" and (e["flags"] & MOUSEEVENTF_LEFTDOWN))

    def mouse_left_ups(self) -> int:
        with self._lock:
            return sum(1 for e in self.events if e["kind"] == "mouse" and (e["flags"] & MOUSEEVENTF_LEFTUP))

    def mouse_moves(self) -> int:
        with self._lock:
            return sum(1 for e in self.events if e["kind"] == "mouse" and (e["flags"] & MOUSEEVENTF_MOVE))

    def has_enter(self) -> bool:
        return VK["ENTER"] in self.key_downs() or VK["ENTER"] in self.key_ups()

    def clear(self) -> None:
        with self._lock:
            self.events.clear()


class _Harness:
    """Isolated Daemon + SendInput capture harness (zero real OS SendInput or user config)."""

    def __init__(
        self,
        tmp: Path,
        *,
        kind: Kind = Kind.XBOX,
        name: str = "Xbox Wireless Controller",
        transport: str = "xinput",
        vid: int = 0x045E,
        pid: int = 0x0B13,
        native_hid: bool = False,
        cursor_visible: bool = False,
    ) -> None:
        self.tmp = tmp
        self.user32 = _SendInputCapture(cursor_visible=cursor_visible)
        self.now = 100.0
        self.reading = Reading(connected=True, kind=kind, name=name)
        self.device = Device(
            index=0,
            kind=kind,
            name=name,
            transport=transport,
            vid=vid,
            pid=pid,
            native_hid=native_hid,
        )
        self.store = BindingStore(tmp / "bindings.json")
        self.config_store = ConfigStore(tmp / "config.json")
        self.daemon = Daemon(
            Hub(),
            store=self.store,
            config_store=self.config_store,
        )
        self.daemon.devices = [self.device]
        self.daemon.index = 0
        self.daemon._selected_device_id = self.device.device_id
        self.daemon.manager = SimpleNamespace(
            read=lambda _dev: self.reading,
            feedback_reader=lambda _dev: None,
            clear_feedback=lambda _dev: None,
            scan=lambda **_kw: [self.device],
            close=lambda: None,
        )
        self.daemon._refresh_game_status = lambda _now: {
            "game_running": True,
            "game_pid": 4321,
            "foreground": self.user32.foreground_ok,
            "uipi_blocked": False,
        }
        self._patches = [
            mock.patch.object(sink_mod, "USER32", self.user32),
            mock.patch.object(daemon_mod, "USER32", self.user32),
            mock.patch.object(sink_mod, "is_game_foreground", side_effect=lambda: self.user32.foreground_ok),
            mock.patch.object(daemon_mod, "time", SimpleNamespace(monotonic=lambda: self.now, time=time.time, sleep=time.sleep)),
            mock.patch.object(sink_mod.time, "monotonic", side_effect=lambda: self.now),
        ]

    def __enter__(self) -> _Harness:
        for p in self._patches:
            p.start()
        # 测试隔离：pacer 的前台校验会读取模块级 _game_hwnd_cache。Daemon 构造时
        # 可能把真实系统窗口句柄写入该缓存（尤其在跑过 EXE 探活后），而本夹具的
        # USER32.GetForegroundWindow 返回替身句柄 12345，二者不一致会让 pacer
        # 误判「游戏不在前台」而完全不发送鼠标移动。每个用例从干净的缓存开始。
        sink_mod._game_hwnd_cache = 0
        return self

    def __exit__(self, *_exc) -> None:
        self.daemon.sink.stop_look_pacer()
        for p in reversed(self._patches):
            p.stop()
        sink_mod._game_hwnd_cache = 0

    def step(
        self,
        *,
        pressed: frozenset[Button] = frozenset(),
        rt: float = 0.0,
        lt: float = 0.0,
        lx: float = 0.0,
        ly: float = 0.0,
        rx: float = 0.0,
        ry: float = 0.0,
        connected: bool = True,
        dt: float = 1 / 120,
    ) -> None:
        self.now += dt
        self.reading = Reading(
            connected=connected,
            kind=self.device.kind,
            name=self.device.name,
            pressed=pressed,
            left_x=lx,
            left_y=ly,
            right_x=rx,
            right_y=ry,
            left_trigger=lt,
            right_trigger=rt,
        )
        self.daemon.step(dt)

    def advance_idle(self, frames: int = 12, dt: float = 1 / 120) -> None:
        for _ in range(frames):
            self.step(dt=dt)


class XboxChatRegressionTests(unittest.TestCase):
    """All 32 required SendInput-verified scenarios + input trace & XInput parsing checks."""

    def test_01_xbox_single_a_tap_sends_only_f_and_space_no_enter_no_left_click(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, _Harness(Path(tmp)) as h:
            h.step(pressed=frozenset({Button.SOUTH}))
            h.advance_idle(12)
            self.assertIn(VK["F"], h.user32.key_downs())
            self.assertIn(VK["SPACE"], h.user32.key_downs())
            self.assertIn(VK["F"], h.user32.key_ups())
            self.assertIn(VK["SPACE"], h.user32.key_ups())
            self.assertFalse(h.user32.has_enter())
            self.assertEqual(h.user32.mouse_left_downs(), 0)

    def test_02_xbox_long_hold_a_holds_f_and_space_cleanly_no_enter_no_click(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, _Harness(Path(tmp)) as h:
            for _ in range(60):  # 500 ms hold
                h.step(pressed=frozenset({Button.SOUTH}))
            self.assertEqual(h.user32.key_downs().count(VK["F"]), 1)
            self.assertEqual(h.user32.key_downs().count(VK["SPACE"]), 1)
            self.assertEqual(h.user32.mouse_left_downs(), 0)
            self.assertFalse(h.user32.has_enter())
            h.advance_idle(10)
            self.assertIn(VK["F"], h.user32.key_ups())
            self.assertIn(VK["SPACE"], h.user32.key_ups())
            self.assertEqual(h.user32.mouse_left_downs(), 0)

    def test_03_xbox_rapid_a_taps_never_emit_enter_or_left_click(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, _Harness(Path(tmp)) as h:
            for _ in range(6):
                h.step(pressed=frozenset({Button.SOUTH}))
                h.step(pressed=frozenset())
                h.step(pressed=frozenset())
            h.advance_idle(20)
            self.assertEqual(h.user32.key_downs().count(VK["F"]), 6)
            self.assertEqual(h.user32.key_downs().count(VK["SPACE"]), 6)
            self.assertEqual(h.user32.mouse_left_downs(), 0)
            self.assertFalse(h.user32.has_enter())

    def test_04_cursor_hidden_a_press_sends_only_f_and_space(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, _Harness(Path(tmp), cursor_visible=False) as h:
            h.step(pressed=frozenset({Button.SOUTH}))
            h.advance_idle(12)
            self.assertIn(VK["F"], h.user32.key_downs())
            self.assertIn(VK["SPACE"], h.user32.key_downs())
            self.assertEqual(h.user32.mouse_left_downs(), 0)
            self.assertFalse(h.user32.has_enter())

    def test_05_cursor_visible_normal_exploration_a_does_not_bypass_suppression(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, _Harness(Path(tmp), cursor_visible=True) as h:
            # Default strict mode: cursor_visible=True in normal gameplay MUST NOT emit mouse_left!
            self.assertFalse(h.daemon.engine.config.allow_cursor_visible_a_click)
            h.step(pressed=frozenset({Button.SOUTH}), ly=0.8)
            h.advance_idle(12)
            self.assertIn(VK["F"], h.user32.key_downs())
            self.assertIn(VK["SPACE"], h.user32.key_downs())
            self.assertEqual(h.user32.mouse_left_downs(), 0)
            self.assertFalse(h.user32.has_enter())

            # Even when opt-in allow_cursor_visible_a_click=True, moving stick still blocks HUD click!
            h.daemon.update_config({"allow_cursor_visible_a_click": True})
            h.user32.clear()
            h.step(pressed=frozenset({Button.SOUTH}), ly=0.8)
            h.advance_idle(12)
            self.assertEqual(h.user32.mouse_left_downs(), 0)
            self.assertFalse(h.user32.has_enter())

    def test_06_rt_alone_sends_mouse_left_only_no_enter_no_f_space(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, _Harness(Path(tmp)) as h:
            h.step(rt=0.85)
            h.step(rt=0.85)
            for _ in range(12):  # pass trigger_min_hold (80ms)
                h.step(rt=0.0)
            self.assertEqual(h.user32.mouse_left_downs(), 1)
            self.assertEqual(h.user32.mouse_left_ups(), 1)
            self.assertFalse(h.user32.has_enter())
            self.assertNotIn(VK["F"], h.user32.key_downs())
            self.assertNotIn(VK["SPACE"], h.user32.key_downs())

    def test_07_rt_long_hold_chopping_with_analog_jitter_never_double_clicks_or_enters(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, _Harness(Path(tmp), cursor_visible=True) as h:
            # Pull RT and jitter between 0.25..0.95 (inside hysteresis window above 0.20 release)
            for level in [0.6, 0.30, 0.25, 0.80, 0.22, 0.90, 0.32, 0.85] * 5:
                h.step(rt=level)
            self.assertEqual(h.user32.mouse_left_downs(), 1)
            self.assertEqual(h.user32.mouse_left_ups(), 0)
            self.assertFalse(h.user32.has_enter())
            for _ in range(15):
                h.step(rt=0.0)
            self.assertEqual(h.user32.mouse_left_ups(), 1)

    def test_08_hold_rt_then_press_a_keeps_tool_held_no_extra_click_no_enter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, _Harness(Path(tmp), cursor_visible=True) as h:
            h.step(rt=0.9)
            h.step(rt=0.9)
            self.assertEqual(h.user32.mouse_left_downs(), 1)
            h.step(pressed=frozenset({Button.SOUTH}), rt=0.9)
            h.step(pressed=frozenset({Button.SOUTH}), rt=0.9)
            h.step(rt=0.9)
            # Still exactly 1 mouse_left down (tool hold uninterrupted), F+Space fired, zero Enter
            self.assertEqual(h.user32.mouse_left_downs(), 1)
            self.assertEqual(h.user32.mouse_left_ups(), 0)
            self.assertIn(VK["F"], h.user32.key_downs())
            self.assertIn(VK["SPACE"], h.user32.key_downs())
            self.assertFalse(h.user32.has_enter())

    def test_09_press_a_then_rt_no_extra_click_and_rt_holds_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, _Harness(Path(tmp), cursor_visible=True) as h:
            h.step(pressed=frozenset({Button.SOUTH}))
            h.step(pressed=frozenset({Button.SOUTH}), rt=0.85)  # ~8ms later, within 60ms window
            h.step(rt=0.85)
            self.assertEqual(h.user32.mouse_left_downs(), 1)
            self.assertEqual(h.user32.mouse_left_ups(), 0)
            self.assertFalse(h.user32.has_enter())

    def test_10_a_and_rt_same_frame_no_duplicate_click_no_enter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, _Harness(Path(tmp), cursor_visible=True) as h:
            h.step(pressed=frozenset({Button.SOUTH}), rt=0.9)
            h.step(pressed=frozenset({Button.SOUTH}), rt=0.9)
            self.assertEqual(h.user32.mouse_left_downs(), 1)
            self.assertIn(VK["F"], h.user32.key_downs())
            self.assertIn(VK["SPACE"], h.user32.key_downs())
            self.assertFalse(h.user32.has_enter())

    def test_11_a_and_rt_released_in_both_orders_clean_ups_no_rebound_click(self) -> None:
        # Order 1: release A first, then RT
        with tempfile.TemporaryDirectory() as tmp, _Harness(Path(tmp), cursor_visible=True) as h:
            for _ in range(12):
                h.step(pressed=frozenset({Button.SOUTH}), rt=0.9)
            h.step(rt=0.9)  # A released while RT still held
            self.assertIn(VK["F"], h.user32.key_ups())
            self.assertIn(VK["SPACE"], h.user32.key_ups())
            self.assertEqual(h.user32.mouse_left_ups(), 0)
            h.advance_idle(15)
            self.assertEqual(h.user32.mouse_left_downs(), 1)
            self.assertEqual(h.user32.mouse_left_ups(), 1)
            self.assertFalse(h.user32.has_enter())

        # Order 2: release RT first, then A
        with tempfile.TemporaryDirectory() as tmp, _Harness(Path(tmp), cursor_visible=True) as h:
            for _ in range(12):
                h.step(pressed=frozenset({Button.SOUTH}), rt=0.9)
            for _ in range(12):
                h.step(pressed=frozenset({Button.SOUTH}), rt=0.0)
            self.assertEqual(h.user32.mouse_left_ups(), 1)
            h.advance_idle(15)
            self.assertEqual(h.user32.mouse_left_downs(), 1)
            self.assertIn(VK["F"], h.user32.key_ups())
            self.assertIn(VK["SPACE"], h.user32.key_ups())
            self.assertFalse(h.user32.has_enter())

    def test_12_lb_plus_y_opens_chat_with_clean_enter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, _Harness(Path(tmp)) as h:
            h.step(pressed=frozenset({Button.L1}))
            h.step(pressed=frozenset({Button.L1, Button.NORTH}))
            h.advance_idle(15)
            self.assertIn(VK["ENTER"], h.user32.key_downs())
            self.assertIn(VK["ENTER"], h.user32.key_ups())
            self.assertNotIn(VK["LALT"], h.user32.key_downs())

    def test_13_lb_plus_a_triggers_sow_seed_key_2_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, _Harness(Path(tmp), cursor_visible=True) as h:
            h.step(pressed=frozenset({Button.L1}))
            h.step(pressed=frozenset({Button.L1, Button.SOUTH}))
            h.advance_idle(15)
            self.assertIn(VK["2"], h.user32.key_downs())
            self.assertNotIn(VK["F"], h.user32.key_downs())
            self.assertNotIn(VK["SPACE"], h.user32.key_downs())
            self.assertNotIn(VK["ENTER"], h.user32.key_downs())
            self.assertEqual(h.user32.mouse_left_downs(), 0)

    def test_14_rebind_chat_to_another_chord_stops_old_and_triggers_new(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, _Harness(Path(tmp)) as h:
            h.daemon.update_bindings({"chat": "r1+back"})
            # Old LB+Y must NOT emit Enter
            h.step(pressed=frozenset({Button.L1}))
            h.step(pressed=frozenset({Button.L1, Button.NORTH}))
            h.advance_idle(15)
            self.assertFalse(h.user32.has_enter())

            # A must NOT emit Enter
            h.step(pressed=frozenset({Button.SOUTH}))
            h.advance_idle(12)
            self.assertFalse(h.user32.has_enter())

            # New RB+View MUST emit Enter
            h.step(pressed=frozenset({Button.R1}))
            h.step(pressed=frozenset({Button.R1, Button.BACK}))
            h.advance_idle(15)
            self.assertIn(VK["ENTER"], h.user32.key_downs())

    def test_15_clear_chat_binding_never_emits_enter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, _Harness(Path(tmp), cursor_visible=True) as h:
            h.daemon.update_bindings({"chat": ""})
            h.step(pressed=frozenset({Button.L1, Button.NORTH}))
            h.advance_idle(12)
            h.step(pressed=frozenset({Button.SOUTH}))
            h.advance_idle(12)
            self.assertFalse(h.user32.has_enter())
            self.assertEqual(h.user32.mouse_left_downs(), 0)

    def test_16_clear_confirm_click_binding_a_sends_only_f_and_space_even_when_suppress_off(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, _Harness(Path(tmp), cursor_visible=True) as h:
            h.daemon.update_bindings({"confirm_click": ""})
            h.daemon.update_config({"suppress_click_while_tool": False, "allow_cursor_visible_a_click": True})
            h.step(pressed=frozenset({Button.SOUTH}))
            h.advance_idle(15)
            self.assertIn(VK["F"], h.user32.key_downs())
            self.assertIn(VK["SPACE"], h.user32.key_downs())
            self.assertEqual(h.user32.mouse_left_downs(), 0)
            self.assertFalse(h.user32.has_enter())

    def test_17_r3_mouse_mode_a_sends_pure_mouse_left_blocks_f_space_wasd(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, _Harness(Path(tmp)) as h:
            h.step(pressed=frozenset({Button.R3}))
            h.step()
            self.assertTrue(h.daemon._mouse_mode)
            h.user32.clear()

            h.step(pressed=frozenset({Button.SOUTH}), ly=1.0)
            h.advance_idle(12)
            self.assertEqual(h.user32.mouse_left_downs(), 1)
            self.assertEqual(h.user32.mouse_left_ups(), 1)
            self.assertNotIn(VK["F"], h.user32.key_downs())
            self.assertNotIn(VK["SPACE"], h.user32.key_downs())
            self.assertNotIn(VK["W"], h.user32.key_downs())
            self.assertFalse(h.user32.has_enter())

    def test_18_exit_mouse_mode_restores_a_jump_and_releases_alt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, _Harness(Path(tmp), cursor_visible=True) as h:
            h.step(pressed=frozenset({Button.R3}))
            h.step()
            self.assertTrue(h.daemon._mouse_mode)
            h.step(pressed=frozenset({Button.R3}))
            h.step()
            self.assertFalse(h.daemon._mouse_mode)
            self.assertNotIn(VK["LALT"], h.daemon.sink._keys)

            h.user32.clear()
            h.step(pressed=frozenset({Button.SOUTH}))
            h.advance_idle(12)
            self.assertIn(VK["F"], h.user32.key_downs())
            self.assertIn(VK["SPACE"], h.user32.key_downs())
            self.assertEqual(h.user32.mouse_left_downs(), 0)
            self.assertFalse(h.user32.has_enter())

    def test_19_dialog_menu_a_confirms_with_mouse_left_no_enter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, _Harness(Path(tmp), cursor_visible=True) as h:
            h.daemon.update_config({"menu_navigation": True})
            frame = MenuFrame((0, 0, 1920, 1080), (640, 360), MenuLayout("dialog", (((500, 200),),)), h.now)
            h.daemon.menu_capture.latest = frame
            with mock.patch.object(daemon_mod, "foreground_game_client", return_value=(0, 0, 1920, 1080)):
                h.step()  # arm menu
                h.user32.clear()
                frame = MenuFrame((0, 0, 1920, 1080), (640, 360), MenuLayout("dialog", (((500, 200),),)), h.now + 0.01)
                h.daemon.menu_capture.latest = frame
                h.step(pressed=frozenset({Button.SOUTH}))
                h.advance_idle(12)
            self.assertGreaterEqual(h.user32.mouse_left_downs(), 1)
            self.assertNotIn(VK["F"], h.user32.key_downs())
            self.assertNotIn(VK["SPACE"], h.user32.key_downs())
            self.assertFalse(h.user32.has_enter())

    def test_20_bag_menu_a_confirms_with_mouse_left_no_enter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, _Harness(Path(tmp), cursor_visible=True) as h:
            h.daemon.update_config({"menu_navigation": True})
            layout = MenuLayout("bag", (((200, 200), (260, 200)),))
            h.daemon.menu_capture.latest = MenuFrame((0, 0, 1920, 1080), (640, 360), layout, h.now)
            h.daemon.menu_capture.bag_seen = h.daemon.menu_capture.latest
            with mock.patch.object(daemon_mod, "foreground_game_client", return_value=(0, 0, 1920, 1080)):
                h.step()  # arm menu
                h.user32.clear()
                h.daemon.menu_capture.latest = MenuFrame((0, 0, 1920, 1080), (640, 360), layout, h.now + 0.01)
                h.daemon.menu_capture.bag_seen = h.daemon.menu_capture.latest
                h.step(pressed=frozenset({Button.SOUTH}))
                h.advance_idle(12)
            self.assertGreaterEqual(h.user32.mouse_left_downs(), 1)
            self.assertFalse(h.user32.has_enter())

    def test_21_build_mode_a_sends_f_and_space_no_hud_click_no_enter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, _Harness(Path(tmp), cursor_visible=True) as h:
            h.daemon._build_mode = True
            # Even with opt-in cursor click enabled, build mode must NOT click HUD on A!
            h.daemon.update_config({"allow_cursor_visible_a_click": True})
            h.step(pressed=frozenset({Button.SOUTH}))
            h.advance_idle(12)
            self.assertIn(VK["F"], h.user32.key_downs())
            self.assertIn(VK["SPACE"], h.user32.key_downs())
            self.assertEqual(h.user32.mouse_left_downs(), 0)
            self.assertFalse(h.user32.has_enter())

    def test_22_hold_a_across_foreground_switch_releases_and_does_not_replay_pending_click(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, _Harness(Path(tmp)) as h:
            # Part 1: Hold A (SOUTH) across foreground loss -> releases F & Space cleanly
            h.step(pressed=frozenset({Button.SOUTH}))
            self.assertIn(VK["F"], h.user32.key_downs())
            self.assertIn(VK["SPACE"], h.user32.key_downs())
            h.user32.foreground_ok = False
            h.step(pressed=frozenset({Button.SOUTH}))
            self.assertIn(VK["F"], h.user32.key_ups())
            self.assertIn(VK["SPACE"], h.user32.key_ups())

            # Part 2: Pending confirm_click (within 60ms delay window) cleared on foreground loss
            h.user32.foreground_ok = True
            h.step()
            h.daemon.update_bindings({"confirm_click": "back"})
            h.step(pressed=frozenset({Button.BACK}))
            self.assertTrue(h.daemon.click_suppressor.pending)
            h.user32.foreground_ok = False
            h.step()
            self.assertFalse(h.daemon.click_suppressor.pending)

            # Return to foreground 1s later with no buttons pressed -> MUST NOT replay stale click!
            h.user32.clear()
            h.now += 1.0
            h.user32.foreground_ok = True
            h.advance_idle(10)
            self.assertEqual(h.user32.mouse_left_downs(), 0)
            self.assertFalse(h.user32.has_enter())

    def test_23_hold_a_then_f8_pause_and_resume_does_not_replay_stale_hold(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, _Harness(Path(tmp)) as h:
            h.step(pressed=frozenset({Button.SOUTH}))
            self.assertIn(VK["F"], h.user32.key_downs())
            # F8 pause
            h.daemon.set_enabled(False)
            self.assertIn(VK["F"], h.user32.key_ups())
            self.assertIn(VK["SPACE"], h.user32.key_ups())

            # Resume while A is STILL physically held -> must stay suppressed until released!
            h.user32.clear()
            h.daemon.set_enabled(True)
            h.step(pressed=frozenset({Button.SOUTH}))
            self.assertEqual(h.user32.key_downs(), [])
            self.assertEqual(h.user32.mouse_left_downs(), 0)
            self.assertFalse(h.user32.has_enter())

            # Release then press A fresh -> works cleanly
            h.step()
            h.step(pressed=frozenset({Button.SOUTH}))
            self.assertIn(VK["F"], h.user32.key_downs())
            self.assertIn(VK["SPACE"], h.user32.key_downs())
            self.assertFalse(h.user32.has_enter())

    def test_24_hold_a_across_disconnect_and_reconnect_invalidates_stale_press(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, _Harness(Path(tmp)) as h:
            h.step(pressed=frozenset({Button.SOUTH}))
            self.assertIn(VK["F"], h.user32.key_downs())

            # Disconnect past DISCONNECT_GRACE_FRAMES
            for _ in range(DISCONNECT_GRACE_FRAMES + 2):
                h.step(connected=False)
            self.assertIn(VK["F"], h.user32.key_ups())

            # Reconnect while A still held -> ignored until released!
            h.user32.clear()
            h.step(pressed=frozenset({Button.SOUTH}), connected=True)
            self.assertEqual(h.user32.key_downs(), [])
            self.assertEqual(h.user32.mouse_left_downs(), 0)
            self.assertFalse(h.user32.has_enter())

    def test_25_key_capture_recording_end_never_replays_old_input(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, _Harness(Path(tmp)) as h:
            h.daemon.set_capture(True)
            h.step(pressed=frozenset({Button.L1, Button.NORTH, Button.SOUTH}))
            self.assertEqual(h.user32.events, [])

            # End capture while keys still physically held -> zero SendInput replay!
            h.daemon.set_capture(False)
            h.step(pressed=frozenset({Button.L1, Button.NORTH, Button.SOUTH}))
            self.assertEqual(h.user32.events, [])
            self.assertFalse(h.user32.has_enter())

    def test_26_legacy_bindings_migration_backs_up_and_preserves_chat_and_custom_bindings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "bindings.json"
            legacy = {
                "schema": 1,
                "bindings": {
                    "close_ui": "east",
                    "phone": "east",
                    "chat": "r1+start",  # custom chat binding
                    "interact": "south",
                },
                "touchpad_swipes": {"up": "map", "down": "camera", "left": "lomi_trace", "right": "memo"},
            }
            raw_bytes = json.dumps(legacy).encode("utf-8")
            path.write_bytes(raw_bytes)

            store = BindingStore(path)
            backup = root / f"bindings.before-v{BINDINGS_SCHEMA_VERSION}.json"
            self.assertTrue(backup.is_file())
            self.assertEqual(backup.read_bytes(), raw_bytes)
            # Custom chat binding preserved, v4 B-key migration applied cleanly
            self.assertEqual(store.bindings["chat"], "r1+start")
            self.assertEqual(store.bindings["close_ui"], "east")
            self.assertEqual(store.bindings["context_exit"], "east")
            self.assertEqual(store.bindings["phone"], "")

    def test_27_pending_enter_job_never_leaks_across_focus_loss_rebind_or_timeout(self) -> None:
        # Case A: Rebind / clear chat while Enter is waiting for Alt pre-delay
        with tempfile.TemporaryDirectory() as tmp, _Harness(Path(tmp)) as h:
            h.step(pressed=frozenset({Button.R3}))  # enter mouse mode -> LALT down
            h.step()
            self.assertIn(VK["LALT"], h.daemon.sink._keys)

            # Trigger LB+Y chat -> schedules _pending_enter_job waiting 55ms after LALT up
            h.step(pressed=frozenset({Button.L1}))
            h.step(pressed=frozenset({Button.L1, Button.NORTH}))
            self.assertIsNotNone(h.daemon.sink._pending_enter_job)

            # User unbinds chat before 55ms expires -> pending Enter MUST be cancelled!
            h.daemon.update_bindings({"chat": ""})
            self.assertIsNone(h.daemon.sink._pending_enter_job)
            h.user32.clear()
            h.advance_idle(30)
            self.assertFalse(h.user32.has_enter())

        # Case B: Pending Enter discarded on foreground loss
        with tempfile.TemporaryDirectory() as tmp, _Harness(Path(tmp)) as h:
            h.step(pressed=frozenset({Button.R3}))
            h.step()
            h.step(pressed=frozenset({Button.L1}))
            h.step(pressed=frozenset({Button.L1, Button.NORTH}))
            self.assertIsNotNone(h.daemon.sink._pending_enter_job)
            h.user32.foreground_ok = False
            h.step()
            self.assertIsNone(h.daemon.sink._pending_enter_job)
            h.user32.clear()
            h.user32.foreground_ok = True
            h.advance_idle(30)
            self.assertFalse(h.user32.has_enter())

        # Case C: Pending Enter expires after ENTER_PENDING_MAX_AGE_SECONDS if LALT stuck
        with tempfile.TemporaryDirectory() as tmp, _Harness(Path(tmp)) as h:
            h.daemon.sink._keys.add(VK["LALT"])
            h.daemon.sink._schedule_enter_pulse((VK["ENTER"],), h.now, alt_requested=True)
            self.assertIsNotNone(h.daemon.sink._pending_enter_job)
            h.daemon.sink._advance_pending_enter(h.now + 0.60)
            self.assertIsNone(h.daemon.sink._pending_enter_job)

    def test_28_multi_instance_mutex_blocks_duplicate_daemon_mapping(self) -> None:
        mutex_name = f"Local\\PetitPad.TestMutex.{int(time.time() * 1000)}"
        lock1 = MappingInstanceLock(mutex_name)
        lock2 = MappingInstanceLock(mutex_name)
        try:
            self.assertTrue(lock1.acquire())
            if sys.platform == "win32":
                self.assertFalse(lock2.acquire())
                self.assertTrue(lock2.already_running)
        finally:
            lock2.release()
            lock1.release()

        # Verify __main__.main() refuses to start a second Daemon when mutex is held!
        started: list[bool] = []
        old_argv = sys.argv
        try:
            fake_lock = SimpleNamespace(acquire=lambda: False, release=lambda: None, already_running=True)
            with mock.patch.object(app_main, "MappingInstanceLock", return_value=fake_lock), \
                    mock.patch.object(app_main, "_probe_petitpad", return_value=False), \
                    mock.patch.object(app_main, "_port_in_use", return_value=False), \
                    mock.patch.object(app_main, "_find_running_petitpad_port", return_value=None), \
                    mock.patch.object(app_main, "_open_app_window"), \
                    mock.patch.object(app_main, "Daemon") as daemon_cls:
                daemon_cls.return_value.run = lambda: started.append(True)
                sys.argv = ["gamepad", "--no-ui"]
                app_main.main()
            self.assertEqual(started, [])
        finally:
            sys.argv = old_argv

    def test_29_vibration_on_and_off_produce_identical_sendinput_for_a_key(self) -> None:
        results = []
        for haptics_enabled in (True, False):
            with tempfile.TemporaryDirectory() as tmp, _Harness(Path(tmp), cursor_visible=True) as h:
                svc = FeedbackService(Presets(Path(tmp) / "fb"))
                svc.store.update({"enabled": haptics_enabled, "mode": "controller"})
                h.daemon.feedback = svc
                h.step(pressed=frozenset({Button.SOUTH}))
                h.advance_idle(12)
                results.append((
                    h.user32.key_downs(),
                    h.user32.key_ups(),
                    h.user32.mouse_left_downs(),
                    h.user32.has_enter(),
                ))
        self.assertEqual(results[0], results[1])
        self.assertEqual(results[0][2], 0)
        self.assertFalse(results[0][3])

    def test_30_right_stick_500hz_look_pacer_does_not_corrupt_a_key_sendinput(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, _Harness(Path(tmp), cursor_visible=True) as h:
            h.daemon.sink.start_look_pacer()
            try:
                for i in range(12):
                    pressed = frozenset({Button.SOUTH}) if i == 3 else frozenset()
                    h.step(pressed=pressed, rx=0.75, ry=-0.25)
                    time.sleep(0.004)
                h.advance_idle(10)
            finally:
                h.daemon.sink.stop_look_pacer()

            self.assertGreater(h.user32.mouse_moves(), 0)
            self.assertIn(VK["F"], h.user32.key_downs())
            self.assertIn(VK["SPACE"], h.user32.key_downs())
            self.assertEqual(h.user32.mouse_left_downs(), 0)
            self.assertFalse(h.user32.has_enter())

    def test_31_dualsense_cross_and_switch_buttons_have_no_regression(self) -> None:
        # DualSense × (SOUTH)
        with tempfile.TemporaryDirectory() as tmp, _Harness(
            Path(tmp),
            kind=Kind.PLAYSTATION,
            name="DualSense Wireless Controller",
            transport="hid-usb",
            vid=0x054C,
            pid=0x0CE6,
            native_hid=True,
            cursor_visible=True,
        ) as h:
            h.step(pressed=frozenset({Button.SOUTH}))
            h.advance_idle(12)
            self.assertIn(VK["F"], h.user32.key_downs())
            self.assertIn(VK["SPACE"], h.user32.key_downs())
            self.assertEqual(h.user32.mouse_left_downs(), 0)
            self.assertFalse(h.user32.has_enter())

        # Switch Pro with nintendo_confirm_east=True (East A swaps to SOUTH)
        with tempfile.TemporaryDirectory() as tmp, _Harness(
            Path(tmp),
            kind=Kind.SWITCH,
            name="Nintendo Switch Pro Controller",
            transport="hid-usb",
            vid=0x057E,
            pid=0x2009,
            native_hid=True,
            cursor_visible=True,
        ) as h:
            h.daemon.update_config({"nintendo_confirm_east": True})
            h.step(pressed=frozenset({Button.EAST}))
            h.advance_idle(12)
            self.assertIn(VK["F"], h.user32.key_downs())
            self.assertIn(VK["SPACE"], h.user32.key_downs())
            self.assertEqual(h.user32.mouse_left_downs(), 0)
            self.assertFalse(h.user32.has_enter())

    def test_32_custom_independent_confirm_click_key_still_works(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, _Harness(Path(tmp), cursor_visible=False) as h:
            # Rebind confirm_click to its own dedicated button (back/View), separate from A
            h.daemon.update_bindings({"confirm_click": "back"})
            h.step(pressed=frozenset({Button.BACK}))
            # Advance past CLICK_SUPPRESS_WINDOW (60ms = ~8 frames at 120Hz)
            h.advance_idle(18)
            self.assertEqual(h.user32.mouse_left_downs(), 1)
            self.assertEqual(h.user32.mouse_left_ups(), 1)
            self.assertFalse(h.user32.has_enter())

    @mock.patch("gamepad.daemon.other_petitpad_count", new=lambda: 0)
    def test_33_input_trace_opt_in_default_off_and_privacy_safe_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, _Harness(Path(tmp), cursor_visible=True) as h:
            # Default OFF: zero entries recorded
            self.assertFalse(h.daemon.input_tracer.enabled)
            h.step(pressed=frozenset({Button.SOUTH}))
            self.assertEqual(h.daemon.input_trace_snapshot()["entries"], [])

            # Turn ON: records structured A-press & LB+Y chat without leaking paths/serials
            h.daemon.set_input_trace(enabled=True)
            h.step(pressed=frozenset())
            h.step(pressed=frozenset({Button.SOUTH}))
            h.advance_idle(8)
            snap_a = h.daemon.input_trace_snapshot()
            self.assertEqual(snap_a["stats"]["enter_events"], 0)
            self.assertEqual(snap_a["stats"]["mouse_left_tap_events"], 0)
            self.assertGreaterEqual(snap_a["stats"]["confirm_suppressed"], 1)
            self.assertIn("FILTER confirm_click=suppressed_by_interact", snap_a["reportText"])
            self.assertIn("ENTER false | MOUSE_LEFT false", snap_a["reportText"])
            self.assertIn("C. 追踪期间 PetitPad 仅发送了正常的 F/Space", snap_a["verdict"])

            # Now trigger LB+Y chat: Enter event detected cleanly
            h.step(pressed=frozenset({Button.L1}))
            h.step(pressed=frozenset({Button.L1, Button.NORTH}))
            h.advance_idle(10)
            snap_chat = h.daemon.input_trace_snapshot()
            self.assertGreaterEqual(snap_chat["stats"]["enter_events"], 1)
            self.assertIn("A. 追踪期间 PetitPad 实际生成或排队了 Enter 事件", snap_chat["verdict"])

            # Clear works cleanly
            cleared = h.daemon.set_input_trace(clear=True)
            self.assertEqual(cleared["entries"], [])

    def test_34_xinput_raw_button_bitmask_parses_a_and_rt_accurately(self) -> None:
        backend = XInputBackend()

        class _FakeDll:
            def XInputGetState(self, _idx, state_ptr):  # noqa: N802
                st = ctypes.cast(state_ptr, ctypes.POINTER(XINPUT_STATE)).contents
                st.dwPacketNumber = 7
                st.Gamepad = XINPUT_GAMEPAD(wButtons=0x1000, bLeftTrigger=0, bRightTrigger=204)
                return 0

        backend.dll = _FakeDll()
        backend.available = True
        r = backend.read(0)
        self.assertTrue(r.connected)
        self.assertEqual(r.pressed, frozenset({Button.SOUTH}))
        self.assertAlmostEqual(r.right_trigger, 204 / 255.0, places=3)
        self.assertEqual(r.left_trigger, 0.0)


if __name__ == "__main__":
    unittest.main()
