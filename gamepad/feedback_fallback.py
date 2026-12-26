"""Smart vibration driver state machine, controller-action fallback, and unified event arbiter.

Design principles:
- Strictly input-driven fallback: reads ONLY PetitPad's own mapped controller state
  (actions, stick magnitude, build/menu state). Never reads game memory or injects DLLs.
- Honest intent vs. outcome separation:
  - Empty tool swings produce a short, light operation cue (ToolSwing), never masquerading
    as a confirmed TreeChop or MiningHit impact.
  - Never fabricates heavy Landing events without audio confirmation.
  - Never fabricates FishingBite from timers or R2 holds.
  - Suppresses movement footsteps during menus and stops immediately when movement ends.
- Unified arbitration: audio-confirmed events always outrank controller fallback, and
  duplicate cues inside the merge window are coalesced cleanly.
"""
from __future__ import annotations

from dataclasses import dataclass


# Source confidence levels for unified arbitration.
SOURCE_FALLBACK = 1
SOURCE_AUDIO_TEMPLATE = 2
SOURCE_AUDIO_CONFIRMED = 3

# Event families for cross-event deduplication (e.g., ToolSwing <-> TreeChop/MiningHit).
_EVENT_FAMILY = {
    "SlowWalk": "step", "Walk": "step", "Run": "step", "Footstep": "step",
    "JumpTakeoff": "jump",
    "Landing": "landing",
    "ToolSwing": "tool",
    "TreeChop": "tool",
    "MiningHit": "tool",
    "FishingBite": "fishing_bite",
    "FishingPull": "fishing_pull",
    "ItemPickup": "interact",
    "BuildingPlace": "build",
    "BuildingRemove": "build",
    "UIConfirm": "ui",
}

# Deduplication windows (seconds) by family.
_FAMILY_WINDOW_S = {
    "step": 0.16,
    "jump": 0.26,
    "landing": 0.25,
    "tool": 0.36,
    "fishing_bite": 1.15,
    "fishing_pull": 0.45,
    "interact": 0.20,
    "build": 0.20,
    "ui": 0.14,
}

_BUILD_PLACE_ACTIONS = ("use_tool", "interact", "confirm_click")
_BUILD_REMOVE_ACTIONS = (
    "build_reclaim",
    "build_tool_2",
    "build_river_2",
    "build_hill_2",
    "build_undo",
    "build_remove",
    "cancel_build",
    "close_ui",
)

# Synthetic fallback-only effect template for light tool operation swings.
# Intentionally distinct from confirmed TreeChop/MiningHit: short, light, no R2 impact boost.
TOOL_SWING_TEMPLATE = {
    "version": 1,
    "id": "ToolSwing",
    "name": "工具挥动",
    "group": "collection",
    "track": "Interaction",
    "enabled": True,
    "priority": 38,
    "cooldown": 220,
    "wave": "pulse",
    "hz": 115,
    "endHz": 80,
    "ms": 75,
    "left": 0.26,
    "right": 0.32,
    "attack": 4,
    "decay": 28,
    "sustain": 0.35,
    "release": 22,
    "repeats": 1,
    "wav": "",
    "trigger": "none",
    "gain": 1.0,
}


@dataclass(frozen=True)
class DriverDecision:
    requested_mode: str
    active_driver: str          # "audio" | "controller" | "mixed" | "event" | "unavailable"
    using_fallback: bool
    want_audio: bool
    want_fallback: bool
    fallback_reason: str
    audio_silent: bool
    loopback_unsupported: bool
    silent_assist: bool = False


