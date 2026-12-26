"""魔派赤兔系列：只做名称级识别与保守适配，绝不编造 VID/PID。

公开资料能确认赤兔 / 赤兔 2 系列存在 Switch / PC 多模式版本与数字微动扳机，
但没有可靠的官方 VID/PID 与协议表。因此：
- 只用产品名关键词识别；不按 VID/PID 猜测，更不会把通用 Xbox 360 设备认成赤兔。
- 未识别时保留通用 XInput / HID / DirectInput 路径。
- 用户可在设备预设里手动选择赤兔预设，参数只影响扳机防抖与震动输出策略。
"""
from __future__ import annotations

CHITU_PID = "mobapad_chitu"

# 名称关键词按“紧凑串”匹配（去空格、连字符、大小写），覆盖中英文型号写法。
CHITU_MODEL_MARKERS = (
    "chitu2lite", "chitu2", "chituhd", "chitu", "mobapadprohd",
    "赤兔2lite", "赤兔2", "赤兔hd", "赤兔",
)

# 这些是 Windows XUSB 驱动常见的通用名，不能因为 VID 是第三方就当作赤兔。
_GENERIC_NAMES = (
    "xbox360controller", "xboxone", "xboxseries", "xboxgamecontroller",
    "genericxboxcontroller", "controller", "gamepad", "xinputcontroller",
)

# 赤兔无线扳机防抖：只提高"连续低值确认帧数"，不改按下阈值，
# 以免破坏半按 / 数字扳机和既有手柄手感。
CHITU_TRIGGER_RELEASE_FRAMES = 3
CHITU_TRIGGER_MIN_HOLD = 0.10


def _compact(name: str) -> str:
    return "".join(ch for ch in (name or "").casefold() if ch.isalnum())


def is_mobapad_chitu(name: str, vid: int = 0, pid: int = 0) -> bool:
    """名称级识别。VID/PID 仅保留接口，绝不参与判定。"""
    compact = _compact(name)
    if not compact:
        return False
    if any(marker.casefold() in compact for marker in _GENERIC_NAMES) and not any(
        marker.casefold() in compact for marker in CHITU_MODEL_MARKERS
    ):
        return False
    return any(marker.casefold() in compact for marker in CHITU_MODEL_MARKERS)


def chitu_display_name(name: str) -> str:
    compact = _compact(name)
    if "chitu2lite" in compact or "赤兔2lite" in compact:
        return "魔派 赤兔 2 Lite"
    if "chitu2" in compact or "赤兔2" in compact:
        return "魔派 赤兔 2"
    if "mobapadprohd" in compact or "chituhd" in compact or "赤兔hd" in compact:
        return "魔派 赤兔 HD"
    return "魔派 赤兔系列"


def chitu_engine_patch() -> dict:
    """返回只作用于扳机释放确认的 EngineConfig 补丁。"""
    return {
        "trigger_release_frames": CHITU_TRIGGER_RELEASE_FRAMES,
        "trigger_min_hold": CHITU_TRIGGER_MIN_HOLD,
    }


def chitu_trigger_policy() -> dict:
    """向 UI / 报告暴露的赤兔保守策略描述。"""
    return {
        "preset": CHITU_PID,
        "source": "name-only",
        "vidPidUsed": False,
        "releaseFrames": CHITU_TRIGGER_RELEASE_FRAMES,
        "minHoldSeconds": CHITU_TRIGGER_MIN_HOLD,
        "switchRumble": "仅在协议确认为 Switch 兼容模式时启用",
        "adaptiveTrigger": False,
        "directInputRumble": "按设备实际能力决定，默认关闭",
    }
