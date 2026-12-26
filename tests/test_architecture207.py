"""Protocol, migration, independent action and synthetic visual regression checks."""
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import test_v207_pipeline as v
from test_entry_and_switch_rumble import make_reader
from gamepad.devices import XInputFeedbackAdapter
from gamepad.feedback_config import Presets, defaults, action_gain
from gamepad.feedback_device import Output, Writer, RESET
from gamepad.feedback_render import SwitchWindow, switch_output, xbox_output
from gamepad.feedback_fallback import SOURCE_AUDIO_CONFIRMED
from gamepad.fishing_vision import FishingVision, roi, validate
from gamepad.hid_native import SWITCH_PRO_NEUTRAL_RUMBLE, encode_switch_hd_rumble

ICON = dict(rect=[.4,.5,.5,.6], values=[5,235]*192)
OTHER = [235,5]*192


class ArchitectureTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def test_migration_disables_every_ambient_entry(self):
        for version in (1,2,3):
            raw = dict(version=version, ambient=True, dsp=dict(background=1),
                       effects=dict(Rain=dict(enabled=True), WaterSplash=dict(enabled=True),
                                    Walk=dict(enabled=False), FishingBite=dict(enabled=True)))
            path = self.root / "settings.json"
            path.write_text(json.dumps(raw))
            p = Presets(self.root)
            self.assertFalse(p.error)
            p.update({"ambient":True, "dsp":{"background":1}})
            cfg = Presets(self.root).config
            self.assertFalse(cfg["ambient"])
            self.assertFalse(cfg["dsp"]["background"])
            for key in ["Rain", "WaterSplash", "ambient", "background", "Environment"]:
                self.assertNotIn(key, path.read_text(encoding="utf-8"))
            self.assertFalse(cfg["effects"]["Walk"]["enabled"])
            self.assertTrue(cfg["effects"]["FishingBite"]["enabled"])

    def test_all_actions_solo_and_mute_after_save(self):
        store = Presets(self.root)
        keys = set(store.config["effects"]) - {"Footstep"}
        for key in keys:
            for enabled in ({key}, keys-{key}):
                store.update(dict(effects={k:dict(enabled=k in enabled) for k in keys}))
                cfg = Presets(self.root).config
                self.assertEqual({k for k in keys if action_gain(cfg,cfg["effects"][k])}, enabled)

    def test_menu_idle_native_dsp_with_old_config(self):
        for kind in ("xinput","dualsense","dualsense_bt","switch_pro"):
            p = v.Pipeline(self.root,"mixed",set(),kind,kind)
            s = p.svc
            s.store.config.update(ambient=True)
            s.store.config["dsp"]["background"] = 1.
            with patch("gamepad.feedback_service.time.perf_counter",side_effect=lambda:p.now):
                for i in range(650):
                    p.now += .01
                    s.audio.pcm = v.HIT if i%30 == 25 else v.BASS
                    s.publish(p.reader,dict(game_pid=123,foreground=True),frozenset(),False,False,i>=500)
                    s._tick(p.now)
                    o = s.writer.desired[1]
                    self.assertFalse(o.left or o.right or any(s.mixer.signal.block))
                self.assertEqual(s._game_state,"menu")

    def test_device_windows_independent_left_right_and_cancel(self):
        win = SwitchWindow()
        self.assertIsNone(win.select(Output(.31,.08,cue="A"),.011))
        self.assertIsNone(win.select(Output(.15,.22,cue="A"),.005))
        self.assertEqual(win.select(Output(.1,.1,cue="A"),0),Output(.31,.22,cue="A"))
        self.assertIsNone(win.select(Output(.4,.4,cue="B"),.02))
        # 自然结束不得吞掉尚未发送的合法短脉冲
        self.assertIsNone(win.select(RESET,.01))
        self.assertEqual(win.select(RESET,0),Output(.4,.4,cue="B"))
        # 明确停止 / 菜单 / 设备切换必须立即丢弃待发峰值
        win.cancel()
        self.assertEqual(win.select(RESET,0),RESET)
        self.assertEqual(win.select(Output(0,.12,cue="C"),0),Output(0,.12,cue="C"))

    def test_force_stop_overrules_cached_success(self):
        calls = []
        actual = [0,0]
        def mock_set(slot,l,r):
            calls.append((l,r))
            if len(calls) != 2: # driver reports success but loses first zero
                actual[:] = l,r
            return True
        r = XInputFeedbackAdapter(SimpleNamespace(available=True,set_motors=mock_set),0)
        r.connected = True
        self.assertTrue(r.write_output(Output(.2,.3)))
        self.assertTrue(r.write_output(RESET))
        self.assertGreater(max(actual),0)
        w = Writer()
        w.force_stop([r])
        self.assertEqual(actual,[0.,0.])
        self.assertEqual(len(calls),3)
        self.assertEqual(w.forced_writes,1)
        for bt in (True,False):
            sw = make_reader(0x2009,bluetooth=bt,length=49 if bt else 64)
            sw.handshake_results.update({"03-30": True, "48-01": True})
            sw._handle_frame(b"\x30" + bytes(63))  # 当前连接必须有真实输入报告
            self.assertTrue(sw.write_output(RESET))
            w.force_stop([sw])
            self.assertEqual(sw._write_raw.call_count,2)
            self.assertEqual(sw._write_raw.call_args.args[1][2:10], SWITCH_PRO_NEUTRAL_RUMBLE*2)

    def test_ns_handshake_nack_and_restore(self):
        r = make_reader(0x2009)
        self.assertFalse(r.switch_feedback_ready)
        r.handshake_results.update({"03-30": True, "48-01": True})
        r._handle_frame(b"\x30" + bytes(63))
        self.assertIn("未确认", r.switch_status)
        for ack in (0,0x80):
            r._handle_frame(bytes([0x21])+bytes(12)+bytes([ack,0x48]))
            # 单次 NACK 只进入有界重试，不再永久关闭震动；ACK 到达后恢复确认。
            self.assertTrue(r.switch_feedback_ready)
        self.assertIn("已收到",r.switch_status)

    def test_ns_protocol_timing_controlled_clock(self):
        for bt in (False,True):
            r = make_reader(0x2009,bluetooth=bt,length=49 if bt else 64)
            r.handshake_results.update({"03-30": True, "48-01": True})
            r._handle_frame(b"\x30" + bytes(63))
            stamps, packets = [], []
            clock = [1.]
            def advance(dt):
                clock[0] += dt
            def send(handle,packet):
                stamps.append(clock[0])
                packets.append(packet)
                return True
            r._write_raw.side_effect = send
            with patch("gamepad.hid_native.time.monotonic",side_effect=lambda:clock[0]), patch("gamepad.hid_native.time.sleep",side_effect=advance):
                for i in range(21):
                    self.assertTrue(r.write_output(Output(.05+i*.015,.2)))
                    advance(.01)
                self.assertTrue(r.write_output(RESET))
            self.assertTrue(all(b-a >= .029999 for a,b in zip(stamps,stamps[1:])))
            self.assertEqual([p[1] for p in packets],[i%16 for i in range(len(packets))])
            self.assertTrue(all(p[0]==16 and len(p)==(49 if bt else 64) for p in packets))
            self.assertEqual(packets[-1][2:10],SWITCH_PRO_NEUTRAL_RUMBLE*2)

    def test_ns_writer_coalesces_changing_levels_and_stops(self):
        sw = make_reader(0x2009)
        sw.handshake_results.update({"03-30": True, "48-01": True})
        sw._handle_frame(b"\x30" + bytes(63))
        packets = []
        sw._write_raw.side_effect = lambda _,p: packets.append((time.monotonic(),p[2:10])) or True
        w = Writer()
        w.thread.start()
        try:
            for i in range(21):
                w.set(sw,Output(.05+i*.015,.2))
                time.sleep(.01)
            w.force_stop([sw])
            time.sleep(.17)
            n = len(packets)
            self.assertGreater(n,4)
            self.assertLess(n,21)
            self.assertTrue(all(b[0]-a[0]>.028 for a,b in zip(packets,packets[1:])))
            self.assertEqual([p for _,p in packets[-2:]], [SWITCH_PRO_NEUTRAL_RUMBLE*2]*2)
            time.sleep(.08)
            self.assertEqual(n,len(packets))
        finally:
            w.close()

    def test_hardware_curves_and_silence(self):
        cfg = defaults()
        cfg.update(xinputSeparate=True, xinputStart=.10, xinputRight=.30)
        calls = []
        r = XInputFeedbackAdapter(SimpleNamespace(available=True,set_motors=lambda *a:calls.append(a) or True),0)
        r.connected = True
        voice = SimpleNamespace(effect=cfg["effects"]["FishingBite"], manual=False,position=480)
        hz = set()
        for k in ("FishingBite","FishingPull","Walk","JumpTakeoff","Landing","TreeChop","MiningHit"):
            voice.effect = cfg["effects"][k]
            hz.add(switch_output(Output(.2,.2),voice).switch_hz)
        self.assertEqual(len(hz),7)
        voice.effect = cfg["effects"]["FishingBite"]
        for gain in (0,.05,.1,.17,.25,.48,.5,.75,1.):
            base = Output(.45*gain,.45*gain)
            r.write_output(xbox_output(base,voice,cfg,False))
            _,left,right = calls[-1]
            self.assertEqual(bool(left),bool(gain))
            self.assertLessEqual(left,right)
            if 0<gain<1:
                self.assertLess(left,right)
            self.assertEqual(bool(any(base.encode()[3:5])),bool(gain))
            self.assertEqual(encode_switch_hd_rumble(gain)==SWITCH_PRO_NEUTRAL_RUMBLE,not gain)
        for amp,idx in ((.017,4),(.033,8),(.067,12),(.112,15)):
            self.assertEqual(encode_switch_hd_rumble(amp)[1]>>1,idx)

    def test_confirmation_recovers_bite_without_restarting_old_source(self):
        p = v.Pipeline(self.root)
        for i in range(159):
            if i==149:
                p.svc.mixer.voice_latch=True
                p.svc.mixer.quarantined.add("Walk")
            level=p.frame(v.SOUNDS.get(i,v.SILENCE),("use_tool",) if 5<=i<40 else ())
        self.assertGreater(level,0)
        self.assertEqual(p.svc.last_action,"FishingBite")
        self.assertIn("Walk",p.svc.mixer.quarantined)

    def test_calibration_bounds_and_stale_result(self):
        a = FishingVision(self.root)
        for rect in ([0,0,1,1],[0,0,0,0],[-.1,0,.1,.2]):
            with self.assertRaises(ValueError):
                validate(dict(ICON,rect=rect))
        with self.assertRaises(ValueError):
            validate(dict(ICON,values=[0]*384))
        a.calibrate(dict(ICON,phase="wait"))
        self.assertEqual(FishingVision(self.root).templates["wait"],ICON)
        for w,h in [(1280,720),(1600,900),(1920,1080),(2560,1440),(3840,2160),(3440,1440)]:
            for scale in (1,1.25,1.5,2):
                box = roi((-w,0,w*(scale-1),h*scale),ICON["rect"])
                self.assertAlmostEqual(box[2]-box[0],w*scale*.1,delta=1)
        a.job = ("k",a.templates["wait"],"wait")
        a.result=(a.job,1.)
        self.assertFalse(a.request("k","wait",1.3))
        a.calibrate(dict(phase="wait",clear=True))
        self.assertIsNone(a.result)
        self.assertEqual(FishingVision(self.root).templates,{})

    def test_visual_edge_and_duplicate_suppression(self):
        p=v.Pipeline(self.root,"controller",{"FishingBite"})
        s=p.svc
        s.store.config["fishingVision"]=True
        s.command("vision_icon",dict(ICON,phase="wait"))
        fish=s.detector.fishing
        fish.session=3
        fish.enter("wait",time.perf_counter()-1)
        screen = [ICON["values"]]
        with patch("gamepad.fishing_vision.foreground_game_client",return_value=(0,0,1920,1080)), patch("gamepad.fishing_vision.grab_region",side_effect=lambda box:screen[0]):
            try:
                s._vision_tick(s.store.config,time.perf_counter(),True)
                time.sleep(.13)
                self.assertIsNone(s.vision.result)
                screen[0] = OTHER
                time.sleep(.10)
                screen[0] = ICON["values"]
                until=time.perf_counter()+1
                while fish.phase=="wait" and time.perf_counter()<until:
                    s._vision_tick(s.store.config,time.perf_counter(),True)
                    time.sleep(.01)
                self.assertEqual(fish.phase,"hooked")
                self.assertEqual(s.last_action_source,"vision")
                self.assertFalse(s._play_arbitrated(s.store.config,s.store.config["effects"]["FishingBite"],
                                                   time.perf_counter()+2,SOURCE_AUDIO_CONFIRMED))
                self.assertEqual(len(s.mixer.voices),1)
                self.assertIsNone(s.vision.job)
            finally:
                s.vision.close()
        self.assertFalse(s.vision.thread.is_alive())

    def test_visual_only_cast_bite_reel_and_mute(self):
        p = v.Pipeline(self.root,"controller",{"FishingBite","FishingPull"})
        s = p.svc
        s.store.config["fishingVision"]=True
        fish=s.detector.fishing
        fish.session=1
        with patch.object(s.vision,"request",return_value=True):
            for source,expected in (("cast","wait"),("wait","hooked"),("reel","pull")):
                fish.enter(source,0)
                s._vision_tick(s.store.config,.8 if source=="wait" else .2,True)
                self.assertEqual(fish.phase,expected)
                if source=="cast":
                    self.assertFalse(s.mixer.voices)
        self.assertEqual(s.last_action,"FishingPull")

    def test_chitu_held_60s_with_configuration_traffic(self):
        t=v.InputPipelineTests()
        t.setUp()
        try:
            t.tick(255,255,count=20)
            for i in range(60):
                t.tick(170+i%60,255,count=120)
                if i%10==0:
                    t.svc.command("save",{"config":{"fishingVision":bool(i%20)}})
            self.assertEqual(t.edges(),[v.MOUSEEVENTF_LEFTDOWN])
            self.assertTrue(t.d.engine._r2_down)
            t.tick(0,0,count=8)
            self.assertEqual(t.edges(),[v.MOUSEEVENTF_LEFTDOWN,v.MOUSEEVENTF_LEFTUP])
        finally:
            t.svc.close()
            t.doCleanups()

    def test_saved_xinput_models_are_independent(self):
        cfg = dict(xinputSeparate=True,xinputRight=.27,xinputStart=.16,xinputCurve="linear")
        store = Presets(self.root)
        store.update({"xinputProfiles":{"xinput:045e:028e":cfg}})
        saved = Presets(self.root).config
        self.assertEqual(saved["xinputProfiles"]["xinput:045e:028e"], cfg)
        self.assertEqual(saved["xinputStart"],.12)
        self.assertFalse(saved["xinputSeparate"])
        with self.assertRaises(ValueError):
            store.update({"xinputProfiles":{"switch_pro:057e:2009":cfg}})

    def test_weak_fishing_all_three_stages(self):
        for kind in ("xinput","dualsense","dualsense_bt","switch_pro"):
            p = v.Pipeline(self.root,"audio",set(v.FISH),kind,kind)
            p.svc.store.config["gain"] = .05
            peaks = p.fish()
            for peak in peaks:
                if kind == "switch_pro":
                    self.assertNotEqual(encode_switch_hd_rumble(peak/.45*.85), SWITCH_PRO_NEUTRAL_RUMBLE)
                elif kind == "xinput":
                    self.assertGreaterEqual(peak,.015)
                else:
                    self.assertGreaterEqual(peak,.032)