class SmartDriverController:
    """Chooses and stabilizes the active vibration driver with debounce, cooldown, and recovery."""

    SILENCE_MARK_S = 1.80
    # 长期无有效音频 + 存在明确动作输入时才允许输入事件备用反馈。
    # 短暂静音绝不降级（保留原有设计语义）。
    LONG_SILENCE_S = 6.00
    FALLBACK_DEBOUNCE_S = 0.60
    RECOVER_STABLE_S = 1.50
    SWITCH_COOLDOWN_S = 2.00
    RETRY_BACKOFF_S = (4.0, 8.0, 15.0, 30.0)

    def __init__(self, *, loopback_supported: bool = True, loopback_reason: str = "") -> None:
        self.loopback_supported = bool(loopback_supported)
        self.loopback_reason = str(loopback_reason or "")
        self.runtime_loopback_unsupported = not self.loopback_supported
        self.reset()

    def reset(self) -> None:
        self._active = "audio" if self.loopback_supported else "controller"
        self._using_fallback = not self.loopback_supported
        self._fallback_reason = "" if self.loopback_supported else (
            self.loopback_reason or "当前 Windows 版本不支持进程回环采音"
        )
        self._last_switch_at = -100.0
        self._fail_since: float | None = None
        self._fail_count = 0
        self._stable_since: float | None = None
        self._last_signal_at: float | None = None
        self._capture_started_at: float | None = None
        self._last_error = ""
        self.next_retry_at = 0.0

    def mark_loopback_unsupported(self, reason: str) -> None:
        self.runtime_loopback_unsupported = True
        self._last_error = reason
        self._fallback_reason = reason
        self._stable_since = None

    def note_capture_error(self, now: float, reason: str, *, unsupported: bool = False) -> float:
        """Record an audio capture failure and return the next backoff retry timestamp."""
        self._last_error = reason
        self._stable_since = None
        self._capture_started_at = None
        if unsupported:
            self.mark_loopback_unsupported(reason)
            self.next_retry_at = float("inf")
            return self.next_retry_at
        if self._fail_since is None:
            self._fail_since = now
        self._fail_count += 1
        idx = min(self._fail_count - 1, len(self.RETRY_BACKOFF_S) - 1)
        self.next_retry_at = now + self.RETRY_BACKOFF_S[idx]
        return self.next_retry_at

    def note_capture_ok(self, now: float, rms: float, gate: float) -> None:
        """Record a healthy audio capture block. Silence NEVER counts as a capture error."""
        self._fail_since = None
        self._fail_count = 0
        self._last_error = ""
        if self._capture_started_at is None:
            self._capture_started_at = now
        if self._stable_since is None:
            self._stable_since = now
        if rms >= max(0.00025, gate * 0.6):
            self._last_signal_at = now

    def silence_seconds(self, now: float, capturing: bool) -> float:
        if not capturing or self._capture_started_at is None:
            return 0.0
        ref = self._last_signal_at if self._last_signal_at is not None else self._capture_started_at
        return max(0.0, now - ref)

    def is_audio_silent(self, now: float, capturing: bool) -> bool:
        if not capturing or self._capture_started_at is None:
            return False
        return self.silence_seconds(now, capturing) >= self.SILENCE_MARK_S

    def evaluate(
        self,
        *,
        now: float,
        requested_mode: str,
        allow_fallback: bool,
        auto_recover: bool,
        dll_available: bool,
        pid: int,
        capturing: bool,
        action_evidence: bool = False,
    ) -> DriverDecision:
        mode = requested_mode if requested_mode in ("smart", "audio", "controller", "mixed", "event") else "smart"
        unsupported = self.runtime_loopback_unsupported or not self.loopback_supported
        silent = self.is_audio_silent(now, capturing)

        # 1) Explicit controller-action driver: never requires audio capture.
        if mode == "controller":
            self._active = "controller"
            self._using_fallback = False
            self._fallback_reason = ""
            return DriverDecision(
                requested_mode=mode,
                active_driver="controller",
                using_fallback=False,
                want_audio=False,
                want_fallback=True,
                fallback_reason="",
                audio_silent=False,
                loopback_unsupported=unsupported,
            )

        # Determine hard audio unavailability reasons.
        hard_reason = ""
        if not dll_available:
            hard_reason = "原生音频组件 PetitAudio.dll 未加载"
        elif unsupported:
            hard_reason = self._last_error or self.loopback_reason or "当前 Windows 版本不支持进程回环采音"
        elif not pid:
            hard_reason = "游戏进程 PID 暂无法验证（可能权限不足或受保护）"

        # 2) Explicit audio or legacy event modes: honor user's choice strictly.
        if mode in ("audio", "event"):
            want_audio = not bool(hard_reason) and (capturing or auto_recover or self._fail_count == 0)
            self._active = mode if (want_audio and (capturing or not self._last_error)) else "unavailable"
            self._using_fallback = False
            return DriverDecision(
                requested_mode=mode,
                active_driver=self._active if want_audio else "unavailable",
                using_fallback=False,
                want_audio=want_audio,
                want_fallback=False,
                fallback_reason=hard_reason or self._last_error,
                audio_silent=silent,
                loopback_unsupported=unsupported,
            )

        # 3) Mixed mode: audio recognition + controller fallback assist (arbiter deduplicates).
        if mode == "mixed":
            can_try_audio = not bool(hard_reason) and (capturing or auto_recover or self._fail_count == 0)
            audio_healthy = can_try_audio and capturing and self._fail_since is None
            using_fb = allow_fallback and not audio_healthy
            reason = ""
            if not audio_healthy:
                reason = hard_reason or self._last_error or "等待游戏音频采集就绪"
            self._active = "mixed" if audio_healthy else ("controller" if allow_fallback else "unavailable")
            self._using_fallback = using_fb
            self._fallback_reason = reason if using_fb else ""
            return DriverDecision(
                requested_mode=mode,
                active_driver=self._active,
                using_fallback=using_fb,
                want_audio=can_try_audio,
                want_fallback=bool(allow_fallback),
                fallback_reason=reason,
                audio_silent=silent,
                loopback_unsupported=unsupported,
            )

        # 4) Smart Auto Mode (default):
        #    - Prefer verified game-process audio capture when healthy.
        #    - Never switch away on temporary silence.
        #    - Switch to controller-action fallback cleanly on unsupported OS, missing DLL,
        #      unverified PID, or sustained capture errors (with debounce & cooldown).
        #    - Periodically retry audio recovery when auto_recover is enabled; switch back
        #      only after audio capture stays stable for RECOVER_STABLE_S.
        if hard_reason:
            if allow_fallback:
                self._active = "controller"
                self._using_fallback = True
                self._fallback_reason = hard_reason
                return DriverDecision(
                    requested_mode=mode,
                    active_driver="controller",
                    using_fallback=True,
                    want_audio=False,
                    want_fallback=True,
                    fallback_reason=hard_reason,
                    audio_silent=False,
                    loopback_unsupported=unsupported,
                )
            self._active = "unavailable"
            self._using_fallback = False
            self._fallback_reason = hard_reason
            return DriverDecision(
                requested_mode=mode,
                active_driver="unavailable",
                using_fallback=False,
                want_audio=False,
                want_fallback=False,
                fallback_reason=hard_reason,
                audio_silent=False,
                loopback_unsupported=unsupported,
            )

        # Audio is potentially available (DLL loaded, OS supports loopback, valid PID).
        want_audio = capturing or auto_recover or self._fail_count == 0
        can_switch = (now - self._last_switch_at) >= self.SWITCH_COOLDOWN_S
        long_silent = self.silence_seconds(now, capturing) >= self.LONG_SILENCE_S
        silent_assist = bool(long_silent and action_evidence and allow_fallback)

        if capturing and self._fail_since is None:
            # Capture is healthy (even if temporarily silent -> stay in audio!).
            if self._using_fallback:
                stable_for = (now - self._stable_since) if self._stable_since is not None else 0.0
                if auto_recover and stable_for >= self.RECOVER_STABLE_S and can_switch:
                    self._active = "audio"
                    self._using_fallback = False
                    self._fallback_reason = ""
                    self._last_error = ""
                    self._last_switch_at = now
            else:
                self._active = "audio"
                self._using_fallback = False
                self._fallback_reason = ""
        elif self._fail_since is not None:
            failed_for = now - self._fail_since
            # Switch to fallback after brief debounce or immediate hard failure.
            if allow_fallback and (failed_for >= self.FALLBACK_DEBOUNCE_S or self._fail_count >= 1):
                if not self._using_fallback and (can_switch or self._last_switch_at < 0):
                    self._active = "controller"
                    self._using_fallback = True
                    self._fallback_reason = self._last_error or "音频采集异常，已切换备用震动"
                    self._last_switch_at = now
                elif self._using_fallback:
                    self._fallback_reason = self._last_error or self._fallback_reason

        active = self._active
        using_fb = self._using_fallback and allow_fallback
        # 采集仍在运行但长期没有有效音频，且确实存在明确动作输入时，
        # 允许输入事件备用反馈；不伪造任何咬钩/命中结果，音频恢复后平滑退出。
        if silent_assist and capturing and self._fail_since is None:
            self._using_fallback = True
            self._fallback_reason = "游戏音频长期静默且有明确动作，启用输入事件备用反馈"
            using_fb = True
        if not allow_fallback and not capturing and self._fail_since is not None:
            active = "unavailable"
            using_fb = False
        return DriverDecision(
            requested_mode=mode,
            active_driver=active,
            using_fallback=using_fb,
            want_audio=want_audio,
            want_fallback=using_fb,
            fallback_reason=self._fallback_reason if using_fb else self._last_error,
            audio_silent=silent,
            loopback_unsupported=unsupported,
            silent_assist=bool(silent_assist and using_fb),
        )


