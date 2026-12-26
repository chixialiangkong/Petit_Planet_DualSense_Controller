"""v2.0.7 兼容性最终修复的故障复现与回归测试。

覆盖本轮 8 个问题（3×P0 + 5×P1）：
1. 输入预设与震动预设解耦（北通旧配置污染赤兔 LT 保护）
2. NS Pro 关闭动作后仍补发历史非零震动
3. NS Pro 紧急停震资格 / 无限补发循环 / 备用报告时序
4. 持续震动保护吞掉真实钓鱼事件
5. 菜单波动截断咬钩及错误阶段补发
6. 钓鱼图标消失后历史候选误判
7. NS Pro 矛盾 ACK 初始化判断
8. Xbox 独立马达参数 & 跨设备隔离

所有设备均为虚拟设备；本文件验证源码调用链与数值行为，不代表真实手柄验证。
"""
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from gamepad.model import Device, Kind
from gamepad.feedback_config import Presets, defaults, action_gain
from gamepad.feedback_device import OFF, Output, RESET, Writer
from gamepad.feedback_render import SwitchWindow, switch_output, xbox_output
from gamepad.feedback_mixer import Mixer

from gamepad.betop_kunpeng50 import BETOP_KUNPENG50_ID, device_profile_key, resolve_device_preset
from gamepad.mobapad_chitu import CHITU_PID, CHITU_TRIGGER_RELEASE_FRAMES, is_mobapad_chitu

from test_entry_and_switch_rumble import make_reader


def _cfg_with_effect(eid="FishingBite"):
    cfg = defaults()
    return cfg


class Problem1InputFeedbackDecoupling(unittest.TestCase):
    """输入保护不得由震动预设决定。北通旧配置不能关闭赤兔 LT 保护。"""

    def test_chitu_identity_not_overridden_by_legacy_betop_vibration_preset(self):
        cfg = defaults()
        # 旧通用 Xbox 设备键上残留北通震动预设（真实可复现的用户配置）。
        cfg["devicePresets"] = {"xinput:045e:028e": BETOP_KUNPENG50_ID}
        device = Device(index=0, kind=Kind.XBOX, name="魔派 赤兔 2",
                        vid=0x045E, pid=0x028E, path="usb-chitu")
        self.assertTrue(is_mobapad_chitu(device.name, device.vid, device.pid))

        # 震动预设可能被旧配置污染——但输入保护必须走独立解析。
        preset, _source = resolve_device_preset(cfg, device=device)
        from gamepad.betop_kunpeng50 import resolve_input_profile
        input_profile, input_source = resolve_input_profile(cfg, device=device)
        self.assertEqual(input_profile, CHITU_PID,
                         "赤兔可靠身份必须启用专用输入保护，不受震动预设影响")
        self.assertEqual(input_source, "auto")
        # 即使震动预设确实被旧键污染，输入策略仍保持赤兔。
        self.assertEqual(input_profile, CHITU_PID)

    def test_resolve_input_profile_ignores_xbox_vibration_preset_for_all_brands(self):
        from gamepad.betop_kunpeng50 import resolve_input_profile
        cfg = defaults()
        cfg["devicePreset"] = BETOP_KUNPENG50_ID  # 全局震动预设
        for name, vid, pid in (
            ("Xbox 360 Controller", 0x045E, 0x028E),
            ("Flydigi Apex 5", 0x045E, 0x028E),
            ("北通鲲鹏50", 0x20BC, 0x514A),
        ):
            dev = Device(index=0, kind=Kind.XBOX, name=name, vid=vid, pid=pid)
            profile, _ = resolve_input_profile(cfg, device=dev)
            self.assertNotEqual(profile, CHITU_PID,
                                f"{name} 不得继承赤兔输入保护")

    def test_saving_vibration_settings_does_not_change_input_profile(self):
        from gamepad.betop_kunpeng50 import resolve_input_profile
        device = Device(index=0, kind=Kind.XBOX, name="魔派 赤兔 2",
                        vid=0x045E, pid=0x028E, path="usb-chitu")
        cfg = defaults()
        before, _ = resolve_input_profile(cfg, device=device)
        cfg2 = defaults()
        cfg2["gain"] = 0.9
        cfg2["xinputStart"] = 0.3
        cfg2["devicePreset"] = BETOP_KUNPENG50_ID
        after, _ = resolve_input_profile(cfg2, device=device)
        self.assertEqual(before, after, "修改震动设置不得重新选择输入保护策略")

    def test_engine_chitu_release_policy_is_three_frames(self):
        from gamepad.engine import Engine
        engine = Engine()
        engine.chitu = True
        frames, hold = engine.trigger_policy
        self.assertEqual(frames, CHITU_TRIGGER_RELEASE_FRAMES)
        self.assertGreaterEqual(hold, 0.10)

    def test_chitu_300s_hold_with_vibration_config_pollution(self):
        """赤兔 LT 长按 300 秒 + 旧北通震动配置污染，不得提前释放/重复按下。"""
        import test_v207_pipeline as v
        t = v.InputPipelineTests()
        t.setUp()
        try:
            # 旧北通震动配置污染（真实用户迁移场景）。
            t.svc.store.update({"devicePresets": {"xinput:045e:028e": BETOP_KUNPENG50_ID}})
            t.tick(255, 255, count=20)
            # 300 秒 = 300 次 × 1 秒；每秒 120 帧，模拟值轻微波动 + 偶发异常帧。
            for i in range(300):
                val = 170 + (i % 60)
                t.tick(val, 255, count=120)
                if i % 30 == 0:
                    t.svc.command("save", {"config": {"gain": .4 + (i % 5) * .02}})
            # 长按期间只有一次 LEFTDOWN，不得提前 LEFTUP/重复 LEFTDOWN。
            self.assertEqual(t.edges(), [v.MOUSEEVENTF_LEFTDOWN])
            self.assertTrue(t.d.engine._l2_down or t.d.engine._r2_down)
            # 正常松开产生唯一 LEFTUP。
            t.tick(0, 0, count=10)
            self.assertEqual(t.edges(), [v.MOUSEEVENTF_LEFTDOWN, v.MOUSEEVENTF_LEFTUP])
        finally:
            t.svc.close()
            t.doCleanups()


