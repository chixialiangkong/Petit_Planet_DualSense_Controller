"""10 ms scheduling. DSP and waveform inner loops run in PetitAudio."""
import ctypes as c
from dataclasses import dataclass
import math

from .feedback_audio import Block, F, PCM, Ptr
from .feedback_config import WAVES, GAIT_EFFECT, MOVEMENT_EFFECTS, action_gain, output_gain, track_gain
from .feedback_device import OFF, Output, trigger_block


class Signal:
    def __init__(self, lib):
        self.lib = lib
        lib.pp_process.argtypes = [PCM, Block, Ptr, Ptr, Ptr]
        lib.pp_voice.argtypes = [Block, Ptr, Ptr, Ptr]
        lib.pp_mix_channels.argtypes = [Block, Block, F, F, Ptr, F, F]
        for fn in (lib.pp_process, lib.pp_voice, lib.pp_mix_channels):
            fn.restype = None
        # Older DLLs still work: the legacy combined bed is a safe fallback.
        self.split = hasattr(lib, "pp_process_split") and hasattr(lib, "pp_mix_channels_split")
        if self.split:
            lib.pp_process_split.argtypes = [PCM, Block, Block, Ptr, Ptr, Ptr]
            lib.pp_process_split.restype = None
            lib.pp_mix_channels_split.argtypes = [Block, Block, Block, F, F, F, Ptr, F, F]
            lib.pp_mix_channels_split.restype = None
        self.state = (F * 18)()
        self.metrics = (F * 71)()
        self.ambient = Block()
        self.step = Block()
        self.background = self.ambient  # legacy alias; writing it still affects ambient only
        self.block = Block()
        self.peak = (F * 2)()
        self.cfg = None

    def process(self, pcm, config, gait=0):
        if config is not self.cfg:
            self.cfg = config
            self.params = (F * 8)(*(config[k] for k in ("highPass", "lowPass", "gate", "threshold", "boost", "background", "stepGate")))
        self.params[5] = 0.
        self.params[7] = gait
        if self.split:
            self.lib.pp_process_split(pcm, self.ambient, self.step,
                                      self.state, self.params, self.metrics)
        else:
            self.lib.pp_process(pcm, self.background, self.state, self.params, self.metrics)

    def clear(self):
        for buffer in (self.ambient, self.step, self.metrics, self.state, self.block):
            c.memset(buffer, 0, c.sizeof(buffer))


@dataclass
class Voice:
    effect: dict
    priority: int
    started: float
    params: object
    pcm: bytes
    history: object
    position: int = 0
    manual: bool = False


