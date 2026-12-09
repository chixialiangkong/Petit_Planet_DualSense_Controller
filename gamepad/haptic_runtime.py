"""按真实游戏情境把输入状态翻译成触觉事件。

边界很重要：本程序只能读到手柄输入（按键、摇杆、RT 行程），读不到游戏内部的
「鱼试探咬钩 / 真正上钩 / 鱼线变红」。因此：
- 跳跃/翻越仍由移动中按 A 或原地长按 A 推断；
- 鱼的试探咬钩、真正上钩只接受外部注入的真实游戏事件（game_events），不按 A 猜测；
- RT 收鱼线的张力：优先用 game_events['line_tension']；没有真实张力时，用 RT 按住
  时长估算，松开后衰减。估算只用于扳机力度变化，不伪造咬钩/上钩事件。
"""
from __future__ import annotations

import math
from dataclasses import dataclass

# 移动超过该摇杆幅度才算「离开原地」，用于区分跳跃与菜单确认。
MOVE_GATE = 0.28
# 更高阈值才算「跑步」，慢走/微调摇杆不产生步伐震动。
RUN_GATE = 0.55

# 各事件的节流间隔（秒）。
JUMP_COOLDOWN = 0.24
NIBBLE_COOLDOWN = 0.45
HOOK_COOLDOWN = 0.80
REEL_INTERVAL = 0.16
GRIP_INTERVAL = 0.30


@dataclass(frozen=True)
class Feedback:
    """一次发送给手柄的触觉指令。"""

    high: float = 0.0          # 高频 / 右马达
    low: float = 0.0           # 低频 / 左马达
    duration: float = 0.12
    trigger_strength: float = 0.0
    trigger_frequency: int = 40
    trigger_ramp: bool = False
    trigger: str = "right"
    clear: bool = False        # 主动关闭上一包效果（扳机/马达）
    # 持续情境的脉冲（收线/捕虫）：不要每包都挂延时全关线程，否则会被上一次的
    # 关闭包提前掐断，产生一卡一卡的抖动；这类反馈只由 clear 显式关闭。
    sustained: bool = False

    @property
    def rumble(self) -> float:
        return max(self.high, self.low)