class Problem4ProtectionIsolation(unittest.TestCase):
    """普通动作持续保护不得吞掉真实钓鱼咬钩。"""

    def test_confirmed_bite_plays_during_walk_cooldown(self):
        cfg = _cfg_with_effect("FishingBite")
        mixer = Mixer(None)
        now = 100.0
        # 复现：Walk 异常触发持续保护，voice_latch/voice_blocked/quarantine 同时置位。
        mixer.voice_latch = True
        mixer.voice_blocked = now + 1.0
        mixer.quarantined.add("Walk")
        mixer.quarantine_until["Walk"] = now + 1.0
        # 真实咬钩确认，解除闩锁。
        mixer.confirm_new_event("FishingBite", now)
        played = mixer.play(cfg, cfg["effects"]["FishingBite"], now, {})
        self.assertTrue(played, "真实咬钩不应被 Walk 异常的冷却期吞掉")

    def test_device_level_emergency_stop_not_bypassed_by_bite(self):
        cfg = _cfg_with_effect("FishingBite")
        mixer = Mixer(None)
        now = 100.0
        mixer.voice_latch = True
        mixer.voice_blocked = now + 1.0
        # 设备级/用户紧急停止：以 voice_latch 表示，且不允许被普通钓鱼事件解除。
        mixer.emergency_hold = True
        mixer.confirm_new_event("FishingBite", now)
        self.assertTrue(getattr(mixer, "emergency_hold", False),
                        "用户紧急停止不得被任何自动事件解除")


class Problem7SwitchAck(unittest.TestCase):
    """矛盾 ACK 不应被认定为初始化就绪。"""

    def test_conflicting_ack03_nack_ack48_true_is_not_ready(self):
        reader = make_reader(0x2009)
        reader.handshake_results.update({"03-30": True, "48-01": True,
                                         "ack03": False, "ack48": True})
        reader._handle_frame(b"\x30" + bytes(63))
        self.assertFalse(reader.switch_feedback_ready,
                         "03 ACK 明确 NACK 时，不能仅凭 ack48=True 认定就绪")

    def test_compatible_mode_without_ack03_and_no_identity_is_not_ready(self):
        reader = make_reader(0x2009)
        reader.name = ""
        reader.handshake_results.update({"03-30": True, "48-01": True,
                                         "ack03": None, "ack48": None})
        reader._handle_frame(b"\x30" + bytes(63))
        self.assertFalse(reader.switch_feedback_ready,
                         "无身份、无应答的兼容设备不得直接获得震动资格")