class Mixer:
    # Any real motor drive above this floor counts as "effective output".
    # The old 0.012 threshold let continuous low-level rumble (<= 0.012)
    # run forever without ever reaching the 6 s runaway protection.
    EFFECTIVE_OUTPUT_FLOOR = 0.001
    CONTINUOUS_LIMIT_SECONDS = 6.0
    CONTINUOUS_COOLDOWN_SECONDS = 1.0

    def __init__(self, signal):
        self.signal = signal
        self.bg_limit_hits = 0
        self.voice_limit_hits = 0
        self.clear()

    def clear(self, *, clear_buffers: bool = True):
        self.voices = []
        self.cooldown = {}
        self.alternate = False
        self.next_step = 0.
        self.since = None
        self.voice_since = None
        self.blocked = self.bg_blocked = self.voice_blocked = 0
        self.duck = self.last_active = self.voice_last_active = 0
        self.continuous_since = None
        self.continuous_last_active = 0.0
        self.quiet_until = 0
        # 保护闩锁：冷却结束之后不允许旧异常信号自动恢复，必须重新获得
        # 有效动作、可信音频事件或明确状态变化才解除（第二层保护）。
        self.bg_latch = False
        self.voice_latch = False
        self.quarantined = set()
        self.quarantine_until: dict[str, float] = {}
        self.rearm_reason = ""
        # 按事件来源的短期“确认授权”：真实钓鱼事件经 confirm_new_event 确认后，
        # 可以在普通动作异常冷却期内独立播放，但不能绕过设备级保护（bg_latch
        # 或调用方显式紧急停止）。授权带时效，过期后旧事件不得复活。
        self._confirmed_grant: dict[str, float] = {}
        self.emergency_hold = False  # 用户/设备级紧急停止，任何自动事件都不得解除
        if clear_buffers and self.signal:
            self.signal.clear()

    def rearm(self, reason: str = "") -> None:
        """Release protection latches only for a new trustworthy cause.

        A confirmed fishing grant follows the voice that earned it: a new
        unrelated action edge must not truncate a bite that is still playing.
        Stale grants are still discarded by the time checks in
        :meth:`_has_confirmed_grant` / :meth:`confirm_new_event`.
        """
        keep = {}
        if self._confirmed_grant:
            keep = {
                key: due for key, due in self._confirmed_grant.items()
                if any(not voice.manual and voice.effect["id"] == key for voice in self.voices)
            }
        self.bg_latch = False
        self.voice_latch = False
        self.quarantined.clear()
        self.quarantine_until.clear()
        self._confirmed_grant.clear()
        self._confirmed_grant.update(keep)
        self.rearm_reason = reason

    def halt_gameplay(self) -> None:
        """Clear every pending gameplay envelope/cooldown/cache; keep manual tests."""
        self.voices = [v for v in self.voices if v.manual]
        self.cooldown.clear()
        self.next_step = 0.
        self.since = self.voice_since = self.continuous_since = None
        self.bg_blocked = self.voice_blocked = self.blocked = 0
        self.quiet_until = self.duck = 0
        self._confirmed_grant.clear()
        self.rearm("退出游戏动作")
        if self.signal:
            for name in ("block", "ambient", "step", "background"):
                buf = getattr(self.signal, name, None)
                if buf is not None:
                    c.memset(buf, 0, c.sizeof(buf))

    def emergency_stop(self, reason: str = "") -> None:
        """User or device-level stop: no automatic event may re-arm it."""
        self.emergency_hold = True
        self._confirmed_grant.clear()
        self.halt_gameplay()
        self.rearm_reason = reason or "紧急停止"

    def _has_confirmed_grant(self, event_id, now) -> bool:
        """True while a newly confirmed *trustworthy* event may bypass the
        ordinary voice cooldown. Never trusts stale grants."""
        due = self._confirmed_grant.get(event_id)
        return due is not None and now <= due

    def confirm_new_event(self, event_id, now):
        """A newly confirmed event clears only its own isolation after cooldown.

        Isolation is never permanent: the same action with a new valid source
        may play again once the cooldown has elapsed, while an old continuous
        signal cannot release the latch by itself. A confirmed event additionally
        receives a short-lived grant to bypass the *ordinary* voice cooldown,
        scoped to that event source only; emergency/device-level stops still win.
        """
        # 过期授权立即清理，旧事件不得借历史授权复活。
        for key in [k for k, due in self._confirmed_grant.items() if now > due]:
            self._confirmed_grant.pop(key, None)
        expired = {key for key, due in self.quarantine_until.items() if now >= due}
        for key in expired:
            self.quarantined.discard(key)
            self.quarantine_until.pop(key, None)
        if self.emergency_hold:
            # 用户/设备级紧急停止不可被任何自动确认解除。
            return
        if self.voice_latch and now >= self.voice_blocked:
            self.quarantined.discard(event_id)
            self.quarantine_until.pop(event_id, None)
            self.voice_latch = False
            self.rearm_reason = "新确认动作 " + event_id
        # 真实钓鱼事件在冷却期内获得独立的短期授权：仅解除自身来源的隔离和闩锁，
        # 不清除 bg_latch（设备级保护），也不影响其他异常来源。
        if event_id in ("FishingCast", "FishingBite", "FishingPull"):
            self.quarantined.discard(event_id)
            self.quarantine_until.pop(event_id, None)
            self._confirmed_grant[event_id] = now + self.CONTINUOUS_COOLDOWN_SECONDS
            self.voice_latch = False
            self.rearm_reason = "新确认钓鱼事件 " + event_id

    def continuous_seconds(self, now) -> float:
        """Current continuous effective-vibration duration in seconds (0 when silent)."""
        if self.continuous_since is None:
            return 0.0
        if self.continuous_last_active and now - self.continuous_last_active > .25:
            return 0.0
        return max(0.0, now - self.continuous_since)

    def preempt(self, effect_ids):
        if not effect_ids:
            return
        targets = set(effect_ids)
        self.voices = [v for v in self.voices if v.manual or v.effect.get("id") not in targets]

    def play(self, cfg, effect, now, samples, manual=False):
        track = cfg["tracks"][effect["track"]]
        key = effect["id"]
        if not manual and (not cfg["enabled"] or not action_gain(cfg, effect) or now < self.cooldown.get(key, 0)):
            return False
        pcm = samples.get(effect["wav"], b"")
        if effect["wave"] == "wav" and not pcm:
            return False
        isolated = key in self.quarantined and now < self.quarantine_until.get(key, now)
        # 真实确认的钓鱼事件持有短期授权，可绕过“普通动作异常”冷却；但设备级
        # 保护(bg_latch)、用户/设备级紧急停止(emergency_hold) 始终优先。
        granted = self._has_confirmed_grant(key, now) and not self.emergency_hold
        if not manual and not granted and (now < self.voice_blocked or self.voice_latch or isolated):
            return False
        if not manual and granted and (self.bg_latch or self.emergency_hold):
            return False
        if not manual and key in MOVEMENT_EFFECTS:
            # Preserve editor values and manual previews. Runtime steps share
            # a physical cadence across gait changes and input/audio sources.
            if now < self.next_step:
                return False
            max_ms = {"SlowWalk": 180, "Walk": 150, "Run": 120}[key]
            if effect["ms"] > max_ms:
                effect = dict(effect, ms=max_ms, attack=min(effect["attack"], max_ms // 4),
                              release=min(effect["release"], max_ms // 3))
        if not manual and key == "FishingPull":
            # A fast reel can arrive during the second bite pulse.
            self.voices = [v for v in self.voices if v.manual or v.effect["id"] != "FishingBite"]
        priority = 300 if manual else effect["priority"] + track["priority"]
        if len(self.voices) >= 8:
            weak = min(self.voices, key=lambda v: v.priority)
            if weak.priority > priority:
                return False
            self.voices.remove(weak)
        if not manual:
            # Long custom clips and repeating templates must finish and
            # leave a quiet interval before another copy can start.
            duration = effect["ms"]
            spacing = duration + (90 if key in MOVEMENT_EFFECTS else 70)
            self.cooldown[key] = now + max(effect["cooldown"], spacing) / 1000
            self.duck = max(self.duck, now + max(.12, effect["ms"] / 1000))
        left, right = effect["left"], effect["right"]
        if key in MOVEMENT_EFFECTS:
            if self.alternate and left and right:
                left, right = right, left
            self.alternate = not self.alternate
        gain = (1 if manual else track_gain(cfg, effect)) * effect["gain"]
        if not manual and key in MOVEMENT_EFFECTS:
            self.next_step = now + (effect["ms"] + 90) / 1000
            self.preempt(MOVEMENT_EFFECTS)
        params = (F * 14)(WAVES.index(effect["wave"]), 0, effect["ms"], effect["hz"],
                          effect["endHz"], effect["attack"], effect["decay"], effect["sustain"],
                          effect["release"], left * gain, right * gain, len(pcm) // 4,
                          effect["repeats"], int(now * 1000) % 65536)
        self.voices.append(Voice(effect, priority, now, params, pcm, (F * 2)(), manual=manual))
        self.voices.sort(key=lambda voice: -voice.priority)
        # 新的有效离散动作是解除背景保护闩锁的合法依据（旧异常背景信号本身不是）。
        self.bg_latch = False
        return True

    def render(self, cfg, now, hd, live, *, pulling=True, moving=False, gait=0,
               gameplay_allowed=True, ambient_allowed=True, allow_interface=False):
        s = self.signal
        if s:
            c.memset(s.block, 0, c.sizeof(s.block))
        active_step = GAIT_EFFECT.get(gait) if moving else None
        self.voices = [v for v in self.voices if v.position < v.effect["ms"] * 48
                       and now - v.started < v.effect["ms"] / 1000 + .04
                       and (v.manual
                            or (allow_interface and v.effect.get("track") == "Interface"
                                and cfg["enabled"]
                                and action_gain(cfg, cfg["effects"].get(v.effect["id"], v.effect)))
                            or (gameplay_allowed and cfg["enabled"]
                                and action_gain(cfg, cfg["effects"].get(v.effect["id"], v.effect))
                                and (v.effect["id"] not in MOVEMENT_EFFECTS or v.effect["id"] == active_step)))
                       and (pulling or v.manual or v.effect["id"] != "FishingPull")]
        left = right = 0
        blocks = {}
        for voice in self.voices:
            p, effect = voice.params, voice.effect
            p[1] = voice.position
            if s:
                s.lib.pp_voice(s.block, p, voice.pcm or None, voice.history)
            else:
                # HID emergency fallback even when the optional DLL cannot load.
                period = effect["ms"] / effect["repeats"]
                ms = (voice.position / 48 + 5) % period
                env = min(1, ms / max(1, p[5]), (period - ms) / max(1, p[8]))
                if ms > p[5]:
                    env *= 1 - (1 - p[7]) * min(1, (ms - p[5]) / max(1, p[6]))
                if p[12] == 1 or ms < period * .68:
                    left += p[9] * env
                    right += p[10] * env
            if cfg["triggers"] and cfg["gain"] > 0:
                for side in ("l2", "r2"):
                    if side not in blocks and effect["trigger"] in (side, "both"):
                        spec = cfg[side]
                        force = output_gain(cfg, side) * min(1, cfg["gain"] * 2) * effect["gain"]
                        if spec["mode"] == "dynamic":
                            force *= .25 + .75 * abs(math.sin(math.pi * voice.position / (48 * p[2])))
                        impact = effect["id"] in ("TreeChop", "MiningHit") and side == "r2" and spec["mode"] == "vibration"
                        if impact and (voice.position >= 300 * 48 or now - voice.started >= .3):
                            blocks[side] = OFF
                        else:
                            boost = impact and voice.position < 200 * 48 and now - voice.started < .2
                            blocks[side] = trigger_block(spec, force, impact=boost)
            voice.position += 480
        # Only explicit voices reach either classic motors or the HD stream.
        # Keep legacy native ABI arguments muted, even with old binary/config pairs.
        split = bool(s and getattr(s, "split", False) and hasattr(s.lib, "pp_mix_channels_split"))
        bed = 0.
        lg, rg = output_gain(cfg, "left"), output_gain(cfg, "right")
        if s:
            if split:
                s.lib.pp_mix_channels_split(
                    s.block, s.ambient, s.step,
                    cfg["gain"], bed, 0., s.peak, lg, rg,
                )
            else:
                s.lib.pp_mix_channels(s.block, s.background, cfg["gain"], bed, s.peak, lg, rg)
            left, right = s.peak
            if self.bg_latch and not self.voices:
                c.memset(s.block, 0, c.sizeof(s.block))
                left = right = 0.
        else:
            left, right = min(.45, left * cfg["gain"]) * lg, min(.45, right * cfg["gain"]) * rg
        has_voice = bool(self.voices)
        voice_trigger = any(b != OFF for b in blocks.values())
        # Judge continuous vibration by ACTUAL effective output (any non-silent
        # drive above the tiny encoding floor), not a fixed 0.012 strength gate.
        effective = max(left, right) > self.EFFECTIVE_OUTPUT_FLOOR
        voice_active = (has_voice and effective) or voice_trigger
        if effective or voice_trigger:
            self.continuous_last_active = now
            if self.continuous_since is None:
                self.continuous_since = now
        elif now - self.continuous_last_active >= .05:
            self.continuous_since = None
        # Separate runaway continuous voice protection from continuous background
        # cooldown so a 6 s ambient/footstep rumble never silences discrete hits.
        if voice_active:
            self.voice_last_active = now
            if self.voice_since is None:
                self.voice_since = now
            elif now - self.voice_since >= self.CONTINUOUS_LIMIT_SECONDS:
                self.voice_blocked = now + self.CONTINUOUS_COOLDOWN_SECONDS
                self.voice_since = None
                self.continuous_since = None
                affected = {v.effect["id"] for v in self.voices if not v.manual}
                self.quarantined.update(affected)
                # 按事件生命周期隔离，不永久封禁同名动作。
                self.quarantine_until.update({key: now + self.CONTINUOUS_COOLDOWN_SECONDS
                                              for key in affected})
                self.voices.clear()
                self.voice_limit_hits += 1
                self.voice_latch = True
        elif now - self.voice_last_active >= .05:
            self.voice_since = None
        # A continuous voice already has its own limiter. Only unclaimed
        # output can trip the background latch. The writer guards both.
        if voice_active:
            self.since = None
        elif effective or voice_trigger:
            self.last_active = now
            if self.since is None:
                self.since = now
            elif now - self.since >= self.CONTINUOUS_LIMIT_SECONDS:
                self.bg_blocked = now + self.CONTINUOUS_COOLDOWN_SECONDS
                self.blocked = self.bg_blocked
                self.since = None
                self.continuous_since = None
                self.bg_limit_hits += 1
                self.bg_latch = True
                if not has_voice and not voice_trigger:
                    if s:
                        c.memset(s.block, 0, c.sizeof(s.block))
                    return Output(audio=hd)
        elif now - self.last_active >= .05:
            self.since = None
        granted_voice = any(
            not v.manual and v.effect["id"] in ("FishingCast", "FishingBite", "FishingPull")
            and self._has_confirmed_grant(v.effect["id"], now)
            for v in self.voices
        )
        if (now < self.voice_blocked or self.emergency_hold) and not granted_voice \
                and not any(v.manual for v in self.voices):
            if s:
                c.memset(s.block, 0, c.sizeof(s.block))
            return Output(audio=hd)
        return Output(0 if hd else left, 0 if hd else right, audio=hd, **blocks)