class ActionEventArbiter:
    """Unified event deduplication and priority arbiter across audio and controller drivers."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        # family -> (timestamp, source_level, event_id)
        self._recent: dict[str, tuple[float, int, str]] = {}
        self.dedup_dropped = 0
        self.last_event = ""
        self.last_event_source = ""
        self.last_event_at = 0.0

    def accept(self, now: float, event_id: str, source: int, *, active_voices=()) -> tuple[bool, list[str]]:
        """Decide whether to play an event and which weaker voice IDs (if any) should be preempted.

        Returns (allowed, preempt_voice_ids).
        """
        # Never allow fallback to overwrite an active confirmed FishingBite!
        if source == SOURCE_FALLBACK:
            for v in active_voices:
                vid = getattr(v, "effect", {}).get("id", "")
                if vid == "FishingBite":
                    self.dedup_dropped += 1
                    return False, []

        family = _EVENT_FAMILY.get(event_id, event_id)
        window = _FAMILY_WINDOW_S.get(family, 0.22)
        prev = self._recent.get(family)
        preempt: list[str] = []

        if prev is not None:
            prev_ts, prev_src, prev_id = prev
            if now - prev_ts <= window:
                if source < prev_src:
                    # Higher-confidence event already handled this action window.
                    self.dedup_dropped += 1
                    return False, []
                if source == prev_src and prev_id == event_id and now - prev_ts < window * 0.75:
                    self.dedup_dropped += 1
                    return False, []
                if source > prev_src:
                    # Higher-confidence audio confirmation supersedes fallback cue (e.g. TreeChop > ToolSwing).
                    if prev_id in ("ToolSwing", "Footstep", "SlowWalk", "Walk", "Run", "JumpTakeoff"):
                        preempt.append(prev_id)

        self._recent[family] = (now, source, event_id)
        self.last_event = event_id
        self.last_event_source = (
            "audio" if source >= SOURCE_AUDIO_CONFIRMED
            else "template" if source == SOURCE_AUDIO_TEMPLATE
            else "controller"
        )
        self.last_event_at = now
        return True, preempt


class ControllerActionFallback:
    """Input-driven tactile fallback based purely on PetitPad's mapped controller actions."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._prev_actions: frozenset[str] = frozenset()
        self._next_step_at = 0.0
        self._was_moving = False
        self._tool_held_since = 0.0
        self._gait = 0

    @staticmethod
    def _scaled_effect(base: dict, *, gain_scale: float = 1.0, hz: int | None = None,
                       end_hz: int | None = None, ms: int | None = None,
                       trigger: str | None = None, priority: int | None = None) -> dict:
        eff = dict(base)
        eff["gain"] = max(0.0, min(1.0, float(base.get("gain", 1.0)) * gain_scale))
        if hz is not None:
            eff["hz"] = hz
        if end_hz is not None:
            eff["endHz"] = end_hz
        if ms is not None:
            eff["ms"] = ms
        if trigger is not None:
            eff["trigger"] = trigger
        if priority is not None:
            eff["priority"] = priority
        return eff

    def observe(self, actions):
        """Remember held controls while audio owns output to avoid synthetic re-presses."""
        self._prev_actions = actions

    def _tool_allowed(self, cfg: dict, action_gain_fn) -> bool:
        effects = cfg.get("effects", {})
        # ToolSwing is now an independent switch. It must never be enabled or
        # disabled as a side effect of chopping, mining, planting or watering.
        eff = effects.get("ToolSwing")
        if eff is not None:
            return action_gain_fn(cfg, eff) > 0
        inter = cfg.get("tracks", {}).get("Interaction", {})
        return bool(inter.get("enabled", True) and inter.get("gain", 0))

    def step(
        self,
        now: float,
        actions: frozenset[str],
        moving: bool,
        move_mag: float,
        building: bool,
        menu: bool,
        cfg: dict,
        action_gain_fn,
        *,
        assist_only: bool = False,
        gait: int | None = None,
    ) -> list[dict]:
        """Process one controller frame and return zero or more fallback effect dicts to play.

        assist_only=True is used in mixed mode when audio capture is ALSO running:
        in that case we skip synthetic footsteps (audio cadence handles real footsteps)
        and only emit gentle immediate cues for actions that have no audio coverage yet.
        """
        out: list[dict] = []
        effects = cfg.get("effects", {})
        rising = actions - self._prev_actions
        self._prev_actions = actions

        # 1) Menu state: strictly suppress gameplay footsteps/jump/tool/building!
        if menu:
            self._was_moving = False
            self._next_step_at = 0.0
            self._tool_held_since = 0.0
            self._gait = 0
            if cfg.get("fallbackMenuConfirm", False) and "confirm_click" in rising:
                ui_eff = effects.get("UIConfirm")
                if ui_eff and action_gain_fn(cfg, ui_eff) > 0:
                    out.append(self._scaled_effect(ui_eff, gain_scale=0.65, trigger="none"))
            return out

        # 2) Movement footsteps (slow walk / normal walk / sprint), stop immediately when idle.
        from .feedback_config import GAIT_EFFECT, next_gait
        mag = move_mag if move_mag is not None else .75
        if gait is None:
            gait = next_gait(self._gait, actions, rising, moving and not building, mag)
        if not gait:
            self._next_step_at = 0.
        elif not assist_only and not building:
            step_eff = effects[GAIT_EFFECT[gait]]
            if not self._was_moving:
                self._next_step_at = now + .09
            if now >= self._next_step_at:
                t = max(0., min(1., (mag - .48) / .52))
                cadence, scale = {1: (.48, .42), 2: (.40 - .07*t, .56 + .16*t),
                                  3: (.27, .85)}[gait]
                if action_gain_fn(cfg, step_eff):
                    out.append(self._scaled_effect(step_eff, gain_scale=scale))
                self._next_step_at = now + cadence
        self._gait = gait
        self._was_moving = bool(gait)

        # 3) Building mode operations.
        if building:
            if any(a in rising for a in _BUILD_PLACE_ACTIONS):
                eff = effects.get("BuildingPlace")
                if eff and action_gain_fn(cfg, eff) > 0:
                    out.append(self._scaled_effect(eff, gain_scale=0.82, trigger="none"))
            elif any(a in rising for a in _BUILD_REMOVE_ACTIONS):
                eff = effects.get("BuildingRemove")
                if eff and action_gain_fn(cfg, eff) > 0:
                    out.append(self._scaled_effect(eff, gain_scale=0.78, trigger="none"))
            return out

        # 4) Jump / Vault takeoff cue ONLY (never fabricate a heavy Landing!).
        vault_pressed = "vault" in rising
        if vault_pressed and not assist_only:
            jump_eff = effects.get("JumpTakeoff")
            if jump_eff and action_gain_fn(cfg, jump_eff) > 0:
                out.append(self._scaled_effect(jump_eff, gain_scale=0.78, trigger="none", priority=48))
            # The physical jump arc does not depend on audio settings.
            self._next_step_at = max(self._next_step_at, now + 0.34)

        # 5) Pickup / Interact cue (distinguished from moving-jump when A shares interact+vault).
        if "interact" in rising and not (vault_pressed and moving):
            pickup_eff = effects.get("ItemPickup")
            if pickup_eff and action_gain_fn(cfg, pickup_eff) > 0:
                out.append(self._scaled_effect(pickup_eff, gain_scale=0.68, trigger="none", priority=40))

        # 6) Tool swing / continuous tool use:
        #    Short, light operation feedback ONLY; never pretends to be TreeChop/MiningHit
        #    and never fabricates FishingBite.
        if "use_tool" in actions:
            if "use_tool" in rising:
                self._tool_held_since = now
                # ONE light operation cue on the input edge only. Holding the
                # tool button never produces a fabricated hit or a 480 ms loop.
                if not assist_only and self._tool_allowed(cfg, action_gain_fn):
                    template = effects.get("ToolSwing") or TOOL_SWING_TEMPLATE
                    out.append(dict(template))
                if not assist_only:
                    self._next_step_at = max(self._next_step_at, now + 0.24)
        else:
            self._tool_held_since = 0.0

        return out