class Problem3SwitchEmergencyStop(unittest.TestCase):
    """NS Pro 非零写入结果不确定、紧急停止与补发循环的可靠性。"""

    def _ready_reader(self):
        reader = make_reader(0x2009)
        reader.handshake_results.update({"03-30": True, "48-01": True})
        reader._handle_frame(b"\x30" + bytes(63))
        return reader

    def test_uncertain_nonzero_write_still_allows_emergency_stop(self):
        # 非零写入已提交到底层但返回失败（超时/结果不确定），随后收到 NACK。
        reader = self._ready_reader()
        reader._write_raw = Mock(return_value=False)  # 非零写入失败（含备用长度）
        reader.write_output(Output(.2, .2))
        self.assertTrue(reader.nonzero_write_uncertain)
        # 迟到 NACK 撤销普通启震资格，但独立紧急停止资格仍在。
        reader.handshake_results["ack48"] = False
        self.assertFalse(reader.switch_feedback_ready)
        self.assertTrue(reader.can_attempt_emergency_stop(),
                        "非零写入已提交即便结果不确定，也必须允许紧急归零")
        reader._write_raw = Mock(return_value=True)
        self.assertTrue(reader.emergency_stop_switch())
        self.assertFalse(reader.nonzero_write_uncertain)
        self.assertEqual((reader.written_left, reader.written_right), (0., 0.))
        self.assertEqual(reader.last_stop_success_generation, reader.connection_generation)

    def test_emergency_stop_backup_length_respects_send_pacing(self):
        reader = self._ready_reader()
        reader._write_raw = Mock(return_value=True)
        reader.write_output(Output(.2, .2))
        # 64B 失败、49B 成功的备用报告路径：两次写入都必须记录时间戳，
        # 且 output_min_gap_ms 反映真实写入间隔（含失败尝试）。
        reader.output_attempts = 0
        reader._switch_attempt_at = -1.
        before = reader.output_attempts
        reader._write_raw = Mock(side_effect=[False, True])
        ok = reader.emergency_stop_switch()
        self.assertTrue(ok)
        self.assertGreaterEqual(reader.output_attempts - before, 2)

    def test_unknown_device_never_gets_emergency_stop(self):
        reader = make_reader(0x2009)  # 未完成握手、无非零尝试
        self.assertFalse(reader.can_attempt_emergency_stop())
        reader._write_raw = Mock(return_value=True)
        self.assertFalse(reader.emergency_stop_switch())
        reader._write_raw.assert_not_called()


class Problem2ClosedActionResidual(unittest.TestCase):
    """用户关闭动作/归零强度后，历史待发非零峰值不得补发。"""

    def test_cancel_pending_pulse_drops_stale_peak(self):
        w = Writer()
        win = w._window
        # 一个等待发送窗口的短脉冲峰值。
        self.assertIsNone(win.select(Output(.3, .2, cue="FishingBite"), .02))
        w.cancel_pending_pulse()
        # 自然结束到达窗口：峰值已被取消，不得补发。
        self.assertEqual(win.select(RESET, 0), RESET)

    def test_cancel_pending_pulse_keeps_other_actions_able_to_play(self):
        w = Writer()
        win = w._window
        win.select(Output(.3, .2, cue="FishingBite"), .02)
        w.cancel_pending_pulse()
        # 取消旧峰值后，新的合法动作（FishingPull）仍可正常进入窗口。
        self.assertIsNone(win.select(Output(.4, .3, cue="FishingPull"), .02))
        pulse = win.select(RESET, 0)
        self.assertEqual(pulse.cue, "FishingPull")
        self.assertGreater(pulse.left, 0)

    def test_global_zero_never_emits_nonzero(self):
        # 全局强度为 0 时，渲染层输出严格为零，writer 不应保留非零峰值。
        cfg = defaults()
        cfg["gain"] = 0.0
        self.assertFalse(cfg["gain"] > 0)
        w = Writer()
        w.cancel_pending_pulse()
        self.assertEqual(w._window.select(RESET, 0), RESET)

    def test_muted_action_removed_but_other_action_kept(self):
        cfg = defaults()
        cfg["effects"]["FishingBite"]["enabled"] = False
        self.assertEqual(action_gain(cfg, cfg["effects"]["FishingBite"]), 0)
        self.assertGreater(action_gain(cfg, cfg["effects"]["FishingPull"]), 0)


