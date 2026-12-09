"""PetitPad 单元测试：全功能键位与组合键解析、DualSense 触控板双模、原生 HID、多协议发现与本地服务。"""
from __future__ import annotations

import ctypes
import http.client
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gamepad import __version__  # noqa: E402
from gamepad.bindings import (  # noqa: E402
    ACTION_CATALOG,
    ACTIONS_BY_ID,
    BindingSaveError,
    BindingStore,
    BindingValidationError,
    ChordResolver,
    DEFAULT_BINDINGS,
    normalize_chord,
)
from gamepad.daemon import Daemon, Hub  # noqa: E402
from gamepad.devices import GamepadManager, discover, pair_slots  # noqa: E402
from gamepad.engine import Engine, EngineConfig, apply_deadzone  # noqa: E402
from gamepad.haptic_config import HapticStore  # noqa: E402
from gamepad.haptics import (  # noqa: E402
    OUTPUT_BT_REPORT_ID,
    OUTPUT_USB_REPORT_ID,
    TRIGGER_BLOCK_OFFSET_LEFT,
    TRIGGER_BLOCK_OFFSET_RIGHT,
    TRIGGER_OFF,
    TRIGGER_VIBRATION,
    build_bt_report,
    build_trigger_off,
    build_trigger_vibration,
    build_usb_report,
)
from gamepad.hid_native import (  # noqa: E402
    ERROR_IO_PENDING,
    ERROR_OPERATION_ABORTED,
    NativeHidReader,
    WAIT_OBJECT_0,
    WAIT_TIMEOUT,
    _configure_hid,
    _configure_kernel32,
    parse_dualshock4_report,
    parse_dualsense_report,
    parse_hid_report,
    parse_switch_pro_report,
    supports_native_hid,
)
from gamepad.model import Button, Device, Kind, Reading  # noqa: E402
from gamepad.profiles import PROFILES, classify, classify_detail, profile_for  # noqa: E402
from gamepad.sink import InputSink  # noqa: E402
from gamepad.touchpad import TouchpadProcessor  # noqa: E402
from gamepad.ui import MAX_REQUEST_BYTES, safe_json_for_script, serve  # noqa: E402


class ProfileTests(unittest.TestCase):
    def test_face_labels_follow_vendor(self):
        self.assertEqual(profile_for(Kind.XBOX).face_labels(), ["A", "B", "X", "Y"])
        self.assertEqual(profile_for(Kind.PLAYSTATION).face_labels(), ["×", "○", "□", "△"])
        self.assertEqual(profile_for(Kind.SWITCH).face_labels(), ["B", "A", "Y", "X"])
        self.assertEqual(profile_for(Kind.GENERIC).face_labels(), ["A", "B", "X", "Y"])

    def test_shoulder_and_trigger_naming(self):
        self.assertEqual(profile_for(Kind.XBOX).glyph(Button.L2).label, "LT")
        self.assertEqual(profile_for(Kind.PLAYSTATION).glyph(Button.L2).label, "L2")
        self.assertEqual(profile_for(Kind.SWITCH).glyph(Button.R2).label, "ZR")
        self.assertEqual(profile_for(Kind.SWITCH).glyph(Button.START).label, "+")

    def test_all_four_profiles_exist(self):
        self.assertEqual(set(PROFILES), {Kind.XBOX, Kind.PLAYSTATION, Kind.SWITCH, Kind.GENERIC})

    def test_classify_vendor_ids(self):
        self.assertEqual(classify(0x054C, 0x0CE6, "")[0], Kind.PLAYSTATION)
        self.assertEqual(classify(0x054C, 0x05C4, "")[1], "DualShock 4 无线控制器")
        self.assertEqual(classify(0x057E, 0x2009, "")[0], Kind.SWITCH)
        self.assertEqual(classify(0x057E, 0x2007, "")[1], "Joy-Con (R)")
        self.assertEqual(classify(0x045E, 0x0B13, "Xbox Wireless Controller")[0], Kind.XBOX)

    def test_classify_third_party_and_domestic_group_under_xbox(self):
        for vid, pid, raw_name, expected_brand in (
            (0x2DC8, 0x0000, "8BitDo Pro 2", "八位堂 8BitDo"),
            (0x0000, 0x0000, "BETOP 北通手柄", "北通 BETOP"),
            (0x0000, 0x0000, "Flydigi Direwolf 4", "飞智 Flydigi"),
            (0x0000, 0x0000, "Flydigi 飞智 八爪鱼", "飞智 Flydigi"),
            (0x3537, 0x0001, "GameSir Cyclone 2", "盖世小鸡 GameSir"),
            (0x352D, 0x0001, "BIGBIG WON Rainbow 2", "墨将 BIGBIG WON"),
            (0x31E3, 0x0001, "GuliKit KK3 Max", "谷粒 GuliKit"),
        ):
            kind, name, vendor, domestic = classify_detail(vid, pid, raw_name)
            self.assertEqual(kind, Kind.XBOX)
            self.assertEqual(name, raw_name)
            self.assertEqual(vendor, expected_brand)
            self.assertTrue(domestic)

        self.assertEqual(classify(0x0000, 0x0000, "Nintendo Switch Pro Controller")[0], Kind.SWITCH)
        self.assertEqual(classify(0x054C, 0x0CE6, "DualSense Wireless Controller")[0], Kind.PLAYSTATION)


class NativeHidParserTests(unittest.TestCase):
    def test_supports_native_hid_table(self):
        self.assertTrue(supports_native_hid(0x054C, 0x0CE6))
        self.assertTrue(supports_native_hid(0x054C, 0x09CC))
        self.assertTrue(supports_native_hid(0x057E, 0x2009))
        self.assertFalse(supports_native_hid(0x045E, 0x0B13))

    def test_dualsense_usb_report_with_touchpad_and_click(self):
        pkt = bytearray(64)
        pkt[0] = 0x01
        pkt[1] = 255
        pkt[2] = 0
        pkt[3] = 128
        pkt[4] = 128
        pkt[5] = 204
        pkt[6] = 51
        pkt[8] = 0x20 | 0x06
        pkt[9] = 0x01 | 0x20
        pkt[10] = 0x01 | 0x02  # PS + Touchpad click
        # Touchpad finger 0 active (bit7=0, id=5), x=960 (~0.5), y=540 (~0.5)
        x_raw, y_raw = 960, 540
        pkt[33] = 0x05
        pkt[34] = x_raw & 0xFF
        pkt[35] = ((x_raw >> 8) & 0x0F) | ((y_raw & 0x0F) << 4)
        pkt[36] = (y_raw >> 4) & 0xFF
        pkt[37] = 0x80  # finger 1 untouched
        pkt[53] = 0x08
        res = parse_dualsense_report(bytes(pkt))
        self.assertIsNotNone(res)
        reading, battery = res
        self.assertEqual(reading.kind, Kind.PLAYSTATION)
        self.assertIn(Button.SOUTH, reading.pressed)
        self.assertIn(Button.TOUCHPAD, reading.pressed)
        self.assertTrue(reading.touch_active)
        self.assertEqual(reading.touch_id, 5)
        self.assertAlmostEqual(reading.touch_x, 0.5, places=2)
        self.assertAlmostEqual(reading.touch_y, 0.5, places=2)
        self.assertFalse(reading.touch2_active)
        self.assertEqual(battery, 85)

    def test_dualsense_bluetooth_report_with_touchpad(self):
        pkt = bytearray(78)
        pkt[0] = 0x31
        pkt[2] = 0
        pkt[3] = 255
        pkt[4] = 128
        pkt[5] = 128
        pkt[6] = 255
        pkt[7] = 0
        pkt[9] = 0x80 | 0x00
        pkt[10] = 0x02
        pkt[11] = 0x02  # Touchpad click
        x_raw, y_raw = 1919, 0
        pkt[34] = 0x09  # active finger 0, id 9
        pkt[35] = x_raw & 0xFF
        pkt[36] = ((x_raw >> 8) & 0x0F) | ((y_raw & 0x0F) << 4)
        pkt[37] = (y_raw >> 4) & 0xFF
        pkt[54] = 0x06
        res = parse_hid_report(0x054C, 0x0CE6, bytes(pkt))
        self.assertIsNotNone(res)
        reading, battery = res
        self.assertIn(Button.NORTH, reading.pressed)
        self.assertIn(Button.TOUCHPAD, reading.pressed)
        self.assertTrue(reading.touch_active)
        self.assertAlmostEqual(reading.touch_x, 1.0, places=2)
        self.assertAlmostEqual(reading.touch_y, 0.0, places=2)
        self.assertEqual(battery, 65)

    def test_dualshock4_usb_report_parsing(self):
        pkt = bytearray(64)
        pkt[0] = 0x01
        pkt[1] = 128
        pkt[2] = 128
        pkt[3] = 255
        pkt[4] = 0
        pkt[5] = 0x40 | 0x02
        pkt[6] = 0x10
        pkt[7] = 0x02  # touchpad click
        pkt[8] = 128
        pkt[9] = 255
        res = parse_dualshock4_report(bytes(pkt))
        self.assertIsNotNone(res)
        reading, _ = res
        self.assertIn(Button.EAST, reading.pressed)
        self.assertIn(Button.TOUCHPAD, reading.pressed)

    def test_switch_pro_full_0x30_and_simple_0x3f_parsing(self):
        pkt30 = bytearray(49)
        pkt30[0] = 0x30
        pkt30[2] = 0x60
        pkt30[3] = 0x08 | 0x80
        pkt30[4] = 0x02 | 0x10
        pkt30[5] = 0x02 | 0x40
        pkt30[6], pkt30[7], pkt30[8] = 0x00, 0x08, 0x80
        pkt30[9], pkt30[10], pkt30[11] = 0x00, 0x08, 0x80
        res30 = parse_switch_pro_report(bytes(pkt30))
        self.assertIsNotNone(res30)
        reading, battery = res30
        self.assertEqual(reading.kind, Kind.SWITCH)
        self.assertIn(Button.EAST, reading.pressed)
        self.assertEqual(battery, 75)

        pkt3f = bytearray(12)
        pkt3f[0] = 0x3F
        pkt3f[1] = 0x01 | 0x10
        pkt3f[3] = 0x04
        pkt3f[4:6] = (65535).to_bytes(2, "little")
        pkt3f[6:8] = (32768).to_bytes(2, "little")
        pkt3f[8:10] = (32768).to_bytes(2, "little")
        pkt3f[10:12] = (32768).to_bytes(2, "little")
        res3f = parse_hid_report(0x057E, 0x2009, bytes(pkt3f))
        self.assertIsNotNone(res3f)
        self.assertIn(Button.SOUTH, res3f[0].pressed)


