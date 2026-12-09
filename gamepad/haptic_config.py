"""DualSense 触觉反馈配置：开关、强度、频率与触发动作集合，持久化到 haptics.json。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

from .bindings import ACTIONS_BY_ID


def _default_store_path() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "haptics.json"
    return Path(__file__).resolve().parent.parent / "haptics.json"


DEFAULT_HAPTIC_PATH = _default_store_path()

# 旧版「动作 -> 震动」触发集合。默认留空：A 键同时代表交互/确认/跳跃，
# 若按动作触发就会「一按 A 就震」。现在改由 haptic_runtime 按游戏情境判定事件。
DEFAULT_TRIGGER_ACTIONS: frozenset[str] = frozenset()

# 按游戏情境区分的触觉事件；strength 为事件相对强度，还会乘以上方主强度。
# 钓鱼反馈只认真实的游戏事件（由 game_events 注入）和 RT 收线输入，不靠 A 键猜测。
EVENT_DEFAULTS: dict[str, dict] = {
    "jump":         {"enabled": True, "strength": 0.85, "label": "跳跃 / 翻越（下沉感）"},
    "fish_nibble":  {"enabled": True, "strength": 0.30, "label": "鱼试探咬钩（轻震一下）"},
    "fish_hooked":  {"enabled": True, "strength": 1.00, "label": "鱼上钩（猛震一下）"},
    "fish_reel":    {"enabled": True, "strength": 0.40, "label": "RT 收鱼线（扳机随张力震动）"},
    "insect_grip":  {"enabled": True, "strength": 0.55, "label": "捕捉昆虫（扳机线性震动）"},
    "footstep":     {"enabled": True, "strength": 0.30, "label": "跑步步伐（随步频震动）"},
}

# 震动功能已按用户要求整体停用：默认关闭，且 daemon 主循环不再调用触觉运行时。
DEFAULTS = {
    "enabled": False,
    "rumble_strength": 0.75,
    "trigger_enabled": True,
    "trigger_strength": 0.60,
    "trigger_frequency": 40,
    "duration": 0.18,
    # 当前 RT 工具情境。游戏状态尚未接入时由用户选择，避免把钓鱼和捕虫混成一件事。
    "active_tool": "fish",
    # 无视觉/内存张力输入时，用 RT 按住时间估算鱼线张力：上升/衰减秒数。
    "line_tension_rise": 6.0,
    "line_tension_fall": 2.0,
    "trigger_actions": sorted(DEFAULT_TRIGGER_ACTIONS),
    "events": {name: dict(cfg) for name, cfg in EVENT_DEFAULTS.items()},
}


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))


class HapticStore:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or DEFAULT_HAPTIC_PATH
        self.config: dict = dict(DEFAULTS)
        # DEFAULTS['events'] 是嵌套 dict：必须深拷贝一层，否则 update() 会修改模块级
        # 默认值，造成跨实例污染（关闭一个事件会波及之后新建的所有 store）。
        self.config["events"] = {name: dict(cfg) for name, cfg in DEFAULTS["events"].items()}
        self.config["trigger_actions"] = list(DEFAULT_TRIGGER_ACTIONS)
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
        self.update(raw, persist=False)

    def update(self, patch: dict, *, persist: bool = True) -> dict:
        if not isinstance(patch, dict):
            return self.as_dict()
        cfg = self.config
        if "enabled" in patch:
            cfg["enabled"] = bool(patch["enabled"])
        if "trigger_enabled" in patch:
            cfg["trigger_enabled"] = bool(patch["trigger_enabled"])
        for key, lo, hi in (
            ("rumble_strength", 0.0, 1.0),
            ("trigger_strength", 0.0, 1.0),
            ("duration", 0.03, 1.0),
        ):
            if key in patch:
                try:
                    cfg[key] = round(_clamp(float(patch[key]), lo, hi), 3)
                except (TypeError, ValueError):
                    pass
        if "trigger_frequency" in patch:
            try:
                cfg["trigger_frequency"] = int(round(_clamp(float(patch["trigger_frequency"]), 1, 255)))
            except (TypeError, ValueError):
                pass
        if "active_tool" in patch and patch["active_tool"] in ("fish", "insect"):
            cfg["active_tool"] = patch["active_tool"]
        for key, lo, hi in (
            ("line_tension_rise", 0.5, 30.0),
            ("line_tension_fall", 0.2, 20.0),
        ):
            if key in patch:
                try:
                    cfg[key] = round(_clamp(float(patch[key]), lo, hi), 2)
                except (TypeError, ValueError):
                    pass
        if "trigger_actions" in patch and isinstance(patch["trigger_actions"], (list, tuple)):
            cfg["trigger_actions"] = sorted({a for a in patch["trigger_actions"] if isinstance(a, str) and a in ACTIONS_BY_ID})
        if "events" in patch and isinstance(patch["events"], dict):
            events = cfg.setdefault("events", {})
            for name, defaults in EVENT_DEFAULTS.items():
                incoming = patch["events"].get(name)
                if not isinstance(incoming, dict):
                    continue
                entry = events.setdefault(name, dict(defaults))
                if "enabled" in incoming:
                    entry["enabled"] = bool(incoming["enabled"])
                if "strength" in incoming:
                    try:
                        entry["strength"] = round(_clamp(float(incoming["strength"]), 0.0, 1.0), 3)
                    except (TypeError, ValueError):
                        pass
        if persist:
            self.save()
        return self.as_dict()

    def reset(self, *, persist: bool = True) -> dict:
        self.config = dict(DEFAULTS)
        self.config["trigger_actions"] = list(DEFAULT_TRIGGER_ACTIONS)
        self.config["events"] = {name: dict(cfg) for name, cfg in EVENT_DEFAULTS.items()}
        if persist:
            self.save()
        return self.as_dict()

    def as_dict(self) -> dict:
        events = self.config.get("events") or {}
        return {
            "enabled": self.config["enabled"],
            "rumble_strength": self.config["rumble_strength"],
            "trigger_enabled": self.config["trigger_enabled"],
            "trigger_strength": self.config["trigger_strength"],
            "trigger_frequency": self.config["trigger_frequency"],
            "duration": self.config["duration"],
            "active_tool": self.config.get("active_tool", "fish"),
            "line_tension_rise": self.config.get("line_tension_rise", 6.0),
            "line_tension_fall": self.config.get("line_tension_fall", 2.0),
            "trigger_actions": sorted(self.config["trigger_actions"]),
            "events": {name: dict(events.get(name, cfg)) for name, cfg in EVENT_DEFAULTS.items()},
            "event_labels": {name: cfg["label"] for name, cfg in EVENT_DEFAULTS.items()},
            "supported": True,  # PC 端原生 HID；实际可用性由设备连接决定
        }

    def event_config(self, name: str) -> dict:
        """取某个情境事件的开关与最终强度（主强度 × 事件强度）。"""
        default = EVENT_DEFAULTS.get(name, {"enabled": False, "strength": 0.0})
        entry = (self.config.get("events") or {}).get(name, default)
        return {
            "enabled": bool(self.config["enabled"] and entry.get("enabled", default["enabled"])),
            "strength": round(
                _clamp(float(entry.get("strength", default["strength"])), 0.0, 1.0)
                * float(self.config["rumble_strength"]), 3
            ),
        }

    def should_fire(self, action_ids) -> bool:
        if not self.config["enabled"]:
            return False
        return bool(set(action_ids) & set(self.config["trigger_actions"]))

    def save(self) -> None:
        if not self.path:
            return
        encoded = json.dumps(self.as_dict(), ensure_ascii=False, indent=2)
        tmp_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self.path.parent,
                prefix=f".{self.path.name}.", suffix=".tmp", delete=False,
            ) as fh:
                tmp_path = fh.name
                fh.write(encoded)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, self.path)
            tmp_path = None
        except OSError:
            if tmp_path is not None:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

    def manual_feedback(self) -> dict:
        """构造一次手动测试用的参数（供 API / UI 使用）。"""
        cfg = self.config
        return {
            "rumble": cfg["rumble_strength"] if cfg["enabled"] else 0.0,
            "trigger_strength": cfg["trigger_strength"] if (cfg["enabled"] and cfg["trigger_enabled"]) else 0.0,
            "trigger_frequency": cfg["trigger_frequency"],
            "duration": cfg["duration"],
        }
