"""《星布谷地》全功能键位档案、组合键解析器（支持修饰键防误触）与自定义配置持久化。

覆盖游戏内全部 24 项键鼠布局：
- 移动 (WASD) 由左摇杆驱动，视角由右摇杆驱动；
- 其余 20 项基础操作与菜单快捷键全部支持单键或双键组合（如 LB/L1 + 方向键），
  支持用户点击功能后直接在手柄上按按键/组合键录制并保存到 bindings.json；
- DualSense 触控板四向滑动（上/下/左/右）独立绑定功能，默认对应 地图/相机/络米足迹/备忘录。
"""
from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path

from .model import Button


def _default_store_path() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "bindings.json"
    return Path(__file__).resolve().parent.parent / "bindings.json"


DEFAULT_STORE_PATH = _default_store_path()

VALID_BUTTON_NAMES: frozenset[str] = frozenset(b.value for b in Button)


@dataclass(frozen=True)
class ActionSpec:
    """一个可绑定的游戏内功能。"""

    id: str
    name: str
    group: str          # "core" | "menu"
    output: str         # "mouse_left" | "mouse_right" | 键盘键名（对应 sink.VK）
    key_label: str      # 展示给用户的游戏内原键鼠标签
    mode: str           # "hold"（按住生效） | "tap"（点按触发）
    default_chord: str  # 默认手柄触发，如 "r2"、"l1+dpad_up"

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "group": self.group,
            "output": self.output,
            "key_label": self.key_label,
            "mode": self.mode,
            "default_chord": self.default_chord,
        }


# 严格对齐《星布谷地》游戏内设置截图的全部 20 个可绑定操作（+ 左摇杆 WASD 共 24 项）
ACTION_CATALOG: tuple[ActionSpec, ...] = (
    # ---- 基础操作 ----
    ActionSpec("use_tool", "使用手持工具", "core", "mouse_left", "鼠标左键", "hold", "r2"),
    ActionSpec("sprint", "冲刺 / 取消冲刺", "core", "mouse_right", "鼠标右键", "tap", "r1"),
    ActionSpec("interact", "交互 / 拾取", "core", "F", "F", "hold", "south"),
    ActionSpec("vault", "翻越", "core", "SPACE", "Space", "hold", "north"),
    ActionSpec("close_ui", "关闭当前界面", "core", "ESC", "Esc", "tap", "east"),
    ActionSpec("slow_walk", "慢走", "core", "LCTRL", "LeftCtrl", "hold", "l3"),
    ActionSpec("meal", "便携餐食", "core", "Z", "Z", "tap", "dpad_down"),
    ActionSpec("show_mouse", "显示鼠标", "core", "LALT", "Alt", "hold", "r3"),
    ActionSpec("stow_tool", "快速收起工具", "core", "R", "R", "tap", "l1"),
    # ---- 菜单快捷键 ----
    ActionSpec("tool_wheel", "工具环", "menu", "TAB", "Tab", "hold", "l2"),
    ActionSpec("bag", "背包", "menu", "E", "E", "tap", "west"),
    ActionSpec("phone", "手机", "menu", "ESC", "Esc", "tap", "start"),
    ActionSpec("map", "地图", "menu", "M", "M", "tap", "dpad_up"),
    ActionSpec("camera", "相机", "menu", "C", "C", "tap", "dpad_right"),
    ActionSpec("emote", "表情动作", "menu", "Q", "Q", "tap", "dpad_left"),
    ActionSpec("starbay", "星湾", "menu", "X", "X", "tap", "l1+dpad_up"),
    ActionSpec("guidebook", "生活指南", "menu", "G", "G", "tap", "l1+dpad_down"),
    ActionSpec("lomi_trace", "络米足迹", "menu", "L", "L", "tap", "l1+dpad_left"),
    ActionSpec("memo", "备忘录", "menu", "J", "J", "tap", "l1+dpad_right"),
    ActionSpec("chat", "聊天打字", "menu", "ENTER", "Enter", "tap", "l1+north"),
)

