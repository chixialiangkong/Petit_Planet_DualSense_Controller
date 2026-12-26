"""Permanent regressions for "works for a while then stops" controller failures.

Software simulations only: HID writes go to mocks and XInput enumeration is
in-memory. No physical motor, game or Bluetooth stack is involved.

Covers:
  P1-1 / P2-1  unsupported report streak -> neutral input + reader reopen
  P1-2         NS Pro late NACK -> bounded retry, no permanent mute
  P2-2         XInput slot identity retained across gaps and rotations
"""
from __future__ import annotations

import time
import unittest
from dataclasses import replace
from unittest.mock import Mock

from gamepad.devices import GamepadManager
from gamepad.hid_native import (
    NativeHidReader, Reading, SWITCH_NACK_MAX_RETRIES, SONY_VID,
)
from gamepad.model import Button, Device, Kind
from test_entry_and_switch_rumble import make_reader


def _xinput_backend(slots=(0,)):
    class Backend:
        available = True

        def __init__(self):
            self.slots = set(slots)

        def state(self, index):
            return object() if index in self.slots else None

        def battery(self, index):
            return None

        def activity(self, index):
            return 0

        def stop_rumble(self, index):
            return None

    return Backend()


def _winmm_backend():
    class Backend:
        available = True

        def probe(self, index):
            return None

    return Backend()


class UnsupportedReportTests(unittest.TestCase):
    """P1-1 / P2-1: unknown report IDs must not leave a live but frozen pad."""

    def _ready_switch(self):
        reader = make_reader(0x2009)
        reader.handshake_results.update({"03-30": True, "48-01": True})
        reader._handle_frame(bytes([0x30]) + bytes(63))
        return reader

    def test_unsupported_streak_neutralizes_input_and_triggers_reopen(self):
        reader = self._ready_switch()
        reader._reading = replace(reader._reading, pressed=frozenset({Button.SOUTH}))
        self.assertTrue(reader.read().pressed)

        for _ in range(2):
            reader._handle_frame(bytes([0x99]) + bytes(63))
        # Backdate the streak start instead of sleeping 0.75s in every CI run.
        reader._unsupported_since = time.monotonic() - 1.0
        reader._handle_frame(bytes([0x99]) + bytes(63))

        self.assertGreater(reader.recovery_attempts, 0)
        self.assertTrue(reader.unsupported_input_stalled(time.monotonic()))
        self.assertTrue(reader.input_stalled(time.monotonic()))

        reading = reader.read()
        self.assertTrue(reading.connected)
        self.assertFalse(reading.data_ok)
        self.assertFalse(reading.pressed, "未解析帧持续到达时旧按键必须释放")

        # A valid frame proves the parser is alive again: no reopen, no neutral.
        reader._handle_frame(bytes([0x30]) + bytes(63))
        self.assertFalse(reader.unsupported_input_stalled(time.monotonic()))
        self.assertTrue(reader.read().data_ok)

    def test_change_only_device_does_not_replay_stale_keys(self):
        """P2-1: 0x3F endpoint used to keep returning the old pressed set."""
        reader = make_reader(0x2009, bluetooth=True, length=49)
        reader.frames_received = 5
        reader._last_valid_at = time.monotonic() - 3.0
        reader._reading = Reading(
            connected=True, data_ok=True, frames=5, last_report_id="0x3F",
            pressed=frozenset({Button.SOUTH}), name="Pro",
        )
        self.assertTrue(reader._change_only_input())

        for _ in range(2):
            reader._handle_frame(bytes([0x99]) + bytes(48))
        reader._unsupported_since = time.monotonic() - 1.0
        reader._handle_frame(bytes([0x99]) + bytes(48))

        reading = reader.read()
        self.assertTrue(reading.connected)
        self.assertFalse(reading.data_ok)
        self.assertFalse(reading.pressed, "旧按键不得在未解析帧期间继续卡住")
        self.assertTrue(reader.input_stalled(time.monotonic()))

    def test_occasional_unknown_frame_does_not_reopen_reader(self):
        """A single handshake reply / unknown ID among valid frames is benign."""
        reader = self._ready_switch()
        reader._handle_frame(bytes([0x99]) + bytes(63))
        self.assertFalse(reader.unsupported_input_stalled(time.monotonic()))
        self.assertFalse(reader.input_stalled(time.monotonic()))
        self.assertTrue(reader.read().data_ok)