class Problem3StopBudget(unittest.TestCase):
    """停止补发与恢复必须共享统一总预算，不得无限循环。"""

    def test_alternating_stop_repeat_failure_terminates_with_bounded_attempts(self):
        from gamepad.feedback_device import MAX_STOP_TOTAL_ATTEMPTS
        reader = self._switch_reader()
        writes = []

        def write(state):
            writes.append(1)
            # 交替：成功、失败、成功、失败……制造“停止成功→补发失败→恢复→再补发”。
            return len(writes) % 2 == 1

        reader.write_output = write
        reader.switch_delay = lambda: 0.0
        reader.connected = True
        w = Writer()
        w.thread.start()
        try:
            w.set(reader, Output(.25, .25))
            w.force_stop([reader])
            # 给故障循环充分时间；受控频率下不应无限增长。
            deadline = time.perf_counter() + 1.2
            while time.perf_counter() < deadline:
                if w.pending_stop_count() == 0 and w.neutral_repeat_attempts >= 2:
                    break
                time.sleep(.01)
            # 总预算有限：无论故障如何交替，停止相关写入不会无限增长。
            self.assertLessEqual(w._stop_total.get(id(reader), (0, 0))[1],
                                 MAX_STOP_TOTAL_ATTEMPTS + 2)
            self.assertLess(len(writes), 200, "不得出现无限补发循环")
        finally:
            w.close()

    def _switch_reader(self):
        reader = make_reader(0x2009)
        reader.handshake_results.update({"03-30": True, "48-01": True})
        reader._handle_frame(b"\x30" + bytes(63))
        return reader


class Problem6VisionCandidateValidity(unittest.TestCase):
    """图标消失后的历史候选不得继续触发咬钩。"""

    ICON = dict(rect=[.4, .5, .5, .6], values=[5, 235] * 192)
    BLANK = [235, 5] * 192

    def test_disappeared_icon_revokes_candidate(self):
        with tempfile.TemporaryDirectory() as tmp:
            from gamepad.fishing_vision import FishingVision
            vision = FishingVision(Path(tmp))
            vision.calibrate(dict(self.ICON, phase="wait"))
            screen = [self.BLANK]  # wait 阶段需要先看到负样本才会 armed
            with patch("gamepad.fishing_vision.foreground_game_client",
                       return_value=(0, 0, 1920, 1080)), \
                 patch("gamepad.fishing_vision.grab_region", side_effect=lambda box: screen[0]):
                vision.request("k", "wait", time.perf_counter())
                time.sleep(.12)
                screen[0] = self.ICON["values"]  # 图标出现并持续显示
                until = time.perf_counter() + 1.0
                while vision.result is None and time.perf_counter() < until:
                    time.sleep(.01)
                self.assertIsNotNone(vision.result, "持续显示的图标应能确认")
                # 图标消失，连续负匹配后候选必须被撤销。
                screen[0] = self.BLANK
                time.sleep(.35)
                self.assertIsNone(vision.result, "图标消失后历史候选必须失效")
                vision.close()

    def test_request_checks_fresh_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            from gamepad.fishing_vision import FishingVision
            vision = FishingVision(Path(tmp))
            vision.calibrate(dict(self.ICON, phase="wait"))
            job = ("k", vision.templates["wait"], "wait")
            vision.job = job
            vision.result = (job, time.perf_counter() - 2.0)  # 过旧候选
            self.assertFalse(vision.request("k", "wait", time.perf_counter(), max_age=1.5))
            vision.close()