ACTIONS_BY_ID: dict[str, ActionSpec] = {spec.id: spec for spec in ACTION_CATALOG}

DEFAULT_BINDINGS: dict[str, str] = {spec.id: spec.default_chord for spec in ACTION_CATALOG}

# DualSense 触控板四向滑动默认绑定（对马岛之魂式快捷手势）
DEFAULT_TOUCHPAD_SWIPES: dict[str, str] = {
    "up": "map",          # 上滑 -> 地图 (M)
    "down": "camera",     # 下滑 -> 相机 (C)
    "left": "lomi_trace", # 左滑 -> 络米足迹 (L)
    "right": "memo",      # 右滑 -> 备忘录 (J)
}


def normalize_chord(chord: str) -> str:
    """规范化触发键字符串（支持单键 'south' 或双键组合 'l1+dpad_up'，空串表示未绑定）。"""
    if not chord:
        return ""
    parts = [p.strip().lower() for p in str(chord).split("+") if p.strip()]
    clean: list[str] = []
    for p in parts:
        if p in VALID_BUTTON_NAMES and p not in clean:
            clean.append(p)
        if len(clean) == 2:
            break
    return "+".join(clean)


def parse_chord(chord: str) -> tuple[Button | None, Button] | None:
    """把 'l1+dpad_up' 解析为 (Button.L1, Button.DPAD_UP)；单键返回 (None, Button.X)。"""
    norm = normalize_chord(chord)
    if not norm:
        return None
    parts = norm.split("+")
    if len(parts) == 1:
        return (None, Button(parts[0]))
    return (Button(parts[0]), Button(parts[1]))


class BindingStore:
    """管理用户自定义按键与触控板手势绑定，自动读写 JSON 文件。"""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or DEFAULT_STORE_PATH
        self.bindings: dict[str, str] = dict(DEFAULT_BINDINGS)
        self.touchpad_swipes: dict[str, str] = dict(DEFAULT_TOUCHPAD_SWIPES)
        self.load()

    def load(self) -> None:
        if not self.path or not self.path.is_file():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        if isinstance(raw.get("bindings"), dict):
            for action_id, chord in raw["bindings"].items():
                if action_id in ACTIONS_BY_ID:
                    self.bindings[action_id] = normalize_chord(str(chord))
        if isinstance(raw.get("touchpad_swipes"), dict):
            for direction in ("up", "down", "left", "right"):
                target = raw["touchpad_swipes"].get(direction)
                if target == "" or target in ACTIONS_BY_ID:
                    self.touchpad_swipes[direction] = str(target)

    def save(self) -> None:
        if not self.path:
            return
        payload = {
            "bindings": self.bindings,
            "touchpad_swipes": self.touchpad_swipes,
        }
        try:
            self.path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except OSError:
            pass

    def update(
        self,
        bindings_patch: dict[str, str] | None = None,
        touchpad_swipes_patch: dict[str, str] | None = None,
        *,
        persist: bool = True,
    ) -> dict:
        if bindings_patch:
            for action_id, chord in bindings_patch.items():
                if action_id not in ACTIONS_BY_ID:
                    continue
                norm = normalize_chord(str(chord))
                # 若同一组合键已被其他功能占用，自动解除旧占用避免冲突
                if norm:
                    for other_id, other_chord in list(self.bindings.items()):
                        if other_id != action_id and other_chord == norm:
                            self.bindings[other_id] = ""
                self.bindings[action_id] = norm

        if touchpad_swipes_patch:
            for direction, action_id in touchpad_swipes_patch.items():
                if direction in ("up", "down", "left", "right"):
                    if action_id == "" or action_id in ACTIONS_BY_ID:
                        self.touchpad_swipes[direction] = str(action_id)

        if persist:
            self.save()
        return self.as_dict()

    def reset(self, *, persist: bool = True) -> dict:
        self.bindings = dict(DEFAULT_BINDINGS)
        self.touchpad_swipes = dict(DEFAULT_TOUCHPAD_SWIPES)
        if persist:
            self.save()
        return self.as_dict()

    def as_dict(self) -> dict:
        return {
            "bindings": dict(self.bindings),
            "touchpad_swipes": dict(self.touchpad_swipes),
        }


