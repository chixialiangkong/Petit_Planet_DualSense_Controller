"""Unified gameplay / vibration output gate.

The feedback system must never rely on "the mixer looks quiet" as proof that a
controller is stopped. This module is the single place that decides which class
of vibration output is allowed for the current game state, so menus, focus
loss, mouse mode, device loss and manual hardware tests are all handled by the
same rule instead of scattered ad-hoc checks.
"""
from __future__ import annotations

from dataclasses import dataclass

STATE_GAMEPLAY = "gameplay"          # 正常游戏
STATE_IDLE = "idle"                  # 静止待机
STATE_MOVING = "moving"              # 正常移动
STATE_MENU = "menu"                  # 游戏菜单
STATE_UI = "ui"                      # 地图 / 背包 / 设置等界面
STATE_MOUSE = "mouse"                # 鼠标操作模式
STATE_UNFOCUSED = "unfocused"        # 游戏失焦
STATE_EXITED = "exited"              # 游戏退出 / 服务暂停
STATE_DEVICE_UNAVAILABLE = "device_unavailable"
STATE_MANUAL_TEST = "manual_test"    # 手动震动测试

BLOCKED_STATES = frozenset((
    STATE_MENU, STATE_UI, STATE_MOUSE, STATE_UNFOCUSED,
    STATE_EXITED, STATE_DEVICE_UNAVAILABLE,
))


@dataclass(frozen=True)
class VibrationGate:
    state: str
    allow_gameplay: bool
    allow_ambient: bool
    allow_manual: bool
    force_zero: bool
    reason: str

    @property
    def blocked(self) -> bool:
        return self.state in BLOCKED_STATES

    def as_dict(self) -> dict:
        return {
            "state": self.state,
            "allowGameplay": self.allow_gameplay,
            "allowAmbient": self.allow_ambient,
            "allowManual": self.allow_manual,
            "forceZero": self.force_zero,
            "reason": self.reason,
        }


def resolve_gate(*, reader, cfg, game_running: bool, foreground: bool,
                 menu: bool, mouse_mode: bool = False, ui_screen: bool = False,
                 inhibit: bool = False, moving: bool = False,
                 manual_active: bool = False) -> VibrationGate:
    """Derive the authoritative vibration permission for this frame."""
    # 手动震动测试拥有独立、有限时长的执行权限，不受正常菜单限制误伤。
    if manual_active:
        return VibrationGate(STATE_MANUAL_TEST, False, False, True, False,
                             "手动震动测试（独立权限）")
    if reader is None:
        return VibrationGate(STATE_DEVICE_UNAVAILABLE, False, False, False, True,
                             "设备不可用，禁止自动震动")
    if inhibit or not cfg.get("enabled", False) or not game_running:
        return VibrationGate(STATE_EXITED, False, False, False, True,
                             "震动总开关关闭 / 游戏未运行 / 服务暂停")
    if not foreground:
        return VibrationGate(STATE_UNFOCUSED, False, False, False, True,
                             "游戏失去焦点")
    if mouse_mode:
        return VibrationGate(STATE_MOUSE, False, False, False, True,
                             "鼠标操作模式，游戏动作震动已停止")
    if menu:
        return VibrationGate(STATE_UI if ui_screen else STATE_MENU,
                             False, False, False, True,
                             "地图/背包/设置等界面" if ui_screen else "游戏菜单")
    state = STATE_MOVING if moving else STATE_IDLE
    return VibrationGate(state, True, False, False, False, "正常游戏")