class SwitchNackRetryTests(unittest.TestCase):
    """P1-2: one late NACK must never permanently disable NS Pro vibration."""

    def _ready(self):
        reader = make_reader(0x2009)
        reader.handshake_results.update({"03-30": True, "48-01": True, "ack48": True})
        reader._handle_frame(bytes([0x30]) + bytes(63))
        self.assertTrue(reader.switch_feedback_ready)
        return reader

    def test_single_nack_retries_and_allows_ack_recovery(self):
        reader = self._ready()
        reader._handle_frame(bytes([0x21]) + bytes(12) + bytes([0x00, 0x48]))
        self.assertTrue(reader.switch_feedback_ready)
        self.assertFalse(reader._switch_nack_rejected("ack48"))

        # 同一批次不再补发非零包（沿用“NACK 后只发中性”安全语义）。
        reader._write_raw.reset_mock()
        self.assertFalse(reader.write_switch_rumble(.2, .2))
        self.assertEqual(reader._write_raw.call_count, 0)

        # 冷却后重发握手，写入成功即撤销拒绝；迟到 ACK 恢复标准模式确认。
        reader._switch_nacks["ack48"]["at"] = time.monotonic() - 2.0
        reader._maybe_retry_switch_nack()
        self.assertGreater(reader._write_raw.call_count, 0)
        self.assertIn("ack48", reader._switch_nack_recovered)
        reader._handle_frame(bytes([0x21]) + bytes(12) + bytes([0x80, 0x48]))
        self.assertTrue(reader.switch_feedback_ready)
        self.assertIn("已收到", reader.switch_status)

    def test_retry_exhaustion_keeps_final_rejection(self):
        reader = self._ready()
        reader._write_raw = Mock(return_value=False)
        reader._handle_frame(bytes([0x21]) + bytes(12) + bytes([0x00, 0x48]))
        for _ in range(SWITCH_NACK_MAX_RETRIES):
            reader._switch_nacks["ack48"]["at"] = time.monotonic() - 2.0
            reader._maybe_retry_switch_nack()
        self.assertTrue(reader._switch_nack_rejected("ack48"))
        self.assertEqual(reader.switch_init_mode, "震动明确被拒绝")
        self.assertFalse(reader.switch_feedback_ready)


class XInputIdentityTests(unittest.TestCase):
    """P2-2: slot numbers are not identities; evidence must survive gaps."""

    @staticmethod
    def _pad(serial, path, product="MOBAPAD Chitu"):
        return dict(vid=0x045e, pid=0x028e, product=product,
                    serial=serial, path=path)

    def test_gap_keeps_identity_but_clears_session_policy(self):
        manager = GamepadManager(xinput=_xinput_backend(), winmm=_winmm_backend())
        device = Device(0, Kind.XBOX, "MOBAPAD Chitu", path="hid-a",
                        serial="pad-a", vid=0x045e, pid=0x028e)
        device.input_profile_override = 0x2414
        manager.note_slot_gap(device, expired=True)
        self.assertIsNone(device.input_profile_override)
        self.assertTrue(device.identity_stale)
        self.assertEqual(device.serial, "pad-a")
        self.assertEqual(device.name, "MOBAPAD Chitu")

        found = manager.scan(pads=[self._pad("pad-a", "hid-a")])
        self.assertEqual(found[0].serial, "pad-a")
        self.assertFalse(found[0].identity_stale)

    def test_different_pad_in_same_slot_does_not_inherit_identity(self):
        manager = GamepadManager(xinput=_xinput_backend(), winmm=_winmm_backend())
        old = Device(0, Kind.XBOX, "MOBAPAD Chitu", path="hid-a",
                     serial="pad-a", vid=0x045e, pid=0x028e)
        manager.note_slot_gap(old, expired=True)
        found = manager.scan(pads=[self._pad("pad-b", "hid-b", "Xbox Controller")])
        self.assertEqual(found[0].serial, "pad-b")
        self.assertNotEqual(found[0].serial, old.serial)

    def test_five_rotations_with_missed_scan_keep_each_identity(self):
        manager = GamepadManager(xinput=_xinput_backend(), winmm=_winmm_backend())
        pads = (self._pad("pad-a", "hid-a"), self._pad("pad-b", "hid-b"))
        for cycle in range(5):
            pad = pads[cycle % 2]
            found = manager.scan(pads=[pad])
            self.assertEqual(found[0].serial, pad["serial"])
            if cycle == 2:
                # 一次漏报：会话失效，但身份证据仍可用于下一轮匹配。
                manager.note_slot_gap(found[0], expired=True)
                self.assertEqual(found[0].serial, pad["serial"])
        found = manager.scan(pads=[pads[0]])
        self.assertEqual(found[0].serial, "pad-a")


if __name__ == "__main__":
    unittest.main()