@dataclass(frozen=True)
class ActionFrame:
    """单帧解析出的可执行游戏动作集合。"""

    held_actions: frozenset[str]
    tapped_actions: frozenset[str]
    active_modifiers: frozenset[Button]


class ChordResolver:
    """支持修饰键 + 组合键 + 防误触的按键解析器。

    核心防误触保证：
    1. 任何作为组合键前缀出现的键（默认 LB/L1，或用户自定义的任意修饰键）自动进入修饰键集合；
    2. 按住修饰键再按触发键 -> 仅触发组合功能，屏蔽该触发键的单键功能，且标记修饰键已用于组合；
    3. 松开修饰键时：若按住期间未触发过任何组合键，才触发修饰键自己的单键功能（如短按 LB 收起工具 R）；
    4. 若先松开修饰键、后松开触发键，触发键在彻底抬起前保持被消费状态，绝不误触发单键功能。
    """

    def __init__(self) -> None:
        self._previous: frozenset[Button] = frozenset()
        self._modifier_used: set[Button] = set()
        self._consumed_keys: set[Button] = set()
        self._active_chords: set[str] = set()

    def reset(self) -> None:
        self._previous = frozenset()
        self._modifier_used.clear()
        self._consumed_keys.clear()
        self._active_chords.clear()

    def step(self, pressed: frozenset[Button], bindings: dict[str, str]) -> ActionFrame:
        just_pressed = pressed - self._previous
        just_released = self._previous - pressed

        # 清理已完全抬起的按键状态
        self._consumed_keys -= just_released

        chords: list[tuple[str, Button, Button]] = []
        singles: list[tuple[str, Button]] = []
        modifiers: set[Button] = set()

        for action_id, raw_chord in bindings.items():
            if action_id not in ACTIONS_BY_ID:
                continue
            parsed = parse_chord(raw_chord)
            if parsed is None:
                continue
            mod, key = parsed
            if mod is not None:
                chords.append((action_id, mod, key))
                modifiers.add(mod)
            else:
                singles.append((action_id, key))

        held_actions: set[str] = set()
        tapped_actions: set[str] = set()
        next_active_chords: set[str] = set()

        # 1) 先匹配双键组合（高优先级）
        for action_id, mod, key in chords:
            spec = ACTIONS_BY_ID[action_id]
            both_down = (mod in pressed) and (key in pressed)
            if both_down:
                self._modifier_used.add(mod)
                self._consumed_keys.add(key)
                next_active_chords.add(action_id)
                if spec.mode == "hold":
                    held_actions.add(action_id)
                elif action_id not in self._active_chords:
                    tapped_actions.add(action_id)

        self._active_chords = next_active_chords

        # 2) 再处理单键绑定
        for action_id, key in singles:
            spec = ACTIONS_BY_ID[action_id]
            if key in modifiers:
                # 作为修饰键的按钮：单独短按后在松开时触发（期间未参与组合才触发）
                if key in just_released and key not in self._modifier_used:
                    tapped_actions.add(action_id)
                continue

            if key in self._consumed_keys:
                continue

            if spec.mode == "hold":
                if key in pressed:
                    held_actions.add(action_id)
            else:
                if key in just_pressed:
                    tapped_actions.add(action_id)

        # 修饰键抬起后重置其已使用标记
        self._modifier_used -= just_released
        self._previous = pressed

        return ActionFrame(
            held_actions=frozenset(held_actions),
            tapped_actions=frozenset(tapped_actions),
            active_modifiers=frozenset(m for m in modifiers if m in pressed),
        )
