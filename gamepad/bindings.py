"""《星布谷地》全功能键位档案、组合键解析器（支持修饰键防误触）与自定义配置持久化。

覆盖游戏内全部 24 项键鼠布局：
- 移动 (WASD) 由左摇杆驱动，视角由右摇杆驱动；
- 其余 20 项基础操作与菜单快捷键全部支持单键或双键组合（如 LB/L1 + 方向键），
  支持用户点击功能后直接在手柄上按按键/组合键录制并保存到 bindings.json；
- DualSense 触控板四向滑动（上/下/左/右）独立绑定功能，默认对应 地图/相机/络米足迹/备忘录。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .model import Button


class BindingValidationError(ValueError):
    """改键配置存在不兼容冲突（例如把按住操作键同时作为组合键修饰键）。"""


class BindingSaveError(OSError):
    """改键配置写入磁盘失败。"""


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
    ActionSpec("sprint", "冲刺 / 取消冲刺", "core", "mouse_right", "鼠标右键", "tap", "l1"),
    ActionSpec("interact", "交互 / 拾取", "core", "F", "F", "hold", "south"),
    # 确认点击与交互(F)、跳跃(Space) 共用 A(south)：按一下 A 同时发 F + Space + 一次鼠标左键点击。
    # 注意：鼠标左键在游戏世界里就是「使用工具 / 抛竿」，与 use_tool(RT) 输出重合，
    # 装备鱼竿时按 A 和按 RT 都会抛竿。按用户最终决定，确认点击仍绑回 A。
    ActionSpec("confirm_click", "确认点击", "core", "mouse_left", "鼠标左键", "tap", "south"),
    # 跳跃/翻越归到 A 键：与交互(F)、确认点击(鼠标左键) 同键。
    ActionSpec("vault", "翻越", "core", "SPACE", "Space", "hold", "south"),
    ActionSpec("close_ui", "关闭当前界面", "core", "ESC", "Esc", "tap", "east"),
    ActionSpec("slow_walk", "慢走", "core", "LCTRL", "LeftCtrl", "hold", "l3"),
    ActionSpec("meal", "便携餐食", "core", "Z", "Z", "tap", "dpad_down"),
    ActionSpec("show_mouse", "显示鼠标", "core", "LALT", "Alt", "hold", "r3"),
    ActionSpec("stow_tool", "快速收起工具", "core", "R", "R", "tap", "back"),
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
    # 菜单光标导航：Back(Share) + 十字键发方向键↑↓←→，供背包/烹饪等网格 UI 一格格移动光标。
    # 单键十字键仍是地图/餐食/表情/相机；按住 Back 时单键被抑制，只发导航。
    # 一个功能允许多个等价组合键，用 '|' 分隔（见 normalize_chord / parse_chords）。
    ActionSpec("nav_up", "光标上", "nav", "NAV_UP", "↑", "hold", "back+dpad_up"),
    ActionSpec("nav_down", "光标下", "nav", "NAV_DOWN", "↓", "hold", "back+dpad_down"),
    ActionSpec("nav_left", "光标左", "nav", "NAV_LEFT", "←", "hold", "back+dpad_left"),
    ActionSpec("nav_right", "光标右", "nav", "NAV_RIGHT", "→", "hold", "back+dpad_right"),
    # 滚轮 = RB + 十字键：上/左向上滚，下/右向下滚（用户指定的四方向映射）。
    # RB 本身不再单键冲刺（冲刺改到 LB），因此 RB 专用于滚轮与组合修饰。
    ActionSpec("wheel_up", "滚轮上", "core", "WHEEL_UP", "滚轮↑", "hold", "r1+dpad_up|r1+dpad_left"),
    ActionSpec("wheel_down", "滚轮下", "core", "WHEEL_DOWN", "滚轮↓", "hold", "r1+dpad_down|r1+dpad_right"),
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
    """规范化触发键字符串（支持单键 'south'、双键组合 'l1+dpad_up'，空串表示未绑定）。

    一个动作可绑定多个等价组合，用 '|' 分隔（如 'r1+dpad_up|r1+dpad_left'）。
    每个别名独立规范化，去重后仍以 '|' 拼接。
    """
    if not chord:
        return ""
    aliases: list[str] = []
    for raw_alias in str(chord).split("|"):
        parts = [p.strip().lower() for p in raw_alias.split("+") if p.strip()]
        clean: list[str] = []
        for p in parts:
            if p in VALID_BUTTON_NAMES and p not in clean:
                clean.append(p)
            if len(clean) == 2:
                break
        normalized = "+".join(clean)
        if normalized and normalized not in aliases:
            aliases.append(normalized)
    return "|".join(aliases)


def chord_aliases(chord: str) -> frozenset[str]:
    """返回一条绑定覆盖的所有等价组合（用于检测多别名之间的占用冲突）。"""
    return frozenset(part for part in normalize_chord(chord).split("|") if part)


def chords_overlap(left: str, right: str) -> bool:
    """两条绑定是否包含同一个具体组合键。"""
    return bool(chord_aliases(left) & chord_aliases(right))


def parse_chord(chord: str) -> tuple[Button | None, Button] | None:
    """取第一个别名解析：'l1+dpad_up|r1+dpad_up' -> (L1, DPAD_UP)。

    保留旧调用约定（单一组合）；需要全部别名时用 parse_chords。
    """
    norms = [part for part in normalize_chord(chord).split("|") if part]
    if not norms:
        return None
    parts = norms[0].split("+")
    if len(parts) == 1:
        return (None, Button(parts[0]))
    return (Button(parts[0]), Button(parts[1]))


def parse_chords(chord: str) -> tuple[tuple[Button | None, Button], ...]:
    """解析全部等价组合键；未绑定时返回空元组。"""
    result: list[tuple[Button | None, Button]] = []
    for norm in (part for part in normalize_chord(chord).split("|") if part):
        parts = norm.split("+")
        if len(parts) == 1:
            result.append((None, Button(parts[0])))
        else:
            result.append((Button(parts[0]), Button(parts[1])))
    return tuple(result)


def validate_bindings(bindings: dict[str, str]) -> str | None:
    """校验改键映射语义，拒绝把按住动作按键同时作为组合键修饰键。"""
    modifier_chords: dict[Button, list[str]] = {}
    singles: list[tuple[str, Button]] = []
    for action_id, raw_chord in bindings.items():
        if action_id not in ACTIONS_BY_ID:
            continue
        for mod, key in parse_chords(raw_chord):
            if mod is not None:
                if action_id not in modifier_chords.setdefault(mod, []):
                    modifier_chords[mod].append(action_id)
            else:
                singles.append((action_id, key))

    for action_id, key in singles:
        spec = ACTIONS_BY_ID[action_id]
        if spec.mode == "hold" and key in modifier_chords:
            chord_id = modifier_chords[key][0]
            chord_name = ACTIONS_BY_ID[chord_id].name
            return (
                f"按键 {key.value} 已用于按住操作「{spec.name}」，"
                f"不能同时作为组合键「{chord_name}」的修饰键"
            )
    return None


def sanitize_incompatible_bindings(bindings: dict[str, str]) -> list[str]:
    """清理历史已保存数据中不兼容的按住/修饰键冲突，返回被清理的动作 ID 列表。"""
    cleared: list[str] = []
    modifier_chords: dict[Button, list[str]] = {}
    hold_singles: dict[Button, list[str]] = {}

    for action_id, raw_chord in bindings.items():
        if action_id not in ACTIONS_BY_ID:
            continue
        for mod, key in parse_chords(raw_chord):
            if mod is not None:
                if action_id not in modifier_chords.setdefault(mod, []):
                    modifier_chords[mod].append(action_id)
            elif ACTIONS_BY_ID[action_id].mode == "hold":
                hold_singles.setdefault(key, []).append(action_id)

    for btn, hold_ids in hold_singles.items():
        chord_ids = modifier_chords.get(btn)
        if not chord_ids:
            continue
        # 若按住操作本身是自定义改到默认修饰键（如 l1）上，而组合键仍是默认配置，则清理自定义按住项；
        # 否则清理把该按住键当修饰键的组合键。
        all_chords_default = all(
            normalize_chord(bindings.get(cid, "")) == DEFAULT_BINDINGS.get(cid, "")
            for cid in chord_ids
        )
        custom_holds = [
            hid for hid in hold_ids
            if normalize_chord(bindings.get(hid, "")) != DEFAULT_BINDINGS.get(hid, "")
        ]
        if all_chords_default and custom_holds:
            for hid in custom_holds:
                bindings[hid] = ""
                cleared.append(hid)
        else:
            for cid in chord_ids:
                bindings[cid] = ""
                cleared.append(cid)
    return cleared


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
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError, TypeError):
            return
        if not isinstance(raw, dict):
            return
        raw_bindings = raw.get("bindings")
        if isinstance(raw_bindings, dict):
            for action_id, chord in raw_bindings.items():
                if isinstance(action_id, str) and action_id in ACTIONS_BY_ID and isinstance(chord, str):
                    self.bindings[action_id] = normalize_chord(chord)
        raw_swipes = raw.get("touchpad_swipes")
        if isinstance(raw_swipes, dict):
            for direction in ("up", "down", "left", "right"):
                target = raw_swipes.get(direction)
                if isinstance(target, str) and (target == "" or target in ACTIONS_BY_ID):
                    self.touchpad_swipes[direction] = target
        sanitize_incompatible_bindings(self.bindings)

    def _write_atomic(self, bindings: dict[str, str], touchpad_swipes: dict[str, str]) -> None:
        if not self.path:
            return
        payload = {
            "bindings": bindings,
            "touchpad_swipes": touchpad_swipes,
        }
        encoded = json.dumps(payload, ensure_ascii=False, indent=2)
        tmp_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.path.parent,
                prefix=f".{self.path.name}.",
                suffix=".tmp",
                delete=False,
            ) as fh:
                tmp_path = fh.name
                fh.write(encoded)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, self.path)
            tmp_path = None
        except OSError as exc:
            if tmp_path is not None:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
            raise BindingSaveError(str(exc)) from exc

    def save(self) -> None:
        self._write_atomic(self.bindings, self.touchpad_swipes)

    def update(
        self,
        bindings_patch: dict[str, str] | None = None,
        touchpad_swipes_patch: dict[str, str] | None = None,
        *,
        persist: bool = True,
    ) -> dict:
        next_bindings = dict(self.bindings)
        next_swipes = dict(self.touchpad_swipes)

        if bindings_patch:
            for action_id, chord in bindings_patch.items():
                if action_id not in ACTIONS_BY_ID:
                    continue
                if not isinstance(chord, str):
                    raise BindingValidationError(f"按键绑定「{action_id}」必须为字符串")
                norm = normalize_chord(chord)
                # 若同一组合键已被其他功能占用，自动解除旧占用避免冲突
                if norm:
                    for other_id, other_chord in list(next_bindings.items()):
                        if other_id != action_id and other_chord and chords_overlap(norm, other_chord):
                            next_bindings[other_id] = ""
                next_bindings[action_id] = norm

        err = validate_bindings(next_bindings)
        if err is not None:
            raise BindingValidationError(err)

        if touchpad_swipes_patch:
            for direction, action_id in touchpad_swipes_patch.items():
                if direction in ("up", "down", "left", "right"):
                    if isinstance(action_id, str) and (action_id == "" or action_id in ACTIONS_BY_ID):
                        next_swipes[direction] = action_id

        if persist:
            self._write_atomic(next_bindings, next_swipes)

        self.bindings = next_bindings
        self.touchpad_swipes = next_swipes
        return self.as_dict()

    def reset(self, *, persist: bool = True) -> dict:
        next_bindings = dict(DEFAULT_BINDINGS)
        next_swipes = dict(DEFAULT_TOUCHPAD_SWIPES)
        if persist:
            self._write_atomic(next_bindings, next_swipes)
        self.bindings = next_bindings
        self.touchpad_swipes = next_swipes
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
            for mod, key in parse_chords(raw_chord):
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
                if spec.mode == "hold":
                    # 按住动作绝不转为松手点按；未参与组合键时按住期间保持 held
                    if key in pressed and key not in self._modifier_used:
                        held_actions.add(action_id)
                else:
                    # 作为修饰键的短按动作：单独短按后在松开时触发（期间未参与组合才触发）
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
