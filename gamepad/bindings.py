"""《星布谷地》全功能键位档案、组合键解析器（支持修饰键防误触）与自定义配置持久化。

覆盖游戏内键鼠布局与实机补充键位（动作档案共 30 项）：
- 移动 (WASD) 由左摇杆驱动，视角由右摇杆驱动；
- 其余基础操作、菜单快捷键与补充键位全部支持单键或双键组合（如 LB/L1 + 方向键），
  支持用户点击功能后直接在手柄上按按键/组合键录制并保存到 bindings.json；
- DualSense 触控板四向滑动（上/下/左/右）独立绑定功能，默认对应 地图/相机/络米足迹/备忘录；
- 同一物理键支持短按 / 长按两用（十字键↑ 短按地图、长按表情），阈值 LONG_PRESS_SECONDS。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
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

# 长按判定阈值（秒）：同一物理键上「短按 tap」与「长按 long」的分界。
# 游戏本体也有「长按触发阈值(秒)」配置（global-metadata.dat 明文），但本地读不到具体值，
# 取 0.35s 作为手柄侧默认值；改这里即可整体调整手感。
LONG_PRESS_SECONDS = 0.35

VALID_BUTTON_NAMES: frozenset[str] = frozenset(b.value for b in Button)


@dataclass(frozen=True)
class ActionSpec:
    """一个可绑定的游戏内功能。"""

    id: str
    name: str
    group: str          # "core" | "menu"
    output: str         # "mouse_left" | "mouse_right" | 键盘键名（对应 sink.VK）
    key_label: str      # 展示给用户的游戏内原键鼠标签
    mode: str           # "hold"（按住生效） | "tap"（点按触发） | "long"（长按阈值后持续生效）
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


# 游戏内设置截图的 20 个可绑定操作（+ 左摇杆 WASD 共 24 项）、滚轮扩展 2 项，
# 再加实机截图与用户补充的 7 项键位（F2/F3/K/T/1/2/3），共 30 项动作。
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
    ActionSpec("vault", "翻越 / 跳跃", "core", "SPACE", "Space", "hold", "south"),
    # 手机 / 退出 / 取消 三语义叠加在 B(○)：close_ui 与 phone 输出同为 ESC，
    # 同帧只发一次 Esc，由游戏当前状态决定关界面还是开手机（用户指定的叠加）。
    ActionSpec("close_ui", "关闭当前界面 / 取消", "core", "ESC", "Esc", "tap", "east"),
    # 慢走按住 RB(R1)：RB 一键三态 —— 短按松开=星海唤舟(F3)、按住超过
    # LONG_PRESS_SECONDS=慢走(LCTRL)、RB+十字键=滚轮。复用与「十字键↑ 短按地图 /
    # 长按表情」相同的短按/长按两用机制：慢走为 long、F3 为 tap，组合键触发时
    # 由 _modifier_used 抑制两者，三者互不冲突。
    ActionSpec("slow_walk", "慢走", "core", "LCTRL", "LeftCtrl", "long", "r1"),
    # 十字键↓ 绑回 Z（按用户决定）。Z 在游戏里按时长区分两个功能：短按=便携餐食，
    # 长按=在背包里加餐，因此必须是 hold（按住期间持续发 Z），否则长按无法生效。
    ActionSpec("meal", "便携餐食", "core", "Z", "Z", "hold", "dpad_down"),
    ActionSpec("show_mouse", "显示鼠标", "core", "LALT", "Alt", "hold", "r3"),
    ActionSpec("stow_tool", "快速收起工具", "core", "R", "R", "tap", "back"),
    # ---- 菜单快捷键 ----
    ActionSpec("tool_wheel", "工具环", "menu", "TAB", "Tab", "hold", "l2"),
    ActionSpec("bag", "背包", "menu", "E", "E", "tap", "west"),
    ActionSpec("phone", "手机", "menu", "ESC", "Esc", "tap", "east"),
    # 十字键↑ 一键两用：短按=地图(M)、长按=表情动作(Q)。两者共用同一物理键，
    # 由 ChordResolver 按 LONG_PRESS_SECONDS 区分；短按 map 改在松开帧触发，
    # 长按 emote 达到阈值后作为 hold 持续发 Q，且不再补发地图。
    ActionSpec("map", "地图", "menu", "M", "M", "tap", "dpad_up"),
    ActionSpec("camera", "相机", "menu", "C", "C", "tap", "dpad_right"),
    ActionSpec("emote", "表情动作", "menu", "Q", "Q", "long", "dpad_up"),
    ActionSpec("starbay", "星湾", "menu", "X", "X", "tap", "l1+dpad_up"),
    ActionSpec("guidebook", "生活指南", "menu", "G", "G", "tap", "l1+dpad_down"),
    ActionSpec("lomi_trace", "络米足迹", "menu", "L", "L", "tap", "l1+dpad_left"),
    ActionSpec("memo", "备忘录", "menu", "J", "J", "tap", "l1+dpad_right"),
    ActionSpec("chat", "聊天打字", "menu", "ENTER", "Enter", "tap", "l1+north"),
    # 一个功能允许多个等价组合键，用 '|' 分隔（见 normalize_chord / parse_chords）。
    # 滚轮 = RB + 十字键：上/左向上滚，下/右向下滚（用户指定的四方向映射）。
    # RB 本身不再单键冲刺（冲刺改到 LB），因此 RB 专用于滚轮与组合修饰。
    ActionSpec("wheel_up", "滚轮上", "core", "WHEEL_UP", "滚轮↑", "hold", "r1+dpad_up|r1+dpad_left"),
    ActionSpec("wheel_down", "滚轮下", "core", "WHEEL_DOWN", "滚轮↓", "hold", "r1+dpad_down|r1+dpad_right"),
    # ---- 实机补充 7 项（用户指定的单键 / 叠加方案，不含 Menu/Back 组合键）----
    # 四个面板全部落在单键上：Y/△=K、Menu=F2、RB 单键=F3、十字键←=T。
    # phone 已叠加到 B(○) 并腾出 Menu；RB 单键 tap 与 RB 修饰层共存：
    # 短按 RB 松开时触发 F3，按住 RB 参与滚轮/组合时由 _modifier_used 抑制。
    # 十字键↓ 已按用户要求让回便携餐食(Z)，T 从 ↓ 移到腾出来的 ←。
    ActionSpec("activity_center", "活动中心", "menu", "F2", "F2", "tap", "start"),
    ActionSpec("star_sea", "星海唤舟", "menu", "F3", "F3", "tap", "r1"),
    ActionSpec("planet_build", "星球建设", "menu", "K", "K", "tap", "north"),
    ActionSpec("precision_plant", "精准种植 / 种植模式切换", "menu", "T", "T", "tap", "dpad_left"),
    # 种植三动作走 LB(L1) + X/A/B（PS: □/×/○）；三个面键的单键语义由 ChordResolver
    # 的 _consumed_keys 抑制，按 LB+A 不会同时发出 F / Space / 鼠标左键。
    ActionSpec("dig_soil", "挖土（种植模式）", "core", "1", "1", "tap", "l1+west"),
    ActionSpec("sow_seed", "撒种（种植模式）", "core", "2", "2", "tap", "l1+south"),
    ActionSpec("water_crop", "浇水（种植模式）", "core", "3", "3", "tap", "l1+east"),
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
    """校验改键映射语义。

    1. 用户把「按住型(hold)动作」自定义成组合键修饰键时拒绝 —— 这类配置
       容易在按住时误触发持续动作，是历史遗留的保守保护。
    2. 同一个双键组合被两个动作占用时拒绝（真冲突）。

    注意：long 型动作不受 (1) 限制。它带短按/长按阈值，ChordResolver 会用
    _modifier_used 在组合键触发时抑制该键的单键动作，因此 RB 可以合法地
    一键三态（短按 F3 / 按住慢走 / RB+十字键滚轮）。单键多动作的「叠加」
    （如 south 同时是交互/跳跃/确认）也始终合法。
    """
    modifier_chords: dict[Button, list[str]] = {}
    singles: list[tuple[str, Button]] = []
    occupied: dict[str, str] = {}
    for action_id, raw_chord in bindings.items():
        if action_id not in ACTIONS_BY_ID:
            continue
        for mod, key in parse_chords(raw_chord):
            if mod is not None:
                if action_id not in modifier_chords.setdefault(mod, []):
                    modifier_chords[mod].append(action_id)
            else:
                singles.append((action_id, key))
        for alias in chord_aliases(raw_chord):
            if "+" not in alias:
                continue
            other = occupied.get(alias)
            if other and other != action_id:
                return (
                    f"组合键 {alias} 同时被「{ACTIONS_BY_ID[other].name}」"
                    f"和「{ACTIONS_BY_ID[action_id].name}」占用"
                )
            occupied[alias] = action_id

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
    """清理历史存档中不兼容的「hold 单键被当组合键修饰键」配置，返回被清理的动作 ID 列表。

    long 型动作不在此列：RB 的「短按 F3 / 按住慢走 / RB+十字键滚轮」三态是
    合法设计，ChordResolver 用 _modifier_used 隔离，不应被清理。
    """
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
    4. 若先松开修饰键、后松开触发键，触发键在彻底抬起前保持被消费状态，绝不误触发单键功能；
    5. 同一物理键可同时绑定 tap 与 long：短按松开触发 tap，按住超过 LONG_PRESS_SECONDS
       后 long 动作作为 hold 持续生效，且不再补发 tap（十字键↑ = 短按地图 / 长按表情）。
    """

    def __init__(self) -> None:
        self._previous: frozenset[Button] = frozenset()
        self._modifier_used: set[Button] = set()
        self._consumed_keys: set[Button] = set()
        self._active_chords: set[str] = set()
        self._active_chord_keys: set[tuple[str, Button, Button]] = set()
        self._pressed_at: dict[Button, float] = {}
        self._long_active: set[Button] = set()
        # 组合键作为完整逻辑输入的长按计时（M2）：key 为 (action_id, mod, key)，
        # 记录组合「全部成员都按下」的时刻，避免刚按下就误触发长按/点按。
        self._chord_started_at: dict[tuple[str, Button, Button], float] = {}
        self._chord_long_done: set[tuple[str, Button, Button]] = set()

    def reset(self) -> None:
        self._previous = frozenset()
        self._modifier_used.clear()
        self._consumed_keys.clear()
        self._active_chords.clear()
        self._active_chord_keys.clear()
        self._pressed_at.clear()
        self._long_active.clear()
        self._chord_started_at.clear()
        self._chord_long_done.clear()

    def step(
        self,
        pressed: frozenset[Button],
        bindings: dict[str, str],
        now: float | None = None,
    ) -> ActionFrame:
        ts = time.monotonic() if now is None else now
        just_pressed = pressed - self._previous
        just_released = self._previous - pressed

        # 松开帧之前的快照：用于抑制「松开时补发单键 tap」。
        # 组合键消费标记与长按标记都必须保留到本帧判定结束后再清理。
        consumed_snapshot = set(self._consumed_keys)
        long_active_snapshot = set(self._long_active)

        self._consumed_keys -= just_released
        for btn in just_pressed:
            self._pressed_at[btn] = ts
        for btn in just_released:
            self._pressed_at.pop(btn, None)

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

        # 与 long 动作共用同一物理键的 tap 动作，改到「短按松开」时才触发。
        long_keys: set[Button] = {
            key for action_id, key in singles
            if ACTIONS_BY_ID[action_id].mode == "long"
        }

        held_actions: set[str] = set()
        tapped_actions: set[str] = set()
        next_active_chords: set[str] = set()

        # 1) 先匹配双键组合（高优先级）
        # 组合键是完整逻辑输入：从「所有成员都按下」那帧起算时长，而不是
        # 某个成员单独按下的时刻。这样先按 LB 再按 A、或先按 A 再按 LB，
        # 计时起点一致（M2）。long 模式组合必须达到阈值才触发，短按在松开时
        # 补一次点按；绝不在刚按下的第一帧就错误触发点按或长按。
        chord_down_now: set[tuple[str, Button, Button]] = set()
        for action_id, mod, key in chords:
            spec = ACTIONS_BY_ID[action_id]
            ck = (action_id, mod, key)
            both_down = (mod in pressed) and (key in pressed)
            if both_down:
                chord_down_now.add(ck)
                self._modifier_used.add(mod)
                self._consumed_keys.add(key)
                next_active_chords.add(action_id)
                if ck not in self._chord_started_at:
                    # 组合刚成立（成员此前未全部按下）：以本帧为计时起点
                    self._chord_started_at[ck] = ts
                    self._chord_long_done.discard(ck)
                started = self._chord_started_at[ck]
                if spec.mode == "hold":
                    held_actions.add(action_id)
                elif spec.mode == "long":
                    if ts - started >= LONG_PRESS_SECONDS:
                        held_actions.add(action_id)
                        self._chord_long_done.add(ck)
                    # 未达阈值：既不点按也不长按，等松开帧补点按
                else:  # tap：组合按下即触发一次（保持既有语义）
                    if ck not in self._active_chord_keys:
                        tapped_actions.add(action_id)
            else:
                # 组合已释放：long 组合若曾成立但未达长按阈值，按短按补一次点按。
                if ck in self._chord_started_at:
                    if (
                        spec.mode == "long"
                        and ck not in self._chord_long_done
                        and any(m in just_released for m in (mod, key))
                    ):
                        tapped_actions.add(action_id)
                    self._chord_started_at.pop(ck, None)
                    self._chord_long_done.discard(ck)

        # 记录本帧实际按住的组合键身份，供下一帧 tap 组合判断「是否刚成立」
        self._active_chord_keys = chord_down_now
        self._active_chords = next_active_chords

        # 2) 再处理单键绑定
        for action_id, key in singles:
            spec = ACTIONS_BY_ID[action_id]

            if spec.mode == "long":
                # 长按达到阈值后作为 hold 持续生效，直到松开；期间该键若被用作
                # 组合键修饰键（如 RB+十字键滚轮）则让位给组合键，不触发长按。
                started = self._pressed_at.get(key)
                if (
                    started is not None
                    and key in pressed
                    and key not in self._consumed_keys
                    and key not in self._modifier_used
                    and ts - started >= LONG_PRESS_SECONDS
                ):
                    held_actions.add(action_id)
                    self._long_active.add(key)
                continue

            if spec.mode == "tap" and key in long_keys:
                # 短按松开且本次按住期间未触发过长按 / 未被组合键消费，才补发 tap。
                if (
                    key in just_released
                    and key not in long_active_snapshot
                    and key not in consumed_snapshot
                    and key not in self._consumed_keys
                    and key not in self._modifier_used
                ):
                    tapped_actions.add(action_id)
                continue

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

        # 修饰键 / 长按标记在抬起后重置（须放在单键判定之后）
        self._modifier_used -= just_released
        self._long_active -= just_released
        self._previous = pressed

        return ActionFrame(
            held_actions=frozenset(held_actions),
            tapped_actions=frozenset(tapped_actions),
            active_modifiers=frozenset(m for m in modifiers if m in pressed),
        )