class BindingsAndChordTests(unittest.TestCase):
    def test_all_petit_planet_actions_have_defaults(self):
        # 20 个游戏动作 + 滚轮上/下 + 5 个菜单光标/确认扩展动作
        self.assertEqual(len(ACTION_CATALOG), 27)
        for spec in ACTION_CATALOG:
            self.assertTrue(DEFAULT_BINDINGS[spec.id])
        # 按用户决定，确认点击绑回 A
        self.assertEqual(DEFAULT_BINDINGS["confirm_click"], "south")

    def test_chord_suppresses_plain_key_and_modifier_solo_tap(self):
        resolver = ChordResolver()
        # 1) 单按十字键上 -> 地图 (map, tap)，绝不触发导航
        f1b = resolver.step(frozenset({Button.DPAD_UP}), DEFAULT_BINDINGS)
        self.assertIn("map", f1b.tapped_actions)
        self.assertNotIn("nav_up", f1b.held_actions)
        resolver.step(frozenset(), DEFAULT_BINDINGS)

        # 2) 按住 Back，再按十字键上 -> 仅触发光标上 (nav_up)，绝不触发 map
        resolver.step(frozenset({Button.BACK}), DEFAULT_BINDINGS)
        f3 = resolver.step(frozenset({Button.BACK, Button.DPAD_UP}), DEFAULT_BINDINGS)
        self.assertIn("nav_up", f3.held_actions)
        self.assertNotIn("map", f3.tapped_actions)

        # 3) 先松开 Back、十字键上仍按着 -> 组合期间用过修饰键，松开不误触单键 map
        f4 = resolver.step(frozenset({Button.DPAD_UP}), DEFAULT_BINDINGS)
        self.assertNotIn("map", f4.tapped_actions)
        f5 = resolver.step(frozenset(), DEFAULT_BINDINGS)
        self.assertEqual(f5.tapped_actions, frozenset())

        # 4) RB/R1 + 十字键上/左 -> 滚轮上；单按 RB 不再触发任何单键功能
        fw = resolver.step(frozenset({Button.R1, Button.DPAD_LEFT}), DEFAULT_BINDINGS)
        self.assertIn("wheel_up", fw.held_actions)
        f6 = resolver.step(frozenset(), DEFAULT_BINDINGS)
        self.assertNotIn("sprint", f6.tapped_actions)

        # 5) LB/L1 单按 -> 冲刺；按住 LB + 十字键上 -> 星湾
        r2 = ChordResolver()
        r2.step(frozenset({Button.L1}), DEFAULT_BINDINGS)
        f7 = r2.step(frozenset({Button.L1, Button.DPAD_UP}), DEFAULT_BINDINGS)
        self.assertIn("starbay", f7.tapped_actions)
        r3 = ChordResolver()
        r3.step(frozenset({Button.L1}), DEFAULT_BINDINGS)
        f8 = r3.step(frozenset(), DEFAULT_BINDINGS)
        self.assertIn("sprint", f8.tapped_actions)

        # 6) Back 单按 -> 快速收起工具
        r4 = ChordResolver()
        r4.step(frozenset({Button.BACK}), DEFAULT_BINDINGS)
        f9 = r4.step(frozenset(), DEFAULT_BINDINGS)
        self.assertIn("stow_tool", f9.tapped_actions)

    def test_binding_store_persists_resolves_conflicts_and_resets(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bindings.json"
            store = BindingStore(path=path)
            self.assertEqual(normalize_chord("L1 + DPAD_UP"), "l1+dpad_up")
            # 把 starbay 改成 r1+dpad_up（wheel_up 的一个别名），应自动解除整个 wheel_up 并落盘
            store.update({"starbay": "r1+dpad_up"}, {"up": "guidebook"})
            self.assertEqual(store.bindings["starbay"], "r1+dpad_up")
            self.assertEqual(store.bindings["wheel_up"], "")
            self.assertEqual(store.touchpad_swipes["up"], "guidebook")

            reloaded = BindingStore(path=path)
            self.assertEqual(reloaded.bindings["starbay"], "r1+dpad_up")
            self.assertEqual(reloaded.touchpad_swipes["up"], "guidebook")

            reloaded.reset()
            self.assertEqual(reloaded.bindings["starbay"], "l1+dpad_up")
            self.assertEqual(reloaded.bindings["wheel_up"], "r1+dpad_up|r1+dpad_left")

    def test_binding_store_tolerates_corrupt_json_encoding_and_bad_nested_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            # 1) 非对象根 JSON（数组）不阻断启动
            p_arr = Path(tmp) / "arr.json"
            p_arr.write_text("[1, 2, 3]", encoding="utf-8")
            s_arr = BindingStore(path=p_arr)
            self.assertEqual(s_arr.bindings, DEFAULT_BINDINGS)

            # 2) 非法 UTF-8 编码不阻断启动
            p_bad_utf8 = Path(tmp) / "bad_utf8.json"
            p_bad_utf8.write_bytes(b"\xff\xfe\xfd")
            s_utf8 = BindingStore(path=p_bad_utf8)
            self.assertEqual(s_utf8.bindings, DEFAULT_BINDINGS)

            # 3) 嵌套值类型错误会被忽略而不崩溃
            p_nested = Path(tmp) / "nested.json"
            p_nested.write_text(
                json.dumps({
                    "bindings": {"map": 123, "bag": ["west"], "camera": "dpad_up"},
                    "touchpad_swipes": {"up": 999, "down": "map"},
                }),
                encoding="utf-8",
            )
            s_nested = BindingStore(path=p_nested)
            self.assertEqual(s_nested.bindings["map"], DEFAULT_BINDINGS["map"])
            self.assertEqual(s_nested.bindings["bag"], DEFAULT_BINDINGS["bag"])
            self.assertEqual(s_nested.bindings["camera"], "dpad_up")
            self.assertEqual(s_nested.touchpad_swipes["up"], "map")
            self.assertEqual(s_nested.touchpad_swipes["down"], "map")

    def test_binding_store_save_failure_preserves_old_mapping_on_update_and_reset(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bindings.json"
            store = BindingStore(path=path)
            store.update({"starbay": "r1+dpad_left"})
            before_bindings = dict(store.bindings)
            before_swipes = dict(store.touchpad_swipes)

            with mock.patch("gamepad.bindings.os.replace", side_effect=PermissionError("disk locked")):
                with self.assertRaises(BindingSaveError):
                    store.update({"starbay": "r1+dpad_right"}, {"up": "guidebook"})
            self.assertEqual(store.bindings, before_bindings)
            self.assertEqual(store.touchpad_swipes, before_swipes)
            # 确认临时文件已被清理
            self.assertEqual(list(Path(tmp).glob("*.tmp")), [])

            with mock.patch("gamepad.bindings.os.replace", side_effect=PermissionError("disk locked")):
                with self.assertRaises(BindingSaveError):
                    store.reset()
            self.assertEqual(store.bindings, before_bindings)
            self.assertEqual(store.touchpad_swipes, before_swipes)

    def test_hold_action_cannot_become_release_tap_and_incompatible_binding_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bindings.json"
            store = BindingStore(path=path)
            # interact 默认绑定 south（hold），试图把 south 用作组合键修饰键应被拒绝并保持旧映射
            before = dict(store.bindings)
            with self.assertRaises(BindingValidationError) as ctx:
                store.update({"starbay": "south+dpad_up"})
            self.assertIn("south", str(ctx.exception))
            self.assertEqual(store.bindings, before)

            # 历史已保存的不兼容文件在加载时应自动清理冲突组合键，保留按住操作
            legacy = dict(DEFAULT_BINDINGS)
            legacy["starbay"] = "south+dpad_up"
            path.write_text(json.dumps({"bindings": legacy}), encoding="utf-8")
            loaded = BindingStore(path=path)
            self.assertEqual(loaded.bindings["interact"], "south")
            self.assertEqual(loaded.bindings["starbay"], "")

        # 即便直接向 ChordResolver 传入未校验的映射，按住动作也绝不会变成松手点按
        resolver = ChordResolver()
        raw_bindings = dict(DEFAULT_BINDINGS)
        raw_bindings["starbay"] = "south+dpad_up"
        f_down = resolver.step(frozenset({Button.SOUTH}), raw_bindings)
        self.assertIn("interact", f_down.held_actions)
        self.assertNotIn("interact", f_down.tapped_actions)
        f_up = resolver.step(frozenset(), raw_bindings)
        self.assertNotIn("interact", f_up.tapped_actions)
        self.assertNotIn("interact", f_up.held_actions)


class TouchpadTests(unittest.TestCase):
    def test_four_way_ghost_of_tsushima_swipes(self):
        tp = TouchpadProcessor()
        self.assertEqual(tp.mode, "gesture")
        # 上滑 (y: 0.7 -> 0.4) -> 触发一次 up，持续上滑不重复连发
        tp.step(Reading(connected=True, touch_active=True, touch_x=0.5, touch_y=0.7, touch_id=1), now=1.0)
        ev = tp.step(Reading(connected=True, touch_active=True, touch_x=0.5, touch_y=0.4, touch_id=1), now=1.05)
        self.assertEqual(ev.swipe, "up")
        ev2 = tp.step(Reading(connected=True, touch_active=True, touch_x=0.5, touch_y=0.2, touch_id=1), now=1.10)
        self.assertEqual(ev2.swipe, "")
        tp.step(Reading(connected=True, touch_active=False), now=1.15)

        # 左滑 (x: 0.7 -> 0.35) -> 触发 left
        tp.step(Reading(connected=True, touch_active=True, touch_x=0.7, touch_y=0.5, touch_id=2), now=1.2)
        ev3 = tp.step(Reading(connected=True, touch_active=True, touch_x=0.35, touch_y=0.5, touch_id=2), now=1.25)
        self.assertEqual(ev3.swipe, "left")

    def test_click_toggles_mouse_mode_and_split_left_right_taps(self):
        tp = TouchpadProcessor()
        # 物理按下触控板 -> 切入鼠标模式
        ev = tp.step(Reading(connected=True, pressed=frozenset({Button.TOUCHPAD})), now=2.0)
        self.assertEqual(ev.mode, "mouse")
        self.assertTrue(ev.mode_changed)
        tp.step(Reading(connected=True), now=2.05)

        # 单指滑动 -> 输出鼠标位移，抬手时不误判成轻点
        tp.step(Reading(connected=True, touch_active=True, touch_x=0.3, touch_y=0.5, touch_id=10), now=2.1)
        move_ev = tp.step(Reading(connected=True, touch_active=True, touch_x=0.45, touch_y=0.55, touch_id=10), now=2.15)
        self.assertGreater(move_ev.mouse_dx, 50.0)
        self.assertGreater(move_ev.mouse_dy, 10.0)
        lift_after_drag = tp.step(Reading(connected=True, touch_active=False), now=2.2)
        self.assertFalse(lift_after_drag.mouse_left_tap)
        self.assertFalse(lift_after_drag.mouse_right_tap)

        # 轻点左半触控板 (x=0.25) -> 鼠标左键点击
        tp.step(Reading(connected=True, touch_active=True, touch_x=0.25, touch_y=0.5, touch_id=11), now=2.5)
        tap_l = tp.step(Reading(connected=True, touch_active=False), now=2.58)
        self.assertTrue(tap_l.mouse_left_tap)
        self.assertFalse(tap_l.mouse_right_tap)

        # 轻点右半触控板 (x=0.78) -> 鼠标右键点击
        tp.step(Reading(connected=True, touch_active=True, touch_x=0.78, touch_y=0.5, touch_id=12), now=2.7)
        tap_r = tp.step(Reading(connected=True, touch_active=False), now=2.78)
        self.assertTrue(tap_r.mouse_right_tap)
        self.assertFalse(tap_r.mouse_left_tap)

        # 再次物理按下触控板 -> 切回快捷手势模式
        back = tp.step(Reading(connected=True, pressed=frozenset({Button.TOUCHPAD})), now=3.0)
        self.assertEqual(back.mode, "gesture")
        self.assertTrue(back.mode_changed)


class EngineTests(unittest.TestCase):
    def test_deadzone_stretches_to_edge(self):
        self.assertEqual(apply_deadzone(0.1, 0.18), 0.0)
        self.assertAlmostEqual(apply_deadzone(1.0, 0.18), 1.0)
        self.assertLess(apply_deadzone(0.5, 0.18), 0.5)
        self.assertAlmostEqual(apply_deadzone(-1.0, 0.18), -1.0)

    def test_edges_are_reported_once(self):
        engine = Engine()
        first = engine.step(Reading(connected=True, pressed=frozenset({Button.SOUTH})))
        self.assertEqual(first.just_pressed, frozenset({Button.SOUTH}))
        second = engine.step(Reading(connected=True, pressed=frozenset({Button.SOUTH})))
        self.assertEqual(second.just_pressed, frozenset())
        third = engine.step(Reading(connected=True))
        self.assertEqual(third.just_released, frozenset({Button.SOUTH}))

    def test_trigger_becomes_button_and_stick_sprint(self):
        command = Engine().step(Reading(connected=True, left_trigger=0.8, left_y=0.95))
        self.assertIn(Button.L2, command.pressed)
        self.assertTrue(command.sprint)

    def test_disconnect_releases_everything(self):
        engine = Engine()
        engine.step(Reading(connected=True, pressed=frozenset({Button.NORTH})))
        command = engine.step(Reading(connected=False))
        self.assertEqual(command.just_released, frozenset({Button.NORTH}))

    def test_config_sensitivity_invert_and_nintendo_confirm_swap(self):
        cfg = EngineConfig(look_sensitivity=1.5, invert_y=True, nintendo_confirm_east=True)
        engine = Engine(config=cfg)
        cmd = engine.step(
            Reading(connected=True, kind=Kind.SWITCH, pressed=frozenset({Button.EAST}), right_y=1.0)
        )
        self.assertIn(Button.SOUTH, cmd.pressed)
        self.assertNotIn(Button.EAST, cmd.pressed)
        self.assertAlmostEqual(cmd.look_y, -1.5, places=2)

    def test_sink_non_blocking_tap_pulse_releases_after_window(self):
        sink = InputSink()
        sent_events: list[tuple[str, int | str, bool]] = []
        sink._key = lambda vk, down: sent_events.append(("key", vk, down))
        sink._mouse_button = lambda which, down: sent_events.append(("mouse", which, down))
        sink._move = lambda dx, dy: None

        sink.apply_actions(
            move_x=0, move_y=0, look_x=0, look_y=0,
            held_actions=frozenset({"tool_wheel"}),
            tapped_actions=frozenset({"sprint"}),
            allow_any_window=True, now=10.0,
        )
        # Tab 按住，鼠标右键点按脉冲按下
        self.assertIn(("key", 0x09, True), sent_events)
        self.assertIn(("mouse", "right", True), sent_events)

        # 60ms 后点按脉冲自动释放，按住键松开后也释放
        sink.apply_actions(
            move_x=0, move_y=0, look_x=0, look_y=0,
            held_actions=frozenset(),
            tapped_actions=frozenset(),
            allow_any_window=True, now=10.06,
        )
        self.assertIn(("mouse", "right", False), sent_events)
        self.assertIn(("key", 0x09, False), sent_events)


class DeviceTests(unittest.TestCase):
    def test_sony_and_nintendo_pads_are_paired_first(self):
        pads = [
            {"vid": 0x045E, "pid": 0x0B12, "product": "Xbox Controller"},
            {"vid": 0x054C, "pid": 0x0CE6, "product": "DualSense"},
        ]
        pairs = pair_slots([0, 1], pads)
        self.assertEqual(pairs[0]["vid"], 0x045E)
        self.assertEqual(pairs[1]["vid"], 0x054C)

    def test_unmatched_slots_get_best_effort_pairing(self):
        pairs = pair_slots([2], [{"vid": 0x054C, "pid": 0x0CE6, "product": "Wireless Controller"}])
        self.assertEqual(pairs[2]["vid"], 0x054C)

    def test_no_slots_and_no_hid_means_no_devices(self):
        class EmptyBackend:
            def state(self, index):
                return None

        self.assertEqual(discover(EmptyBackend(), hid_pads=[]), [])

    def test_native_hid_dualsense_and_switch_discovered_without_xinput(self):
        class EmptyBackend:
            def state(self, index):
                return None

        pads = [
            {"vid": 0x054C, "pid": 0x0CE6, "product": "Wireless Controller", "path": r"\\?\hid#ds5"},
            {"vid": 0x057E, "pid": 0x2009, "product": "Pro Controller", "path": r"\\?\hid#pro"},
        ]
        devices = discover(EmptyBackend(), hid_pads=pads)
        self.assertEqual(len(devices), 2)
        self.assertEqual(devices[0].kind, Kind.PLAYSTATION)
        self.assertTrue(devices[0].native_hid)
        self.assertEqual(devices[1].kind, Kind.SWITCH)
        self.assertTrue(devices[1].native_hid)

    def test_two_identical_native_hid_pads_both_discovered_with_stable_ids(self):
        class EmptyBackend:
            def state(self, index):
                return None

        pads = [
            {"vid": 0x054C, "pid": 0x0CE6, "product": "DualSense", "path": r"\\?\hid#vid_054c&pid_0ce6#devA"},
            {"vid": 0x054C, "pid": 0x0CE6, "product": "DualSense", "path": r"\\?\hid#vid_054c&pid_0ce6#devB"},
        ]
        devices = discover(EmptyBackend(), hid_pads=pads)
        self.assertEqual(len(devices), 2)
        self.assertNotEqual(devices[0].device_id, devices[1].device_id)

        # 第一只拔出后，第二只的 device_id 保持不变
        after = discover(EmptyBackend(), hid_pads=[pads[1]])
        self.assertEqual(len(after), 1)
        self.assertEqual(after[0].device_id, devices[1].device_id)

        # 确认相同 serial 的重复接口条目会被去重为 1 只
        dup_serial = [
            {"vid": 0x054C, "pid": 0x0CE6, "product": "DualSense", "serial": "ABC123", "path": r"\\?\hid#a"},
            {"vid": 0x054C, "pid": 0x0CE6, "product": "DualSense", "serial": "abc123", "path": r"\\?\hid#b"},
        ]
        deduped = discover(EmptyBackend(), hid_pads=dup_serial)
        self.assertEqual(len(deduped), 1)

    def test_native_hid_open_failure_does_not_fallback_to_xinput_slot(self):
        class FakeXInput:
            def __init__(self):
                self.read_called = False

            def state(self, index):
                return None

            def battery(self, index):
                return 90

            def read(self, index, *, device=None):
                self.read_called = True
                return Reading(connected=True, name="Wrong XInput", pressed=frozenset({Button.SOUTH}))

        xinput = FakeXInput()
        mgr = GamepadManager(xinput=xinput)
        dev = Device(
            index=0,
            kind=Kind.PLAYSTATION,
            name="DualSense",
            vid=0x054C,
            pid=0x0CE6,
            transport="hid",
            path=r"\\?\hid#unopenable",
            native_hid=True,
        )
        reading = mgr.read(dev)
        self.assertFalse(reading.connected)
        self.assertFalse(dev.connected)
        self.assertFalse(xinput.read_called)


class NativeHidAsyncIoTests(unittest.TestCase):
    def test_win32_abi_signatures_declared(self):
        class DummyFn:
            argtypes = None
            restype = None

        class DummyK32:
            def __init__(self):
                for name in (
                    "CreateFileW", "CreateEventW", "ResetEvent", "ReadFile", "WriteFile",
                    "WaitForSingleObject", "GetOverlappedResult", "CancelIoEx", "CloseHandle",
                ):
                    setattr(self, name, DummyFn())

        class DummyHid:
            def __init__(self):
                self.HidD_GetFeature = DummyFn()

        k32 = _configure_kernel32(DummyK32())
        hid = _configure_hid(DummyHid())
        self.assertEqual(len(k32.CreateFileW.argtypes), 7)
        self.assertEqual(len(k32.ReadFile.argtypes), 5)
        self.assertEqual(len(k32.WriteFile.argtypes), 5)
        self.assertEqual(len(k32.GetOverlappedResult.argtypes), 4)
        self.assertEqual(len(k32.CancelIoEx.argtypes), 2)
        self.assertEqual(len(k32.CloseHandle.argtypes), 1)
        self.assertEqual(len(hid.HidD_GetFeature.argtypes), 3)

    def test_write_raw_checks_overlapped_failure_and_waits_after_cancel(self):
        events: list[str] = []
        last_err = [0]

        class FakeK32:
            def __init__(self, *, wait_result: int, overlapped_result: int):
                self.wait_result = wait_result
                self.overlapped_result = overlapped_result

            def CreateEventW(self, *_args):
                events.append("CreateEventW")
                return 0x200

            def WriteFile(self, *_args):
                events.append("WriteFile")
                last_err[0] = ERROR_IO_PENDING
                return 0

            def WaitForSingleObject(self, *_args):
                events.append("WaitForSingleObject")
                return self.wait_result

            def CancelIoEx(self, *_args):
                events.append("CancelIoEx")
                return 1

            def GetOverlappedResult(self, _h, _ov, _n, b_wait):
                events.append(f"GetOverlappedResult:{bool(b_wait)}")
                return self.overlapped_result

            def CloseHandle(self, h):
                events.append(f"CloseHandle:{h}")
                return 1

        # 1) 异步写入 Wait 成功但 GetOverlappedResult 返回失败 -> 必须返回 False
        k32_fail = FakeK32(wait_result=WAIT_OBJECT_0, overlapped_result=0)
        reader1 = NativeHidReader("fake", 0x054C, 0x0CE6, "DS5", kernel32=k32_fail, get_last_error=lambda: last_err[0])
        self.assertFalse(reader1._write_raw(0x100, b"\x02\x03"))
        self.assertIn("GetOverlappedResult:False", events)

        # 2) 异步写入超时 -> CancelIoEx 后必须阻塞等待 GetOverlappedResult(True) 再 CloseHandle(event)
        events.clear()
        k32_timeout = FakeK32(wait_result=WAIT_TIMEOUT, overlapped_result=0)
        reader2 = NativeHidReader("fake", 0x054C, 0x0CE6, "DS5", kernel32=k32_timeout, get_last_error=lambda: last_err[0])
        self.assertFalse(reader2._write_raw(0x100, b"\x02\x03"))
        self.assertLess(events.index("CancelIoEx"), events.index("GetOverlappedResult:True"))
        self.assertLess(events.index("GetOverlappedResult:True"), events.index("CloseHandle:512"))

    def test_read_loop_waits_for_cancel_completion_and_close_waits_for_active_io(self):
        trace: list[str] = []
        last_err = [0]
        read_entered = threading.Event()
        release_cancel_wait = threading.Event()
        read_calls = [0]

        class FakeK32:
            def CreateFileW(self, *_args):
                return 0x100

            def CreateEventW(self, *_args):
                return 0x200

            def ResetEvent(self, *_args):
                return 1

            def ReadFile(self, *_args):
                read_calls[0] += 1
                trace.append(f"ReadFile:{read_calls[0]}")
                last_err[0] = ERROR_IO_PENDING
                return 0

            def WaitForSingleObject(self, *_args):
                trace.append(f"Wait:{read_calls[0]}")
                if read_calls[0] == 1:
                    return WAIT_TIMEOUT
                read_entered.set()
                release_cancel_wait.wait(timeout=2.0)
                return WAIT_TIMEOUT

            def CancelIoEx(self, _h, ov_ptr):
                trace.append("CancelIoEx:all" if ov_ptr is None else f"CancelIoEx:{read_calls[0]}")
                if ov_ptr is None:
                    release_cancel_wait.set()
                return 1

            def GetOverlappedResult(self, _h, _ov, _n, b_wait):
                trace.append(f"GetOverlappedResult:{read_calls[0]}:{bool(b_wait)}")
                last_err[0] = ERROR_OPERATION_ABORTED
                return 0

            def CloseHandle(self, h):
                trace.append(f"CloseHandle:{h}")
                return 1

        class FakeHid:
            def HidD_GetFeature(self, *_args):
                return 1

        reader = NativeHidReader(
            r"\\?\hid#mock", 0x054C, 0x0CE6, "DS5",
            kernel32=FakeK32(), hid=FakeHid(), get_last_error=lambda: last_err[0],
        )
        self.assertTrue(reader.start())
        self.assertTrue(read_entered.wait(timeout=2.0))
        reader.close()

        # 第一次读超时必须先 CancelIoEx -> GetOverlappedResult(True) 才发起第二次 ReadFile
        self.assertLess(trace.index("CancelIoEx:1"), trace.index("GetOverlappedResult:1:True"))
        self.assertLess(trace.index("GetOverlappedResult:1:True"), trace.index("ReadFile:2"))
        # 关闭句柄 (0x100=256) 必须在第二次读的 GetOverlappedResult(True) 完成后发生
        self.assertLess(trace.index("GetOverlappedResult:2:True"), trace.index("CloseHandle:256"))


class DaemonAndApiTests(unittest.TestCase):
    def test_ui_server_supports_custom_bindings_capture_and_touchpad_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = BindingStore(path=Path(tmp) / "bindings.json")
            hub = Hub()
            daemon = Daemon(hub=hub, fps=60, store=store)
            server = serve(hub, port=0)
            port = server.server_address[1]
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=3) as resp:
                    body = resp.read().decode("utf-8")
                self.assertIn("window.__BOOT__=", body)
                self.assertNotIn("<!--BOOT-->", body)

                def _post(endpoint: str, data: dict) -> dict:
                    req = urllib.request.Request(
                        f"http://127.0.0.1:{port}{endpoint}",
                        data=json.dumps(data).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urllib.request.urlopen(req, timeout=3) as resp:
                        return json.loads(resp.read().decode("utf-8"))

                self.assertFalse(_post("/api/toggle", {"enabled": False})["enabled"])
                self.assertFalse(daemon.enabled)
                cfg_res = _post("/api/config", {"touchpad_sensitivity": 1.4, "auto_alt_mouse_mode": True})
                self.assertEqual(cfg_res["config"]["touchpad_sensitivity"], 1.4)
                self.assertTrue(daemon.engine.config.auto_alt_mouse_mode)

                bind_res = _post("/api/bindings", {"bindings": {"starbay": "r1+dpad_left"}, "touchpad_swipes": {"up": "starbay"}})
                self.assertEqual(bind_res["bindings"]["starbay"], "r1+dpad_left")
                self.assertEqual(bind_res["touchpad_swipes"]["up"], "starbay")

                self.assertEqual(_post("/api/touchpad/mode", {"mode": "mouse"})["mode"], "mouse")
                self.assertTrue(_post("/api/capture", {"active": True})["capture_active"])
                self.assertFalse(_post("/api/capture", {"active": False})["capture_active"])

                rst = _post("/api/bindings/reset", {})
                self.assertEqual(rst["bindings"]["starbay"], "l1+dpad_up")
                self.assertIn("devices", _post("/api/rescan", {}))
                self.assertIn("ok", _post("/api/rumble", {"strength": 0.3}))
                self.assertFalse(hub.stop_event.is_set())
                self.assertTrue(_post("/api/shutdown", {})["ok"])
                self.assertTrue(hub.stop_event.wait(timeout=2.0))
            finally:
                server.shutdown()
                server.server_close()

    def test_ui_server_enforces_host_origin_content_type_size_and_safe_boot_script(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = BindingStore(path=Path(tmp) / "bindings.json")
            hub = Hub()
            daemon = Daemon(hub=hub, fps=60, store=store)
            hub.publish(game_title='</script><script>alert(1)</script>\u2028')
            server = serve(hub, port=0)
            port = server.server_address[1]
            try:
                def _raw_req(method: str, path: str, *, headers: dict | None = None, body: bytes = b"") -> tuple[int, str]:
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
                    try:
                        conn.putrequest(method, path, skip_host=True)
                        hdrs = dict(headers or {})
                        if "Host" not in hdrs:
                            hdrs["Host"] = f"127.0.0.1:{port}"
                        for k, v in hdrs.items():
                            conn.putheader(k, v)
                        if body or method == "POST":
                            if "Content-Length" not in hdrs:
                                conn.putheader("Content-Length", str(len(body)))
                        conn.endheaders()
                        if body:
                            conn.send(body)
                        resp = conn.getresponse()
                        return resp.status, resp.read().decode("utf-8", errors="replace")
                    finally:
                        conn.close()

                # 1) 非预期 Host 拒绝 (GET & POST)
                st, _ = _raw_req("GET", "/api/state", headers={"Host": "evil.example:8765"})
                self.assertEqual(st, 403)
                st, _ = _raw_req(
                    "POST", "/api/toggle",
                    headers={"Host": "evil.example", "Content-Type": "application/json"},
                    body=b'{"enabled":false}',
                )
                self.assertEqual(st, 403)
                self.assertTrue(daemon.enabled)

                # 2) 跨来源 Origin / Referer / Sec-Fetch-Site 拒绝
                for bad_hdrs in (
                    {"Origin": "http://evil.example", "Content-Type": "application/json"},
                    {"Origin": "null", "Content-Type": "application/json"},
                    {"Referer": "https://evil.example/csrf", "Content-Type": "application/json"},
                    {"Sec-Fetch-Site": "cross-site", "Content-Type": "application/json"},
                ):
                    st, _ = _raw_req("POST", "/api/toggle", headers=bad_hdrs, body=b'{"enabled":false}')
                    self.assertEqual(st, 403)
                self.assertTrue(daemon.enabled)

                # 3) 合法同源 Origin + Sec-Fetch-Site 放行
                st, body = _raw_req(
                    "POST", "/api/toggle",
                    headers={
                        "Origin": f"http://127.0.0.1:{port}",
                        "Sec-Fetch-Site": "same-origin",
                        "Content-Type": "application/json; charset=utf-8",
                    },
                    body=b'{"enabled":false}',
                )
                self.assertEqual(st, 200)
                self.assertFalse(json.loads(body)["enabled"])

                # 4) 非 JSON Content-Type 拒绝 (415)
                st, _ = _raw_req("POST", "/api/toggle", headers={"Content-Type": "text/plain"}, body=b'{"enabled":true}')
                self.assertEqual(st, 415)

                # 5) 超大请求体拒绝 (413) & 非对象/非法 JSON 拒绝 (400)
                st, _ = _raw_req(
                    "POST", "/api/config",
                    headers={"Content-Type": "application/json"},
                    body=b"{" + b" " * (MAX_REQUEST_BYTES + 16) + b"}",
                )
                self.assertEqual(st, 413)
                st, _ = _raw_req("POST", "/api/config", headers={"Content-Type": "application/json"}, body=b"[1,2]")
                self.assertEqual(st, 400)
                st, _ = _raw_req("POST", "/api/config", headers={"Content-Type": "application/json"}, body=b"{bad")
                self.assertEqual(st, 400)

                # 6) 首页初始状态安全序列化，不能闭合 <script> 标签
                st, html = _raw_req("GET", "/")
                self.assertEqual(st, 200)
                self.assertNotIn("</script><script>alert(1)</script>", html)
                self.assertIn(r"\u003c/script\u003e\u003cscript\u003ealert(1)\u003c/script\u003e", html)
                self.assertIn(r"\u2028", safe_json_for_script("\u2028"))

                # 7) 不兼容改键通过 HTTP API 返回 400 和可见错误原因
                st, err_body = _raw_req(
                    "POST", "/api/bindings",
                    headers={"Content-Type": "application/json"},
                    body=json.dumps({"bindings": {"starbay": "south+dpad_up"}}).encode("utf-8"),
                )
                self.assertEqual(st, 400)
                err_data = json.loads(err_body)
                self.assertFalse(err_data["ok"])
                self.assertIn("south", err_data["error"])
            finally:
                server.shutdown()
                server.server_close()

    def test_rejected_post_drains_body_without_reset(self):
        """回归：提前拒绝必须排空请求体，否则 Windows RST 会让客户端读不到响应。

        曾偶发 ConnectionAbortedError(WinError 10053)，命中 403/413/415/400
        等所有「未读 body 就回包」的路径。这里连续压测这些路径，确保稳定。
        """
        hub = Hub()
        server = serve(hub, port=0)
        port = server.server_address[1]
        cases = (
            ({"Host": "evil.example", "Content-Type": "application/json"}, b'{"enabled":true}', 403),
            ({"Content-Type": "text/plain"}, b'{"enabled":true}', 415),
            ({"Content-Type": "application/json"}, b"[1,2]", 400),
            ({"Content-Type": "application/json"}, b"{" + b" " * (MAX_REQUEST_BYTES + 16) + b"}", 413),
        )
        try:
            for _ in range(16):
                for headers, body, expected in cases:
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
                    try:
                        conn.putrequest("POST", "/api/toggle", skip_host=True)
                        hdrs = dict(headers)
                        hdrs.setdefault("Host", f"127.0.0.1:{port}")
                        for key, value in hdrs.items():
                            conn.putheader(key, value)
                        conn.putheader("Content-Length", str(len(body)))
                        conn.endheaders()
                        if body:
                            conn.send(body)
                        resp = conn.getresponse()
                        self.assertEqual(resp.status, expected)
                        resp.read()
                    finally:
                        conn.close()
        finally:
            server.shutdown()
            server.server_close()

    def test_daemon_serializes_step_with_pause_capture_switch_and_stop_release(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = BindingStore(path=Path(tmp) / "bindings.json")
            hub = Hub()
            daemon = Daemon(hub=hub, fps=60, store=store)
            daemon.engine.config.target_any_window = True

            sent: list[tuple[str, object]] = []
            daemon.sink._key = lambda vk, down: sent.append(("key", (vk, down)))
            daemon.sink._mouse_button = lambda which, down: sent.append(("mouse", (which, down)))
            daemon.sink._move = lambda dx, dy: None

            dev1 = Device(index=0, kind=Kind.PLAYSTATION, name="DS5-A", vid=0x054C, pid=0x0CE6, path=r"\\?\hid#a", native_hid=True)
            dev2 = Device(index=1, kind=Kind.PLAYSTATION, name="DS5-B", vid=0x054C, pid=0x0CE6, path=r"\\?\hid#b", native_hid=True)
            daemon.devices = [dev1, dev2]
            daemon._selected_device_id = dev1.device_id

            in_read = threading.Event()
            allow_read_finish = threading.Event()

            def _blocking_read(_dev):
                in_read.set()
                allow_read_finish.wait(timeout=2.0)
                return Reading(connected=True, kind=Kind.PLAYSTATION, pressed=frozenset({Button.SOUTH}))

            daemon.manager.read = _blocking_read

            # 1) 帧中阻塞时并发调用暂停：暂停必须等当前帧结束并释放输出，返回后不再发键
            step_thread = threading.Thread(target=daemon.step, args=(1 / 60,))
            step_thread.start()
            self.assertTrue(in_read.wait(timeout=2.0))

            pause_done = threading.Event()

            def _pause():
                daemon.set_enabled(False)
                pause_done.set()

            pause_thread = threading.Thread(target=_pause)
            pause_thread.start()
            time.sleep(0.03)
            self.assertFalse(pause_done.is_set())
            allow_read_finish.set()
            step_thread.join(timeout=2.0)
            pause_thread.join(timeout=2.0)
            self.assertTrue(pause_done.is_set())
            self.assertFalse(daemon.sink.active)
            # 暂停完成后，最后一笔关于 F 键 (0x46) 的输出必为释放 (False)
            f_events = [down for kind, (vk, down) in sent if kind == "key" and vk == 0x46]
            self.assertTrue(f_events)
            self.assertFalse(f_events[-1])

            # 2) 重新启用 -> 按住 -> 进入录制立即释放
            daemon.set_enabled(True)
            daemon.manager.read = lambda _d: Reading(connected=True, kind=Kind.PLAYSTATION, pressed=frozenset({Button.SOUTH}))
            daemon.step(1 / 60)
            self.assertTrue(daemon.sink.active)
            daemon.set_capture(True)
            self.assertFalse(daemon.sink.active)
            daemon.set_capture(False)

            # 3) 切换设备清理旧状态；重扫时若第一台断开仍保持选中第二台
            daemon.step(1 / 60)
            self.assertTrue(daemon.sink.active)
            self.assertTrue(daemon.select_device(dev2.device_id))
            self.assertFalse(daemon.sink.active)
            daemon.manager.scan = lambda: [dev2]
            daemon.force_rescan()
            self.assertEqual(daemon._device().device_id, dev2.device_id)

            # 4) 停止 run() 时释放状态并关闭 manager
            closed = [False]
            daemon.manager.close = lambda: closed.__setitem__(0, True)
            daemon.step(1 / 60)
            self.assertTrue(daemon.sink.active)
            stop_ev = threading.Event()
            stop_ev.set()
            daemon.run(stop=stop_ev)
            self.assertFalse(daemon.sink.active)
            self.assertTrue(closed[0])


class MenuNavigationTests(unittest.TestCase):
    """菜单光标导航（十字键方向键）+ A键确认点击 + 滚轮 的回归测试。"""

    def _frame(self, sink, held=(), tapped=(), now=1.0):
        return sink.apply_actions(
            move_x=0, move_y=0, look_x=0, look_y=0,
            held_actions=frozenset(held), tapped_actions=frozenset(tapped),
            allow_any_window=True, now=now,
        )

    def test_a_merges_confirm_click_and_interact(self):
        """按用户决定：A 键一次按下同时发 F + Space(hold) 与鼠标左键点击(tap)。"""
        f = ChordResolver().step(frozenset({Button.SOUTH}), DEFAULT_BINDINGS)
        self.assertIn("interact", f.held_actions)
        self.assertIn("vault", f.held_actions)
        self.assertIn("confirm_click", f.tapped_actions)
        self.assertEqual(DEFAULT_BINDINGS["interact"], "south")
        self.assertEqual(DEFAULT_BINDINGS["vault"], "south")
        self.assertEqual(DEFAULT_BINDINGS["confirm_click"], "south")  # 绑回 A
        # 使用手持工具仍是 RT（hold 鼠标左键），与 A 的 tap 左键各自独立触发
        self.assertEqual(DEFAULT_BINDINGS["use_tool"], "r2")
        r2 = ChordResolver().step(frozenset({Button.R2}), DEFAULT_BINDINGS)
        self.assertIn("use_tool", r2.held_actions)

    def test_a_key_emits_mouse_left_tap(self):
        """端到端：绑回 A 后按 A 会产生一次鼠标左键点击（与 RT 抛竿重合，用户已知悉）。"""
        f = ChordResolver().step(frozenset({Button.SOUTH}), DEFAULT_BINDINGS)
        sink = InputSink()
        mouse: list[tuple] = []
        sink._mouse_button = lambda which, down: mouse.append((which, down))
        self._frame(sink, held=f.held_actions, tapped=f.tapped_actions, now=1.0)
        self._frame(sink, now=1.01)
        self._frame(sink, now=1.2)
        self.assertIn(("left", True), mouse)
        self.assertIn(("left", False), mouse)

    def test_confirm_click_emits_mouse_left_pulse(self):
        sink = InputSink()
        mouse = []
        sink._mouse_button = lambda which, down: mouse.append((which, down))
        self._frame(sink, tapped=("confirm_click",), now=1.0)
        # 点按在下一帧同步为按下，48ms 后释放
        self._frame(sink, now=1.01)
        self.assertIn(("left", True), mouse)
        self._frame(sink, now=1.2)
        self.assertIn(("left", False), mouse)

    def test_nav_tap_edge_and_repeat(self):
        """推一下立即发一次，按住每 150ms 重复，松开后重推立即响应；
        方向键必须跨帧保持（down 与 up 不在同一帧），否则游戏轮询采样不到。"""
        import ctypes
        from gamepad import sink as sm
        frames: list[list[tuple]] = []
        cur: list[tuple] = []
        def fake(n, p, cb):
            it = ctypes.cast(p, ctypes.POINTER(sm.INPUT)).contents
            if it.type == sm.INPUT_KEYBOARD and it.ki.wVk in sm.ARROW_VKS:
                cur.append(("down" if not (it.ki.dwFlags & sm.KEYEVENTF_KEYUP) else "up",
                            it.ki.wVk))
            return 1
        sink = InputSink()
        def frame(held, now):
            cur.clear()
            with mock.patch.object(sm.USER32, "SendInput", fake):
                self._frame(sink, held=held, now=now)
            frames.append(list(cur))

        frame(("nav_up",), 1.0)   # 推一下 -> down
        frame(("nav_up",), 1.05)  # 保持期内，无新事件
        frame(("nav_up",), 1.09)  # 80ms 到，up
        frame(("nav_up",), 1.16)  # 150ms 到 -> 重复 down
        downs = [f for f in frames if any(e[0] == "down" for e in f)]
        self.assertEqual(len(downs), 2, "推一下1次 + 按住重复1次")
        # 同帧内不得同时出现 down 和 up（否则 Unity 轮询读不到）
        for f in frames:
            self.assertFalse(any(e[0] == "down" for e in f) and any(e[0] == "up" for e in f))
        frame((), 1.3)            # 松开
        frame(("nav_up",), 1.31)  # 重推立即
        downs = [f for f in frames if any(e[0] == "down" for e in f)]
        self.assertEqual(len(downs), 3)

    def test_nav_real_sendinput_uses_extended_scancode(self):
        """真实构造方向键事件：必须是扩展键扫描码，按下+抬起成对。"""
        import ctypes
        from gamepad import sink as sm
        caps = []
        def fake(n, p, cb):
            it = ctypes.cast(p, ctypes.POINTER(sm.INPUT)).contents
            caps.append((it.type, it.ki.wScan if it.type == sm.INPUT_KEYBOARD else None,
                         it.ki.dwFlags if it.type == sm.INPUT_KEYBOARD else it.mi.dwFlags))
            return 1
        with mock.patch.object(sm.USER32, "SendInput", fake):
            sink = InputSink()
            self.assertTrue(sink._nav_tap(sm.VK["UP"]))
        self.assertEqual(len(caps), 2)
        self.assertTrue(all(c[0] == sm.INPUT_KEYBOARD for c in caps))
        self.assertEqual(caps[0][1], caps[1][1])  # 同扫描码
        self.assertFalse(caps[0][2] & sm.KEYEVENTF_KEYUP)
        self.assertTrue(caps[1][2] & sm.KEYEVENTF_KEYUP)
        self.assertTrue(caps[0][2] & sm.KEYEVENTF_EXTENDEDKEY)

    def test_original_dpad_actions_and_lb_sprint_rb_wheel(self):
        # 单键十字键 = 地图/餐食/表情/相机
        self.assertEqual(DEFAULT_BINDINGS["map"], "dpad_up")
        self.assertEqual(DEFAULT_BINDINGS["meal"], "dpad_down")
        self.assertEqual(DEFAULT_BINDINGS["emote"], "dpad_left")
        self.assertEqual(DEFAULT_BINDINGS["camera"], "dpad_right")
        # LB 冲刺
        self.assertEqual(DEFAULT_BINDINGS["sprint"], "l1")
        self.assertEqual(DEFAULT_BINDINGS["stow_tool"], "back")
        # RB+十字键 = 滚轮：上/左向上，下/右向下
        self.assertEqual(DEFAULT_BINDINGS["wheel_up"], "r1+dpad_up|r1+dpad_left")
        self.assertEqual(DEFAULT_BINDINGS["wheel_down"], "r1+dpad_down|r1+dpad_right")
        # Back(Share)+十字键 = 网格光标导航
        self.assertEqual(DEFAULT_BINDINGS["nav_up"], "back+dpad_up")
        self.assertEqual(DEFAULT_BINDINGS["nav_down"], "back+dpad_down")
        self.assertEqual(DEFAULT_BINDINGS["nav_left"], "back+dpad_left")
        self.assertEqual(DEFAULT_BINDINGS["nav_right"], "back+dpad_right")
        # 跳跃/翻越归到 A 键；工具使用仍是 RT
        self.assertEqual(DEFAULT_BINDINGS["vault"], "south")
        self.assertEqual(DEFAULT_BINDINGS["use_tool"], "r2")

    def test_ui_has_menu_nav_and_confirm_actions(self):
        html = (ROOT / "ui" / "index.html").read_text(encoding="utf-8")
        for token in ("confirm_click", "nav_up", "nav_down", "nav_left", "nav_right",
                      "NAV_VK", "NAV_REPEAT_SECONDS"):
            if token.startswith("NAV_"):
                continue  # Python 侧常量，不在 UI
            self.assertIn(token, html)


class AssetTests(unittest.TestCase):
    def test_ui_has_three_native_controller_illustrations(self):
        html = (ROOT / "ui" / "index.html").read_text(encoding="utf-8")
        for token in ("XBOX_BODY", "PS_BODY", "SWITCH_BODY", "psSymbol", "pressedRing", "<!--BOOT-->"):
            self.assertIn(token, html)
        for symbol in ("triangle", "circle", "square", "cross"):
            self.assertIn(symbol, html)
        self.assertIn("color-scheme:light", html)
        self.assertNotIn("MaaPetit", html)

    def test_no_legacy_automation_files_left(self):
        skip = {".venv", "build", "dist", "__pycache__"}
        files = {
            p.name
            for p in ROOT.rglob("*")
            if p.is_file() and not (skip & set(p.relative_to(ROOT).parts))
        }
        for legacy in ("interface.json", "Fishing.json", "Cooking.json", "Presets.json",
                       "beacon_nav.py", "claim_tasks.py"):
            self.assertNotIn(legacy, files)

    def test_version_is_set(self):
        self.assertTrue(__version__)


class HapticFeedbackTests(unittest.TestCase):
    """DualSense 触觉反馈：USB/蓝牙报告构造、触发配置与设备输出。"""

    def test_usb_report_header_and_flags(self):
        pkt = build_usb_report(0.5, trigger_strength=0.6, trigger_frequency=40)
        self.assertEqual(len(pkt), 48)
        self.assertEqual(pkt[0], OUTPUT_USB_REPORT_ID)
        # 0x01|0x02 马达 + 0x04 右扳机 + 0x08 左扳机 = 0x0F
        self.assertEqual(pkt[1], 0x0F)
        self.assertGreater(pkt[3], 0)
        self.assertGreater(pkt[4], 0)

    def test_usb_report_rumble_only_no_trigger_flags(self):
        pkt = build_usb_report(0.4, trigger_strength=0.0)
        self.assertEqual(pkt[1], 0x03)
        self.assertEqual(pkt[TRIGGER_BLOCK_OFFSET_RIGHT], TRIGGER_OFF)
        self.assertEqual(pkt[TRIGGER_BLOCK_OFFSET_LEFT], TRIGGER_OFF)

    def test_usb_report_single_trigger(self):
        pkt = build_usb_report(0.0, trigger_strength=0.7, trigger="right")
        self.assertEqual(pkt[1], 0x04)  # 仅右扳机
        self.assertEqual(pkt[TRIGGER_BLOCK_OFFSET_RIGHT], TRIGGER_VIBRATION)
        self.assertEqual(pkt[TRIGGER_BLOCK_OFFSET_LEFT], TRIGGER_OFF)
        self.assertEqual(pkt[3], 0)  # 不启马达

    def test_trigger_vibration_block_layout(self):
        block = build_trigger_vibration(1.0, 200)
        self.assertEqual(len(block), 11)
        self.assertEqual(block[0], TRIGGER_VIBRATION)
        # 全行程区域掩码 = 0x03FF
        self.assertEqual(block[1], 0xFF)
        self.assertEqual(block[2], 0x03)
        # 全强度：每区域 3bit=7，10 区域打包成 30bit 全 1
        self.assertEqual(block[3:7], b"\xff\xff\xff\x3f")
        self.assertEqual(block[9], 200)  # parameters[8] = frequency

    def test_trigger_vibration_start_zone(self):
        block = build_trigger_vibration(0.5, 40, start_zone=2, zone_count=3)
        # bit2..4 = 1 -> 0b11100 = 0x1C
        self.assertEqual(block[1], 0x1C)
        self.assertEqual(block[2], 0x00)

    def test_trigger_off_is_mode_05(self):
        self.assertEqual(build_trigger_off()[0], TRIGGER_OFF)
        self.assertEqual(set(build_trigger_off()[1:]), {0})

    def test_bt_report_crc(self):
        usb = build_usb_report(0.5, trigger_strength=0.5)
        bt = build_bt_report(usb[1:48], sequence=3)
        self.assertEqual(bt[0], OUTPUT_BT_REPORT_ID)
        self.assertEqual(len(bt), 1 + 1 + 1 + 47 + 24 + 4)  # 78
        self.assertEqual(bt[1] & 0x0F, 3)
        # CRC 覆盖 0xA2 种子 + 除末尾 4 字节外的全部报告字节
        import zlib
        expected = zlib.crc32(bytes([0xA2]) + bt[:-4]) & 0xFFFFFFFF
        self.assertEqual(int.from_bytes(bt[-4:], "little"), expected)

    def test_report_validation(self):
        with self.assertRaises(ValueError):
            build_usb_report(1.5)
        with self.assertRaises(ValueError):
            build_trigger_vibration(0.5, 0)
        # zone_count 超范围被 clamp，而不是抛错
        clamped = build_trigger_vibration(0.5, 40, start_zone=8, zone_count=20)
        self.assertEqual(clamped[2], 0x03)  # bit8-9 = 0x0300

    def test_haptic_store_defaults_and_persistence(self):
        with tempfile.TemporaryDirectory() as td:
            store = HapticStore(path=Path(td) / "haptics.json")
            cfg = store.as_dict()
            self.assertFalse(cfg["enabled"])  # 震动功能已整体停用
            self.assertTrue(cfg["trigger_enabled"])
            # A 键相关动作不再列入默认震动触发：不能一按 A 就震
            self.assertEqual(cfg["trigger_actions"], [])
            self.assertFalse(store.should_fire({"interact", "vault", "confirm_click"}))
            for name in ("jump", "fish_nibble", "fish_hooked", "fish_reel", "insect_grip", "footstep"):
                self.assertIn(name, cfg["events"])
            self.assertEqual(cfg["active_tool"], "fish")
            store.update({"enabled": False, "trigger_strength": 2.0, "trigger_actions": ["vault", "bogus"]})
            reloaded = HapticStore(path=Path(td) / "haptics.json")
            self.assertFalse(reloaded.config["enabled"])
            self.assertEqual(reloaded.config["trigger_strength"], 1.0)  # 被 clamp
            self.assertEqual(reloaded.config["trigger_actions"], ["vault"])  # 非法动作被过滤
            reloaded.reset()
            self.assertFalse(reloaded.config["enabled"])  # 恢复默认仍是停用

    def test_feedback_disabled_store_fires_nothing(self):
        store = HapticStore(path=Path("/nonexistent/haptics.json"))
        store.update({"enabled": False}, persist=False)
        self.assertFalse(store.should_fire({"interact"}))
        params = store.manual_feedback()
        self.assertEqual(params["rumble"], 0.0)
        self.assertEqual(params["trigger_strength"], 0.0)

    def test_reader_feedback_uses_hid_write(self):
        """拦截真实 _write_raw，确认 DualSense 会收到 on + off 两个报告。"""
        from gamepad.hid_native import DUALSENSE_PIDS, SONY_VID

        reader = NativeHidReader("fake-path", SONY_VID, next(iter(DUALSENSE_PIDS)), "DualSense")
        reader.connected = True
        reader.transport = "hid-usb"
        reader._handle = 1  # 让 _acquire_handle 返回有效句柄
        written = []
        reader._write_raw = lambda handle, payload: written.append(payload) or True
        # 关闭 off 定时器等待，改为直接检查 on 报告 + 触发后等待短时长
        ok = reader.feedback(0.5, trigger_strength=0.6, trigger_frequency=40, duration=0.03)
        self.assertTrue(ok)
        self.assertEqual(len(written), 1)
        self.assertEqual(written[0][0], OUTPUT_USB_REPORT_ID)
        self.assertEqual(written[0][TRIGGER_BLOCK_OFFSET_RIGHT], TRIGGER_VIBRATION)
        time.sleep(0.08)
        self.assertEqual(len(written), 2)  # off 报告已发出
        self.assertEqual(written[1][TRIGGER_BLOCK_OFFSET_RIGHT], TRIGGER_OFF)

    def test_sustained_feedback_skips_auto_off_timer(self):
        """收线/捕虫的持续脉冲不能各自挂延时全关线程，否则会互相掐断。"""
        from gamepad.hid_native import DUALSENSE_PIDS, SONY_VID

        reader = NativeHidReader("fake-path", SONY_VID, next(iter(DUALSENSE_PIDS)), "DualSense")
        reader.connected = True
        reader.transport = "hid-usb"
        reader._handle = 1
        written = []
        reader._write_raw = lambda handle, payload: written.append(payload) or True

        with mock.patch("gamepad.hid_native.threading.Thread") as thread_cls:
            self.assertTrue(reader.feedback(
                0, trigger_strength=0.6, trigger="right", duration=0.30, auto_off=False
            ))
            thread_cls.assert_not_called()  # 没有延时关闭线程
        self.assertEqual(len(written), 1)
        self.assertEqual(written[0][TRIGGER_BLOCK_OFFSET_RIGHT], TRIGGER_VIBRATION)

    def test_manager_passes_auto_off_to_native_reader(self):
        from gamepad.devices import GamepadManager
        from gamepad.hid_native import DUALSENSE_PIDS, SONY_VID

        manager = GamepadManager()
        device = Device(index=0, kind=Kind.PLAYSTATION, name="DS", vid=SONY_VID,
                        pid=next(iter(DUALSENSE_PIDS)), path="fake-path", native_hid=True)
        reader = mock.Mock()
        reader.connected = True
        manager._hid_readers["fake-path"] = reader
        manager.feedback(device, 0, trigger_strength=0.5, auto_off=False)
        self.assertFalse(reader.feedback.call_args.kwargs["auto_off"])

    def test_reader_feedback_rejects_wrong_device(self):
        reader = NativeHidReader("fake-path", 0x1234, 0x5678, "Generic")
        reader.connected = True
        reader._write_raw = lambda handle, payload: True
        self.assertFalse(reader.feedback(0.5, trigger_strength=0.5))


class WheelInputTests(unittest.TestCase):
    """滚轮：真实 SendInput 结构与 RB+十字键全链路。"""

    def test_wheel_sendinput_real_structure(self):
        from gamepad import sink as sm
        caps: list[tuple[int, int]] = []

        def fake(n, p, cb):
            it = ctypes.cast(p, ctypes.POINTER(sm.INPUT)).contents
            caps.append((it.mi.dwFlags, it.mi.mouseData))
            return 1

        sink = sm.InputSink()
        with mock.patch.object(sm.USER32, "SendInput", fake):
            self.assertTrue(sink._wheel(1))
            self.assertTrue(sink._wheel(-1))
        self.assertEqual([c[0] for c in caps], [sm.MOUSEEVENTF_WHEEL] * 2)
        self.assertEqual(caps[0][1], 120)
        self.assertEqual(caps[1][1], (-120) & 0xFFFFFFFF)
        self.assertEqual((sink.wheel_up_sent, sink.wheel_down_sent), (1, 1))
        self.assertGreater(sink.last_wheel_at, 0.0)

    def test_rb_dpad_scrolls_both_directions_from_resolver(self):
        from gamepad import sink as sm
        caps: list[int] = []

        def fake(n, p, cb):
            it = ctypes.cast(p, ctypes.POINTER(sm.INPUT)).contents
            if it.type == sm.INPUT_MOUSE and it.mi.dwFlags == sm.MOUSEEVENTF_WHEEL:
                caps.append(1 if it.mi.mouseData == 120 else -1)
            return 1

        resolver = ChordResolver()
        sink = sm.InputSink()
        pressed = [
            frozenset(), frozenset({Button.R1, Button.DPAD_LEFT}),
            frozenset(), frozenset({Button.R1, Button.DPAD_RIGHT}),
        ]
        with mock.patch.object(sm.USER32, "SendInput", fake):
            for i, p in enumerate(pressed):
                frame = resolver.step(p, DEFAULT_BINDINGS)
                sink.apply_actions(
                    move_x=0, move_y=0, look_x=0, look_y=0,
                    held_actions=frame.held_actions, tapped_actions=frame.tapped_actions,
                    allow_any_window=True, now=float(i),
                )
        self.assertEqual(caps, [1, -1])


class HapticRuntimeTests(unittest.TestCase):
    """按游戏情境触发触觉，静止按 A 不震、无动作完全静默。"""

    def setUp(self):
        from gamepad.haptic_runtime import HapticRuntime

        # 触觉运行时代码保留但默认关闭；这里显式启用以继续验证内部逻辑。
        self.store = HapticStore(path=Path("/nonexistent/haptics.json"))
        self.store.update({"enabled": True}, persist=False)
        self.runtime = HapticRuntime()

    def frame(self, *, held=(), tapped=(), mx=0.0, my=0.0, now=1.0, rt=0.0, events=None):
        return self.runtime.frame(
            held=frozenset(held), tapped=frozenset(tapped),
            move_x=mx, move_y=my, now=now, config=self.store,
            rt=rt, game_events=events,
        )

    def test_idle_and_plain_a_emit_nothing(self):
        self.assertEqual(self.frame(), [])
        # 静止按 A（菜单确认/交互）不应震动
        self.assertEqual(self.frame(tapped=("vault", "confirm_click", "interact")), [])

    def test_jump_requires_motion_and_is_low_freq_dominant(self):
        out = self.frame(tapped=("vault",), mx=0.8, now=2.0)
        self.assertEqual(len(out), 1)
        self.assertGreater(out[0].low, out[0].high * 2)
        self.assertEqual(self.frame(tapped=("vault",), mx=0.8, now=2.05), [])

    def test_long_press_a_also_vibrates_without_movement(self):
        self.frame(held=("vault",), now=6.0)  # 第一帧仅记录按下
        out = self.frame(held=("vault",), now=6.06)  # 长按翻越
        self.assertEqual(len(out), 1)

    def test_fish_events_never_trigger_from_a_button(self):
        # 旧逻辑：RT + A = 上钩；现在 RT 只驱动收线扳机震动，绝不产生手柄突震。
        out = self.frame(held=("use_tool",), tapped=("confirm_click",), now=3.0, rt=0.8)
        self.assertTrue(all(f.high == 0.0 and f.low == 0.0 for f in out))

    def test_fish_nibble_and_hook_require_real_game_events(self):
        nibble = self.frame(now=3.0, events={"tool": "fish", "nibble": True})
        self.assertEqual(len(nibble), 1)
        self.assertLessEqual(nibble[0].low, 0.40)  # 试探咬钩轻震
        # 同一事件持续存在时不重复震动
        self.assertEqual(self.frame(now=3.1, events={"tool": "fish", "nibble": True}), [])
        hooked = self.frame(now=3.5, events={"tool": "fish", "hooked": True})
        self.assertEqual(len(hooked), 1)
        self.assertGreaterEqual(hooked[0].low, 0.70)  # 上钩猛震（主强度的满档）
        self.assertEqual(self.frame(now=3.6, events={"tool": "fish", "hooked": True}), [])

    def test_reel_trigger_strength_follows_tension_and_decays(self):
        pulses = []
        for i in range(30):
            out = self.frame(held=("use_tool",), now=4.0 + i * 0.2, rt=0.8)
            pulses.extend(f.trigger_strength for f in out if f.trigger_strength > 0)
        self.assertGreater(len(pulses), 3)
        self.assertLess(pulses[0], pulses[-1])  # 张力随收线时长上升
        # 松开 RT 后扳机力度变小，最后主动关闭
        release = []
        release_frames = []
        for i in range(20):
            frame = self.frame(now=10.0 + i * 0.2, rt=0.0)
            release_frames.extend(frame)
            release.extend(f.trigger_strength for f in frame if f.trigger_strength > 0)
        self.assertTrue(release)
        self.assertLess(release[-1], release[0])
        self.assertTrue(any(f.clear for f in release_frames))

    def test_real_line_tension_overrides_estimate(self):
        low = self.frame(held=("use_tool",), now=5.0, rt=1.0, events={"line_tension": 0.05})
        high = self.frame(held=("use_tool",), now=5.2, rt=1.0, events={"line_tension": 0.95})
        self.assertLess(low[0].trigger_strength, high[0].trigger_strength)

    def test_insect_mode_stays_linear(self):
        self.store.update({"active_tool": "insect"})
        out = self.frame(held=("use_tool",), now=4.0, rt=0.8)
        self.assertEqual(len(out), 1)
        self.assertTrue(out[0].trigger_ramp)
        self.assertTrue(out[0].sustained)

    def test_sustained_pulses_clear_on_tool_switch(self):
        out = self.frame(held=("use_tool",), now=1.0, rt=0.9)
        self.assertTrue(out)
        self.assertTrue(all(f.sustained for f in out))  # 收线脉冲不该各自自动关闭
        self.store.update({"active_tool": "insect"}, persist=False)
        out = self.frame(held=("use_tool",), now=1.2, rt=0.9)
        self.assertTrue(any(f.clear for f in out))  # 切换工具先关掉上一情境

    def test_disabling_reel_event_clears_active_trigger(self):
        self.frame(held=("use_tool",), now=1.0, rt=0.9)
        self.store.update(
            {"events": {"fish_reel": {"enabled": False, "strength": 0.4}}}, persist=False
        )
        out = self.frame(held=("use_tool",), now=1.2, rt=0.9)
        self.assertTrue(any(f.clear for f in out))  # 关闭事件时不能残留震动

    def test_insect_grip_is_linear_trigger_and_clears_on_release(self):
        self.store.update({"active_tool": "insect"}, persist=False)
        out = self.frame(held=("use_tool",), now=4.0)
        self.assertEqual(len(out), 1)
        self.assertTrue(out[0].trigger_ramp)
        self.assertGreater(out[0].trigger_strength, 0.0)
        self.assertEqual(self.frame(held=("use_tool",), now=4.1), [])
        self.assertTrue(any(f.clear for f in self.frame(now=4.2)))

    def test_footsteps_follow_move_speed(self):
        slow = self.frame(mx=0.8, now=5.0)
        fast = type(self.runtime).frame(
            type(self.runtime)(),
            held=frozenset(), tapped=frozenset(), move_x=1.0, move_y=0.0,
            now=5.0, config=self.store,
        )
        self.assertEqual(len(slow), 1)
        self.assertEqual(len(fast), 1)
        self.assertGreater(fast[0].low, slow[0].low)
        self.assertEqual(self.frame(mx=0.3, now=5.2), [])  # 慢走不震

    def test_ramp_trigger_levels_increase(self):
        block = build_trigger_vibration(1.0, 40, ramp=True)
        levels = [(int.from_bytes(block[3:7], "little") >> (3 * i)) & 7 for i in range(10)]
        self.assertEqual(levels, sorted(levels))
        self.assertEqual(levels[0], 1)
        self.assertEqual(levels[-1], 7)


if __name__ == "__main__":
    unittest.main(verbosity=2)
