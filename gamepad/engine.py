"""把原始手柄状态归一化为「意图」，处理死区、扳机阈值、灵敏度与按键边沿。

这一层只关心手柄本身：左摇杆是移动、右摇杆是视角、面键是动作。
支持在界面中实时微调死区、视角灵敏度、Y 轴反转与任天堂确认键习惯。
"""
from __future__ import annotations

from dataclasses import dataclass

from .model import Button, Kind, Reading

DEADZONE_LEFT = 0.18
DEADZONE_RIGHT = 0.12
SPRINT_THRESHOLD = 0.88
TRIGGER_THRESHOLD = 0.35


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(value)))


@dataclass
class EngineConfig:
    """可在工作台实时调节的手柄手感与目标窗口参数。"""

    deadzone_left: float = DEADZONE_LEFT
    deadzone_right: float = DEADZONE_RIGHT
    sprint_threshold: float = SPRINT_THRESHOLD
    trigger_threshold: float = TRIGGER_THRESHOLD
    look_sensitivity: float = 1.0
    invert_y: bool = False
    nintendo_confirm_east: bool = False
    target_any_window: bool = False
    touchpad_sensitivity: float = 1.0
    # 切到触控板鼠标模式时自动按住 Alt 显现游戏内光标（默认开启）。
    # 游戏平时隐藏鼠标光标：不显现则触控板滑动看不到指针、轻点也点不中 UI。
    # 仅对 DualSense 生效（见 Daemon._auto_show_mouse_hold），开关保留可手动关闭。
    auto_alt_mouse_mode: bool = True

    def update(self, patch: dict) -> dict:
        if "deadzone_left" in patch:
            self.deadzone_left = round(_clamp(patch["deadzone_left"], 0.04, 0.45), 2)
        if "deadzone_right" in patch:
            self.deadzone_right = round(_clamp(patch["deadzone_right"], 0.04, 0.45), 2)
        if "sprint_threshold" in patch:
            self.sprint_threshold = round(_clamp(patch["sprint_threshold"], 0.60, 0.99), 2)
        if "trigger_threshold" in patch:
            self.trigger_threshold = round(_clamp(patch["trigger_threshold"], 0.10, 0.85), 2)
        if "look_sensitivity" in patch:
            self.look_sensitivity = round(_clamp(patch["look_sensitivity"], 0.30, 2.50), 2)
        if "touchpad_sensitivity" in patch:
            self.touchpad_sensitivity = round(_clamp(patch["touchpad_sensitivity"], 0.30, 2.50), 2)
        if "invert_y" in patch:
            self.invert_y = bool(patch["invert_y"])
        if "nintendo_confirm_east" in patch:
            self.nintendo_confirm_east = bool(patch["nintendo_confirm_east"])
        if "target_any_window" in patch:
            self.target_any_window = bool(patch["target_any_window"])
        if "auto_alt_mouse_mode" in patch:
            self.auto_alt_mouse_mode = bool(patch["auto_alt_mouse_mode"])
        return self.as_dict()

    def as_dict(self) -> dict:
        return {
            "deadzone_left": self.deadzone_left,
            "deadzone_right": self.deadzone_right,
            "sprint_threshold": self.sprint_threshold,
            "trigger_threshold": self.trigger_threshold,
            "look_sensitivity": self.look_sensitivity,
            "touchpad_sensitivity": self.touchpad_sensitivity,
            "invert_y": self.invert_y,
            "nintendo_confirm_east": self.nintendo_confirm_east,
            "target_any_window": self.target_any_window,
            "auto_alt_mouse_mode": self.auto_alt_mouse_mode,
        }


def apply_deadzone(value: float, deadzone: float) -> float:
    """径向死区后重新拉伸到 0..1，避免摇杆边缘掉速。"""
    magnitude = abs(value)
    if magnitude <= deadzone:
        return 0.0
    scaled = (magnitude - deadzone) / (1.0 - deadzone)
    return scaled if value > 0 else -scaled


@dataclass(frozen=True)
class Command:
    move_x: float = 0.0
    move_y: float = 0.0
    look_x: float = 0.0
    look_y: float = 0.0
    sprint: bool = False
    pressed: frozenset[Button] = frozenset()
    just_pressed: frozenset[Button] = frozenset()
    just_released: frozenset[Button] = frozenset()


class Engine:
    """有状态的一帧处理器，负责计算按下/抬起边沿。"""

    def __init__(self, config: EngineConfig | None = None) -> None:
        self.config = config or EngineConfig()
        self._previous: frozenset[Button] = frozenset()

    def reset(self) -> None:
        self._previous = frozenset()

    def step(self, reading: Reading, dt: float = 0.0) -> Command:
        del dt
        if not reading.connected:
            released = self._previous
            self._previous = frozenset()
            return Command(just_released=released)

        cfg = self.config
        pressed = set(reading.pressed)
        if reading.left_trigger >= cfg.trigger_threshold:
            pressed.add(Button.L2)
        if reading.right_trigger >= cfg.trigger_threshold:
            pressed.add(Button.R2)

        # Switch 用户可选：将东侧 A 键作为确认、南侧 B 键作为取消
        if cfg.nintendo_confirm_east and reading.kind == Kind.SWITCH:
            has_south = Button.SOUTH in pressed
            has_east = Button.EAST in pressed
            pressed.discard(Button.SOUTH)
            pressed.discard(Button.EAST)
            if has_east:
                pressed.add(Button.SOUTH)
            if has_south:
                pressed.add(Button.EAST)

        current = frozenset(pressed)

        move_x = apply_deadzone(reading.left_x, cfg.deadzone_left)
        move_y = apply_deadzone(reading.left_y, cfg.deadzone_left)
        stick_x = apply_deadzone(reading.right_x, cfg.deadzone_right)
        stick_y = apply_deadzone(reading.right_y, cfg.deadzone_right)
        look_x = stick_x * cfg.look_sensitivity
        look_y = stick_y * cfg.look_sensitivity
        if cfg.invert_y:
            look_y = -look_y

        magnitude = (move_x * move_x + move_y * move_y) ** 0.5
        sprint = magnitude >= cfg.sprint_threshold or Button.L3 in current

        command = Command(
            move_x=move_x,
            move_y=move_y,
            look_x=look_x,
            look_y=look_y,
            sprint=sprint,
            pressed=current,
            just_pressed=current - self._previous,
            just_released=self._previous - current,
        )
        self._previous = current
        return command