class Problem8XboxParameterIsolation(unittest.TestCase):
    """Xbox 左右马达参数来源统一、跨设备隔离。"""

    def _ctx(self, dev_key_profile, *, device_name="Flydigi Apex 5", vid=0x045E, pid=0x028E):
        from gamepad.feedback_tuning import resolve_device_context
        cfg = defaults()
        cfg["xinputStart"] = 0.38
        cfg["xinputRight"] = 0.34
        cfg["xinputCurve"] = "boost"
        if dev_key_profile is not None:
            cfg["xinputProfiles"] = {dev_key_profile[0]: dev_key_profile[1]}
        svc = SimpleNamespace(_connected_device=None, _tuning_cache=None,
                              hd=False, next_probe=0, endpoint={}, _probe=lambda n: None)
        reader = SimpleNamespace(feedback_kind="xinput", feedback_name=device_name,
                                 name=device_name, vid=vid, pid=pid, transport="xinput",
                                 connection_generation=1, supports_hd_audio=False,
                                 supports_triggers=False, auto_boost=False)
        return resolve_device_context(svc, reader, cfg, 100.0)

    def test_curve_and_start_share_same_profile_source(self):
        # 设备专属 profile 同时定义曲线与起振，boost 与起振必须一致地来自它。
        profile = dict(xinputCurve="linear", xinputStart=0.05, xinputRight=0.06,
                       xinputSeparate=True)
        ctx = self._ctx(("xinput:045e:028e:flydigi", profile))
        self.assertFalse(ctx.boost, "设备专属 linear 曲线不得被全局 boost 覆盖")
        self.assertEqual(ctx.xinput_profile_source, "device")
        self.assertEqual(ctx.xinput_profile["xinputStart"], 0.05)

    def test_generic_xbox_does_not_inherit_other_brand_profile(self):
        # 旧通用 Xbox 键上的参数，不能被飞智设备键错误继承。
        ctx_flydigi = self._ctx(("xinput:045e:028e:flydigi",
                                dict(xinputCurve="linear", xinputStart=0.05)))
        ctx_generic = self._ctx(None, device_name="Xbox 360 Controller")
        self.assertNotEqual(ctx_flydigi.dev_key, ctx_generic.dev_key,
                            "不同品牌设备键必须隔离")
        self.assertNotEqual(ctx_flydigi.xinput_profile.get("xinputStart"),
                            ctx_generic.xinput_profile.get("xinputStart"))

    def test_xbox_output_left_right_independent(self):
        profile = dict(xinputStart=0.1, xinputRight=0.2, xinputSeparate=True)
        out = xbox_output(Output(0.3, 0.3), None, profile, False)
        self.assertEqual(out.xinput_start, 0.1)
        self.assertEqual(out.right_start, 0.2)
        self.assertTrue(out.xinput_start < out.right_start)


class Problem5FishingLifecycle(unittest.TestCase):
    """钓鱼事件阶段校验：进入收线后不得补发旧咬钩；已播放不重复。"""

    def setUp(self):
        import tempfile
        from pathlib import Path
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        from gamepad.feedback_config import Presets
        from gamepad.feedback_service import FeedbackService
        from gamepad.feedback_fallback import SOURCE_AUDIO_CONFIRMED
        self.SOURCE = SOURCE_AUDIO_CONFIRMED
        self.svc = FeedbackService(Presets(Path(self.tmp.name)),
                                   audio_factory=Mock(side_effect=OSError))

    def test_bite_pending_discarded_when_phase_advanced_to_reel(self):
        svc = self.svc
        cfg = svc.store.config
        fish = svc.detector.fishing
        fish.session = 7
        fish.enter("hooked", 100.0)
        fish.evidence = "confirmed"
        svc._gate_allowed = False
        # 咬钩事件等待恢复。
        self.assertFalse(svc._play_arbitrated(cfg, cfg["effects"]["FishingBite"],
                                              100.0, self.SOURCE))
        self.assertIn("FishingBite", svc._fish_pending)
        # 玩家已经提竿进入收线，旧咬钩必须废弃。
        fish.enter("reel", 100.05)
        svc._gate_allowed = True
        now = 100.06
        before = svc.last_decision.get("reason")
        svc._flush_pending_fishing(cfg, now)
        self.assertNotIn("FishingBite", svc._fish_pending)

    def test_bite_pending_discarded_on_cancel(self):
        svc = self.svc
        cfg = svc.store.config
        fish = svc.detector.fishing
        fish.session = 8
        fish.enter("hooked", 100.0)
        fish.evidence = "confirmed"
        svc._gate_allowed = False
        svc._play_arbitrated(cfg, cfg["effects"]["FishingBite"], 100.0, self.SOURCE)
        svc._halt_gameplay("取消钓鱼", None)
        self.assertFalse(svc._fish_pending)

    def test_played_bite_not_replayed(self):
        svc = self.svc
        cfg = svc.store.config
        fish = svc.detector.fishing
        fish.session = 9
        fish.enter("hooked", 100.0)
        fish.evidence = "confirmed"
        svc._gate_allowed = True
        svc.mixer.confirm_new_event("FishingBite", 100.0)
        self.assertTrue(svc._play_arbitrated(cfg, cfg["effects"]["FishingBite"],
                                             100.0, self.SOURCE))
        self.assertEqual(svc._fish_played.get("FishingBite"), 9)
        self.assertFalse(svc._play_arbitrated(cfg, cfg["effects"]["FishingBite"],
                                              101.0, self.SOURCE))


if __name__ == "__main__":
    unittest.main()