class HapticRuntime:
    """输入一帧状态，输出零到多条触觉指令；没有真实情境时完全静默。"""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._last_now = 0.0
        self._tension = 0.0
        self._reel_pulsing = False
        self._grip_active = False
        self._next_jump = 0.0
        self._next_nibble = 0.0
        self._next_hook = 0.0
        self._next_reel = 0.0
        self._next_grip = 0.0
        self._next_step = 0.0
        self._step_left = True
        self._a_held_prev = False
        self._nibble_latched = False
        self._hook_latched = False
        self._last_mode: str | None = None

    def _off(self) -> Feedback:
        return Feedback(clear=True, duration=0.0)

    @staticmethod
    def _clamp01(value: float) -> float:
        return max(0.0, min(1.0, float(value)))

    def _edge(self, active: bool, latched: bool) -> tuple[bool, bool]:
        """返回 (是否刚发生, 新的锁存状态)，避免同一事件每帧重复震动。"""
        if active and not latched:
            return True, True
        if not active:
            return False, False
        return False, latched

    def frame(
        self,
        *,
        held: frozenset[str],
        tapped: frozenset[str],
        move_x: float,
        move_y: float,
        now: float,
        config,
        rt: float = 0.0,
        game_events: dict | None = None,
    ) -> list[Feedback]:
        """根据这一帧的输入/游戏事件产生触觉指令。"""
        out: list[Feedback] = []
        if not getattr(config, "config", {}).get("enabled", False):
            return out

        def event(name: str) -> tuple[bool, float]:
            cfg = config.event_config(name)
            return cfg["enabled"], cfg["strength"]

        dt = 0.0 if self._last_now <= 0.0 else max(0.0, min(0.5, now - self._last_now))
        self._last_now = now
        rt = self._clamp01(rt)
        events = game_events or {}
        move = math.hypot(move_x, move_y)
        moving = move >= MOVE_GATE
        tool = "use_tool" in held

        # 工具情境优先用游戏事件；没有游戏事件时用界面选择的工具，不再靠 A 键猜。
        mode = events.get("tool")
        if mode not in ("fish", "insect"):
            mode = config.config.get("active_tool", "fish")
        fish = mode == "fish"

        # 切换鱼竿/捕虫网时先关掉上一种工具的持续扳机效果，避免震动残留。
        if self._last_mode is not None and self._last_mode != mode:
            if self._reel_pulsing or self._grip_active:
                out.append(self._off())
                self._reel_pulsing = False
                self._grip_active = False
                self._tension = 0.0
        self._last_mode = mode

        jump_on, jump_str = event("jump")
        nibble_on, nibble_str = event("fish_nibble")
        hook_on, hook_str = event("fish_hooked")
        reel_on, reel_str = event("fish_reel")
        grip_on, grip_str = event("insect_grip")
        step_on, step_str = event("footstep")
        freq = int(config.config.get("trigger_frequency", 40))
        master_duration = float(config.config.get("duration", 0.18))
        trigger_master = float(config.config.get("trigger_strength", 1.0)) if config.config.get("trigger_enabled", True) else 0.0

        # 1) 真实游戏事件：鱼试探咬钩 -> 轻震一下；真正上钩 -> 突然猛震。
        #    没有 game_events 注入时这里永远不触发，绝不把 A 键当咬钩。
        signal = events.get("fish_signal")
        nibble_now = bool(events.get("nibble")) or signal == "nibble"
        hook_now = bool(events.get("hooked")) or signal == "hooked"
        if fish and nibble_now:
            fired, self._nibble_latched = self._edge(True, self._nibble_latched)
            if fired and nibble_on and now >= self._next_nibble:
                out.append(Feedback(high=nibble_str * 0.55, low=nibble_str, duration=min(0.10, master_duration)))
                self._next_nibble = now + NIBBLE_COOLDOWN
        else:
            _, self._nibble_latched = self._edge(False, self._nibble_latched)

        if fish and hook_now:
            fired, self._hook_latched = self._edge(True, self._hook_latched)
            if fired and hook_on and now >= self._next_hook:
                # 短促、低频占主导的强震 = 上钩瞬间猛的一下。
                out.append(Feedback(high=hook_str * 0.65, low=hook_str, duration=min(0.16, master_duration)))
                self._next_hook = now + HOOK_COOLDOWN
        else:
            _, self._hook_latched = self._edge(False, self._hook_latched)

        # 2) 跳跃 / 翻越：移动中按 A，或原地长按 A（短点按视为菜单确认，不震）。
        a_tap = bool({"vault", "interact", "confirm_click"} & set(tapped))
        a_held = "vault" in held
        a_long_press = a_held and self._a_held_prev
        self._a_held_prev = a_held
        if jump_on and not tool and ((a_tap and moving) or a_long_press) and now >= self._next_jump:
            # 低频强、高频弱 = 手柄在掌心向下一沉的手感。
            out.append(Feedback(high=jump_str * 0.22, low=jump_str, duration=min(0.16, master_duration)))
            self._next_jump = now + JUMP_COOLDOWN
            self._next_step = now + 0.30

        # 3) 钓鱼：RT 收线时右扳机震动，力度随鱼线张力增大；松开后逐渐变小。
        if fish:
            real_tension = events.get("line_tension")
            if isinstance(real_tension, (int, float)):
                self._tension = self._clamp01(real_tension)
            else:
                rise = max(0.5, float(config.config.get("line_tension_rise", 6.0)))
                fall = max(0.2, float(config.config.get("line_tension_fall", 2.0)))
                if tool and rt > 0.05:
                    self._tension = self._clamp01(self._tension + dt / rise * (0.4 + 0.6 * rt))
                else:
                    self._tension = self._clamp01(self._tension - dt / fall)

            reeling = tool and rt > 0.05
            # 事件被用户关闭或扳机主强度归零：立即结束持续反馈，不能残留震动。
            if not reel_on or trigger_master <= 0.0:
                if self._reel_pulsing:
                    self._reel_pulsing = False
                    out.append(self._off())
            elif now >= self._next_reel:
                if reeling:
                    amp = reel_str * trigger_master * (0.20 + 0.80 * rt) * (0.30 + 0.70 * self._tension)
                    self._reel_pulsing = True
                    self._next_reel = now + REEL_INTERVAL
                elif self._reel_pulsing and self._tension > 0.02:
                    # 松开 RT：不做硬切断，按剩余张力发渐弱脉冲，直到张力归零再发关闭包。
                    amp = reel_str * trigger_master * self._tension * 0.55
                    self._next_reel = now + REEL_INTERVAL * 1.6
                elif self._reel_pulsing:
                    self._reel_pulsing = False
                    out.append(self._off())
                    amp = 0.0
                else:
                    amp = 0.0
                if amp > 0.0:
                    out.append(Feedback(
                        trigger_strength=self._clamp01(amp),
                        trigger_frequency=freq,
                        trigger_ramp=False,
                        trigger="right",
                        duration=max(0.26, min(0.50, master_duration + 0.12)),
                        sustained=True,
                    ))
        else:
            self._tension = 0.0
            self._reel_pulsing = False

        # 4) 捕捉昆虫：只有明确处于捕虫情境时才用扳机线性震动。
        if not fish and tool:
            if not grip_on or trigger_master <= 0.0:
                if self._grip_active:
                    self._grip_active = False
                    out.append(self._off())
            else:
                if not self._grip_active:
                    self._next_grip = 0.0
                self._grip_active = True
                if now >= self._next_grip:
                    out.append(Feedback(
                        trigger_strength=self._clamp01(grip_str * trigger_master * (0.55 + 0.45 * rt)),
                        trigger_frequency=freq,
                        trigger_ramp=True,
                        trigger="right",
                        duration=max(0.34, GRIP_INTERVAL + 0.08),
                        sustained=True,
                    ))
                    self._next_grip = now + GRIP_INTERVAL
        elif self._grip_active:
            self._grip_active = False
            out.append(self._off())

        # 5) 跑步步伐：只有跑到一定速度、且没有工具/事件占用时才震，避免「傻振」。
        if step_on and not tool and move >= RUN_GATE and now >= self._next_step:
            amp = step_str * (0.55 + 0.45 * min(1.0, move))
            cadence = 0.52 - 0.20 * min(1.0, move)
            if self._step_left:
                out.append(Feedback(high=amp * 0.30, low=amp, duration=0.085))
            else:
                out.append(Feedback(high=amp, low=amp * 0.30, duration=0.085))
            self._step_left = not self._step_left
            self._next_step = now + cadence
        return out
