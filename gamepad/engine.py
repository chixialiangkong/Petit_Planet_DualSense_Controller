"""把原始手柄状态归一化为「意图」，处理死区、扳机阈值、灵敏度与按键边沿。

这一层只关心手柄本身：左摇杆是移动、右摇杆是视角、面键是动作。
支持在界面中实时微调死区、视角灵敏度、Y 轴反转与任天堂确认键习惯。
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
import sys
import tempfile
from pathlib import Path

from .model import Button, Kind, Reading
from .storage_paths import persistent_path

DEADZONE_LEFT = 0.18
DEADZONE_RIGHT = 0.12
# 右摇杆轻量级轴向微噪声滤波参数（不改变全局死区 DEADZONE_RIGHT 与平滑系数）：
# - 仅在极窄微带 [0.009, 0.032] 内做 C1 平滑过渡，滤除 1-bit（127/128 = ±0.0039..±0.0079）量化噪声；
# - 超过 0.032（如轻推微调 X=0.65, Y=0.045）精确恒等输出，避免方向漂移或轴向磁吸；
# - 默认关闭震动驱动的动态轴向死区（AXIAL_MAX_RUMBLE_BOOST = 0.0），确保相同稳定摇杆输入
#   不随震动强度产生方向偏移（2.0.9 A/B 回归修复）。
AXIAL_BASE_THRESHOLD = 0.009
AXIAL_BLEND_CEIL = 0.032
AXIAL_MAX_RUMBLE_BOOST = 0.0
AXIAL_RUMBLE_ACTIVE_FLOOR = 0.05
AXIAL_RELEASE_DECAY_SEC = 0.20
SPRINT_THRESHOLD = 0.88
TRIGGER_THRESHOLD = 0.35
# 扳机松开阈值：低于按下阈值形成迟滞窗口。飞智沙漠狐等线性扳机在按到一半时
# 回报值会在 0.35 附近抖动，单一阈值会让 L2/R2 被反复按下/松开，hold 型动作
# （工具环 Tab）随之快速开关循环。松手要跌到更低的值才算，window 内保持原状态。
TRIGGER_RELEASE = 0.20
# 扳机按下后的最小保持时间（秒）：期间即使回报值掉到松开阈值以下也不放开，
# 过滤接触抖动 / 回报瞬时丢帧造成的假松开。
TRIGGER_MIN_HOLD = 0.08
# 持续按住期间松开确认所需的连续低值帧数。单帧归零 / 蓝牙瞬时丢包不再立即松手，
# 必须连续 N 帧都低于松开阈值才确认真实松开。默认 2 帧（120Hz 下约 17ms），
# 既滤掉偶发单帧抖动，又不会带来可感知的操作延迟；真实松手在 2 帧内可靠释放。
# 魔派赤兔等无线扳机可通过设备预设提高到 3-4 帧（见 mobapad_chitu.py）。
TRIGGER_RELEASE_FRAMES = 2
TRIGGER_RELEASE_FRAMES_MIN = 1
TRIGGER_RELEASE_FRAMES_MAX = 8
# 迟滞窗口最小间隔与松开阈值下限：按下阈值最低只能调到 TRIGGER_MIN_THRESHOLD，
# 保证「松开阈值 = min(阈值-间隔, ...)」仍落在自身下限之上。若允许阈值低到
# 0.10，联动结果会被压成 0.0，而线性扳机松手后普遍残留 0.00x 的底噪，
# value <= 0.0 永不成立，扳机就会粘死在按下态（工具环无法关闭）。
HYSTERESIS_GAP = 0.10
TRIGGER_MIN_THRESHOLD = 0.12
TRIGGER_RELEASE_FLOOR = 0.02
TRIGGER_RELEASE_CEIL = 0.80


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(value)))


def _num(value, current: float, lo: float, hi: float) -> float:
    """数值型配置项钳制：非数字（手改 config.json / 异常请求体）保持原值绝不上抛。

    ConfigStore.load 与 /api/config 共用这条路径。早先只包住了 json.loads，
    一旦文件里写着 {"trigger_threshold": "abc"} 或 null，float() 抛出的
    ValueError / TypeError 会穿透到 Daemon.__init__，整个程序启动即崩。
    """
    try:
        return _clamp(value, lo, hi)
    except (TypeError, ValueError):
        return float(current)


def _cap_trigger_release(release: float, threshold: float) -> float:
    """把松开阈值压进「按下阈值 - 迟滞间隔」以内，同时守住自身下限。

    没有下限那一步时，按下阈值调到最低 0.12 会让松开阈值被算成 0.02，再往低
    就会被 bypass 成 0.0；线性扳机松手后的微弱底噪（约 0.00x）永远不满足
    value <= 0.0，扳机就粘死在按下态、工具环关不掉。
    """
    capped = round(min(float(release), round(float(threshold) - HYSTERESIS_GAP, 2)), 2)
    return max(TRIGGER_RELEASE_FLOOR, min(TRIGGER_RELEASE_CEIL, capped))


@dataclass
class EngineConfig:
    """可在工作台实时调节的手柄手感与目标窗口参数。"""

    deadzone_left: float = DEADZONE_LEFT
    deadzone_right: float = DEADZONE_RIGHT
    sprint_threshold: float = SPRINT_THRESHOLD
    trigger_threshold: float = TRIGGER_THRESHOLD
    trigger_release: float = TRIGGER_RELEASE
    trigger_min_hold: float = TRIGGER_MIN_HOLD
    # 松开确认的连续低值帧数（赤兔无线防抖）；1 = 立即松开，兼容旧行为。
    trigger_release_frames: int = TRIGGER_RELEASE_FRAMES
    look_sensitivity: float = 1.0
    # 右摇杆非线性响应曲线指数：1.0=线性，1.8=轻推细腻、满推快速转身。
    look_curve: float = 1.8
    # 右摇杆一阶指数平滑系数（0.0=关闭，0.35≈14ms 低延迟平滑，滤除蓝牙拍频抖动）。
    look_smoothing: float = 0.35
    # R3 全局鼠标模式下的光标速度倍率（与 3D 转视角独立调节，移动光标更精准）。
    mouse_mode_sensitivity: float = 0.75
    # 右上角场景按钮的屏幕比例无关锚点（以客户区右边缘/上边缘按高度 H 归一化，适配 16:9/16:10/21:9）。
    context_button_right_h: float = 0.6048
    context_button_top_h: float = 0.035
    invert_y: bool = False
    nintendo_confirm_east: bool = False
    target_any_window: bool = False
    touchpad_sensitivity: float = 1.0
    # 切到触控板鼠标模式时自动按住 Alt 显现游戏内光标（默认开启）。
    # 游戏平时隐藏鼠标光标：不显现则触控板滑动看不到指针、轻点也点不中 UI。
    # 仅对 DualSense 生效（见 Daemon._auto_show_mouse_hold），开关保留可手动关闭。
    auto_alt_mouse_mode: bool = True
    # 手持工具（RT/R2 按住）时，抑制 A/× 的「确认点击」鼠标左键点击。
    # 游戏里鼠标左键 = 使用工具；手持工具时按 A 本意是跳跃/翻越/交互，
    # 但叠加的确认点击会被游戏判定成「使用工具」，导致拿着鱼竿/锄头无法跳跃。
    # 捕虫网/赶海钳本身允许持有跳跃，抑制左键点击对它们无副作用（工具使用走 RT）。
    # 关掉此开关可恢复旧行为（手持工具时按 A 也会抛竿/使用工具）。
    suppress_click_while_tool: bool = True
    # 兼容选项（默认关闭 = 严格防误触）：仅在用户明确开启时，才允许凭 Windows
    # GetCursorInfo 光标可见状态在静止非建造探索态放行 A 键确认点击；
    # 默认关闭时，正常探索与砍树期间按 A 只发 F + Space，绝不凭系统光标可见就绕过保护。
    allow_cursor_visible_a_click: bool = False
    # 老配置的 menu_navigation=False 继续控制背包，独立开启对话识别。
    dialog_navigation: bool = True
    menu_navigation: bool = False

    def update(self, patch: dict) -> dict:
        # 所有数值项都走 _num：坏 config.json 或异常请求体里的非数字值只会保留
        # 原值，绝不把 ValueError / TypeError 抛给调用方（启动即崩的根因）。
        if "deadzone_left" in patch:
            self.deadzone_left = round(_num(patch["deadzone_left"], self.deadzone_left, 0.04, 0.45), 2)
        if "deadzone_right" in patch:
            self.deadzone_right = round(_num(patch["deadzone_right"], self.deadzone_right, 0.04, 0.45), 2)
        if "sprint_threshold" in patch:
            self.sprint_threshold = round(_num(patch["sprint_threshold"], self.sprint_threshold, 0.60, 0.99), 2)
        if "trigger_threshold" in patch:
            self.trigger_threshold = round(
                _num(patch["trigger_threshold"], self.trigger_threshold,
                     TRIGGER_MIN_THRESHOLD, 0.85),
                2,
            )
            # 松开阈值始终低于按下阈值，留足迟滞窗口（至少 HYSTERESIS_GAP），
            # 防止用户把两个阈值调成一样又回到抖动问题。
            self.trigger_release = _cap_trigger_release(self.trigger_release, self.trigger_threshold)
        if "trigger_release" in patch:
            self.trigger_release = _cap_trigger_release(
                _num(patch["trigger_release"], self.trigger_release,
                     TRIGGER_RELEASE_FLOOR, TRIGGER_RELEASE_CEIL),
                self.trigger_threshold,
            )
        if "trigger_min_hold" in patch:
            self.trigger_min_hold = round(_num(patch["trigger_min_hold"], self.trigger_min_hold, 0.0, 0.50), 2)
        if "trigger_release_frames" in patch:
            try:
                frames = int(patch["trigger_release_frames"])
            except (TypeError, ValueError, OverflowError):
                frames = self.trigger_release_frames
            self.trigger_release_frames = max(
                TRIGGER_RELEASE_FRAMES_MIN, min(TRIGGER_RELEASE_FRAMES_MAX, frames)
            )
        if "look_sensitivity" in patch:
            self.look_sensitivity = round(_num(patch["look_sensitivity"], self.look_sensitivity, 0.30, 2.50), 2)
        if "look_curve" in patch:
            self.look_curve = round(_num(patch["look_curve"], self.look_curve, 1.00, 2.80), 2)
        if "look_smoothing" in patch:
            self.look_smoothing = round(_num(patch["look_smoothing"], self.look_smoothing, 0.00, 0.85), 2)
        if "mouse_mode_sensitivity" in patch:
            self.mouse_mode_sensitivity = round(_num(patch["mouse_mode_sensitivity"], self.mouse_mode_sensitivity, 0.20, 2.50), 2)
        if "context_button_right_h" in patch:
            self.context_button_right_h = round(_num(patch["context_button_right_h"], self.context_button_right_h, 0.02, 1.50), 4)
        if "context_button_top_h" in patch:
            self.context_button_top_h = round(_num(patch["context_button_top_h"], self.context_button_top_h, 0.01, 0.50), 4)
        if "touchpad_sensitivity" in patch:
            self.touchpad_sensitivity = round(
                _num(patch["touchpad_sensitivity"], self.touchpad_sensitivity, 0.30, 2.50),
                2,
            )
        if "invert_y" in patch:
            self.invert_y = bool(patch["invert_y"])
        if "nintendo_confirm_east" in patch:
            self.nintendo_confirm_east = bool(patch["nintendo_confirm_east"])
        if "target_any_window" in patch:
            self.target_any_window = bool(patch["target_any_window"])
        if "auto_alt_mouse_mode" in patch:
            self.auto_alt_mouse_mode = bool(patch["auto_alt_mouse_mode"])
        if "suppress_click_while_tool" in patch:
            self.suppress_click_while_tool = bool(patch["suppress_click_while_tool"])
        if "allow_cursor_visible_a_click" in patch:
            self.allow_cursor_visible_a_click = bool(patch["allow_cursor_visible_a_click"])
        if "dialog_navigation" in patch and isinstance(patch["dialog_navigation"], bool):
            self.dialog_navigation = patch["dialog_navigation"]
        if "menu_navigation" in patch:
            self.menu_navigation = patch["menu_navigation"] is True
        return self.as_dict()

    def as_dict(self) -> dict:
        return {
            "deadzone_left": self.deadzone_left,
            "deadzone_right": self.deadzone_right,
            "sprint_threshold": self.sprint_threshold,
            "trigger_threshold": self.trigger_threshold,
            "trigger_release": self.trigger_release,
            "trigger_min_hold": self.trigger_min_hold,
            "trigger_release_frames": self.trigger_release_frames,
            "look_sensitivity": self.look_sensitivity,
            "look_curve": self.look_curve,
            "look_smoothing": self.look_smoothing,
            "mouse_mode_sensitivity": self.mouse_mode_sensitivity,
            "context_button_right_h": self.context_button_right_h,
            "context_button_top_h": self.context_button_top_h,
            "touchpad_sensitivity": self.touchpad_sensitivity,
            "invert_y": self.invert_y,
            "nintendo_confirm_east": self.nintendo_confirm_east,
            "target_any_window": self.target_any_window,
            "auto_alt_mouse_mode": self.auto_alt_mouse_mode,
            "suppress_click_while_tool": self.suppress_click_while_tool,
            "allow_cursor_visible_a_click": self.allow_cursor_visible_a_click,
            "dialog_navigation": self.dialog_navigation,
            "menu_navigation": self.menu_navigation,
        }


DEFAULT_CONFIG_PATH = persistent_path("config.json")

class ConfigStore:
    """手感配置的 JSON 持久化：原子写入，坏文件回退默认值。

    与 BindingStore / HapticStore 同款策略：打包后写入 exe 同目录，源码模式
    写入项目根。任何读写异常都吞掉（配置丢失只退回默认值，绝不影响手柄映射）。
    """

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or DEFAULT_CONFIG_PATH

    def load(self, config: EngineConfig) -> EngineConfig:
        if not self.path or not self.path.is_file():
            return config
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError, TypeError):
            return config
        if not isinstance(raw, dict):
            return config
        # 复用 update() 的钳制与迟滞间隔保护，避免手改 JSON 写入越界值。
        # update() 内部已逐字段吞掉非法值，这里再兜一层：任何意外都整份回退默认，
        # 绝不让坏 config.json 变成启动崩溃。
        try:
            config.update(raw)
        except (TypeError, ValueError, AttributeError):
            return EngineConfig()
        return config

    def save(self, config: EngineConfig) -> None:
        if not self.path:
            return
        encoded = json.dumps(config.as_dict(), ensure_ascii=False, indent=2)
        tmp_path: str | None = None
        try:
            # 自定义路径可能指向尚不存在的子目录，先确保父目录存在，
            # 否则 NamedTemporaryFile 抛 FileNotFoundError 会让配置永远存不下来。
            self.path.parent.mkdir(parents=True, exist_ok=True)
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


def apply_deadzone(value: float, deadzone: float) -> float:
    """径向死区后重新拉伸到 0..1，避免摇杆边缘掉速。"""
    magnitude = abs(value)
    if magnitude <= deadzone:
        return 0.0
    scaled = (magnitude - deadzone) / (1.0 - deadzone)
    return scaled if value > 0 else -scaled


def apply_radial_deadzone(x: float, y: float, deadzone: float, curve: float = 1.0) -> tuple[float, float]:
    """真正的 2D 圆形径向死区 + 非线性响应曲线，彻底消除斜推摇杆时的十字轴吸附卡顿。"""
    mag = (x * x + y * y) ** 0.5
    if mag <= deadzone or mag <= 1e-6:
        return (0.0, 0.0)
    clamped = min(1.0, mag)
    norm = (clamped - deadzone) / max(1e-6, 1.0 - deadzone)
    shaped = norm ** max(1.0, float(curve))
    scale = shaped / mag
    return (x * scale, y * scale)


class RumbleAwareAxialSuppressor:
    """轻量级微带轴向噪声滤波器（默认震动增益为 0，零方向漂移）。

    在圆形死区判定通过后、输出最终视角向量前介入：
    - 仅在 |v| <= threshold（默认 0.009，严格覆盖 127/128 的 1-bit 量化噪声）归零；
    - 在 (threshold, blend_ceil)（默认 0.009..0.032）内使用 C1 smoothstep 平滑过渡；
    - 在 |v| >= blend_ceil（如 X=0.65, Y=0.045）精确恒等输出，不偏移方向、不产生轴向吸附；
    - 默认 max_rumble_boost=0.0，确保相同摇杆输入在不同震动强度下方向完全一致；
      若显式传入 max_rumble_boost > 0 仍保留上升沿抬升与 release_decay_sec 线性余震衰减。
    """

    def __init__(
        self,
        *,
        base_axial_threshold: float = AXIAL_BASE_THRESHOLD,
        blend_ceil: float = AXIAL_BLEND_CEIL,
        max_rumble_boost: float = AXIAL_MAX_RUMBLE_BOOST,
        rumble_active_floor: float = AXIAL_RUMBLE_ACTIVE_FLOOR,
        release_decay_sec: float = AXIAL_RELEASE_DECAY_SEC,
    ) -> None:
        self.base_axial_threshold = max(0.0, min(0.25, float(base_axial_threshold)))
        self.blend_ceil = max(self.base_axial_threshold + 0.004, min(0.50, float(blend_ceil)))
        self.max_rumble_boost = max(0.0, min(0.25, float(max_rumble_boost)))
        self.rumble_active_floor = max(0.0, min(1.0, float(rumble_active_floor)))
        self.release_decay_sec = max(0.0, float(release_decay_sec))
        self._effective_rumble = 0.0
        self._decay_peak = 0.0
        self._decay_elapsed = 0.0

    @property
    def effective_rumble(self) -> float:
        return self._effective_rumble

    @property
    def current_threshold(self) -> float:
        return min(0.45, self.base_axial_threshold + self.max_rumble_boost * self._effective_rumble)

    def reset(self) -> None:
        self._effective_rumble = 0.0
        self._decay_peak = 0.0
        self._decay_elapsed = 0.0

    def update(self, rumble_level: float, dt: float) -> float:
        """更新震动包络（上升沿即时抬升、下降沿线性余震衰减）并返回当前轴向阈值。"""
        if self.max_rumble_boost <= 0.0:
            self._effective_rumble = 0.0
            self._decay_peak = 0.0
            self._decay_elapsed = 0.0
            return self.base_axial_threshold
        clamped = _clamp(rumble_level, 0.0, 1.0)
        active_target = clamped if clamped > self.rumble_active_floor else 0.0
        if active_target > 0.0 and active_target >= self._effective_rumble:
            self._effective_rumble = active_target
            self._decay_peak = active_target
            self._decay_elapsed = 0.0
        elif self._effective_rumble > active_target:
            if self.release_decay_sec <= 0.0:
                self._effective_rumble = active_target
                self._decay_peak = active_target
                self._decay_elapsed = 0.0
            elif dt > 0.0:
                self._decay_elapsed += dt
                ratio = max(0.0, 1.0 - self._decay_elapsed / self.release_decay_sec)
                decayed = self._decay_peak * ratio
                if decayed <= active_target:
                    self._effective_rumble = active_target
                    self._decay_peak = active_target
                    self._decay_elapsed = 0.0
                else:
                    self._effective_rumble = decayed
        return self.current_threshold

    @staticmethod
    def soft_axis(value: float, threshold: float, blend_ceil: float = AXIAL_BLEND_CEIL) -> float:
        """单轴微带平滑滤波：<= threshold 归零，(threshold, ceil) C1 平滑过渡，>= ceil 精确恒等。"""
        mag = abs(value)
        if mag <= threshold:
            return 0.0
        ceil = max(threshold + 1e-4, float(blend_ceil))
        if mag >= ceil:
            return float(value)
        u = (mag - threshold) / (ceil - threshold)
        # C1 smoothstep 权重：两端导数连续为 0，过渡无突跳、高幅值零偏移。
        w = u * u * (3.0 - 2.0 * u)
        return float(value) * w

    def apply(
        self,
        raw_x: float,
        raw_y: float,
        shaped_x: float,
        shaped_y: float,
        *,
        rumble_level: float = 0.0,
        dt: float = 0.0,
    ) -> tuple[float, float]:
        """在圆形死区通过后应用微带轴向滤波，保持原径向幅值并消除 1-bit 噪声。"""
        thresh = self.update(rumble_level, dt)
        if shaped_x == 0.0 and shaped_y == 0.0:
            return (0.0, 0.0)
        if thresh <= 0.0:
            return (shaped_x, shaped_y)
        ceil = max(self.blend_ceil, thresh + 0.020)
        sx = self.soft_axis(raw_x, thresh, ceil)
        sy = self.soft_axis(raw_y, thresh, ceil)
        smag = (sx * sx + sy * sy) ** 0.5
        if smag <= 1e-6:
            return (0.0, 0.0)
        shaped_mag = (shaped_x * shaped_x + shaped_y * shaped_y) ** 0.5
        scale = shaped_mag / smag
        return (sx * scale, sy * scale)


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


def _receiver_axis(previous: float, target: float, other: float, alpha: float, dt: float, tau: float) -> float:
    """沿用 2.0.7 的连续平滑，仅在接近水平或竖直时加强副轴滤波。"""
    # 从主轴幅度的 8% 到 16% 平滑退出额外滤波，不改变稳定斜推的角度。
    if previous * target < 0 and abs(target) >= 0.16 * abs(other):
        previous = 0.0
    if other and target:
        ratio = max(abs(target), abs(previous)) / abs(other)
        if ratio < 0.16:
            blend = min(1.0, (0.16 - ratio) / 0.08)
            alpha = 1.0 - 2.718281828459045 ** (-dt / (tau * (1.0 + blend)))
    value = previous + (target - previous) * alpha
    return 0.0 if target == 0.0 and abs(value) < 1e-3 else value


class Engine:
    """有状态的一帧处理器，负责计算按下/抬起边沿。"""

    def __init__(self, config: EngineConfig | None = None) -> None:
        self.config = config or EngineConfig()
        self.chitu = False
        self._receiver_camera = False
        self.recovered_lows = 0
        self._last_report = None
        self.report_fresh = None
        self._low_age = [0., 0.]
        self._previous: frozenset[Button] = frozenset()
        # 扳机迟滞状态：线性扳机（如飞智沙漠狐）在阈值附近抖动时，不能让 L2/R2
        # 反复按下/松开，否则 hold 型动作（工具环 Tab）会快速开关循环。
        self._l2_down = False
        self._r2_down = False
        self._l2_age = 0.0
        self._r2_age = 0.0
        # 连续低于松开阈值的帧计数（仅按下态使用，过滤单帧毛刺 / 瞬时丢包）。
        self._l2_low_frames = 0
        self._r2_low_frames = 0
        # 右摇杆低延迟速度平滑状态（仅在 dt > 0 的连续帧生效，松手快速归零不飘）。
        self._smooth_look_x = 0.0
        self._smooth_look_y = 0.0
        # 震动感知动态轴向噪声抑制器（默认无震动阈值极低，震动期间动态抬高并带余震衰减）。
        self.axial_suppressor = RumbleAwareAxialSuppressor()
        self._rumble_level = 0.0

    def set_rumble_level(self, level: float) -> None:
        """更新当前生效的马达震动强度（0.0..1.0），供右摇杆动态轴向抑制使用。"""
        self._rumble_level = _clamp(level, 0.0, 1.0)

    @property
    def trigger_policy(self):
        cfg = self.config
        if self.chitu:
            from .mobapad_chitu import CHITU_TRIGGER_RELEASE_FRAMES, CHITU_TRIGGER_MIN_HOLD
            return (CHITU_TRIGGER_RELEASE_FRAMES if cfg.trigger_release_frames == TRIGGER_RELEASE_FRAMES
                    else cfg.trigger_release_frames,
                    CHITU_TRIGGER_MIN_HOLD if cfg.trigger_min_hold == TRIGGER_MIN_HOLD
                    else cfg.trigger_min_hold)
        return cfg.trigger_release_frames, cfg.trigger_min_hold

    def reset(self) -> None:
        self._last_report = None
        self.report_fresh = None
        self._low_age = [0., 0.]
        self._previous = frozenset()
        self._l2_down = False
        self._r2_down = False
        self._l2_age = 0.0
        self._r2_age = 0.0
        self._l2_low_frames = 0
        self._r2_low_frames = 0
        self._smooth_look_x = 0.0
        self._smooth_look_y = 0.0
        self.axial_suppressor.reset()
        self._rumble_level = 0.0

    def interrupt_trigger_samples(self):
        """No observation during a read gap. Discard evidence, not the hold."""
        if self.chitu:
            self._l2_low_frames = self._r2_low_frames = 0
            self._low_age[:] = [0., 0.]
            self._last_report = None

    def _update_trigger(self, value: float, is_down: bool, age: float, dt: float,
                        low_frames: int = 0, *, side=0, fresh=True) -> tuple[bool, float, int]:
        """双阈值迟滞 + 连续松开确认判定扳机状态，返回 (按下, 保持时长, 连续低值帧)。

        - 未按下：回报值升到 trigger_threshold 才按下。
        - 已按下：回报值要跌到更低的 trigger_release 才松开；介于两者之间的
          迟滞窗口内保持原状态，过滤半按抖动。
        - 刚按下后的 trigger_min_hold 秒内不松开，过滤瞬时尖峰 / 回报丢帧。
        - min_hold 之后仍需连续 trigger_release_frames 帧低于松开阈值才确认松开，
          过滤偶发单帧归零与蓝牙 / 2.4G 瞬时丢包导致的假松开（赤兔钓鱼中断根因 A）。
          一旦某帧回到阈值以上立即清零计数，真实松手不会被无限拖延。

        迟滞本身不依赖 dt，始终生效；最小保持时间用 dt 累加，调用方未传
        dt 时按一个固定帧步长推进，保证无时间戳的测试/调用也有去抖效果。
        """
        cfg = self.config
        tick = dt if dt > 0.0 else 1.0 / 120.0
        if not is_down:
            if value >= cfg.trigger_threshold:
                return True, 0.0, 0
            return False, 0.0, 0
        age += tick
        frames, minimum = self.trigger_policy
        if value <= cfg.trigger_release and age >= minimum:
            if not low_frames:
                self._low_age[side] = 0.
            else:
                self._low_age[side] += tick
            if fresh or not low_frames:
                low_frames += 1
            # 0x3F and packet-based sources may never repeat a genuine release.
            # Count new reports, with a bounded stable-low confirmation for duplicates.
            # Bursts at high poll rates must span at least two 120 Hz
            # intervals on Chitu. Duplicate reports have a separate bound.
            enough_time = not self.chitu or self._low_age[side] + 1e-9 >= 2/120
            if (low_frames >= max(1, frames) and enough_time) or (not fresh and self._low_age[side] >= .040):
                return False, 0.0, 0
            return True, age, low_frames
        if low_frames:
            self.recovered_lows += low_frames
        # 回到迟滞窗口或阈值以上：真实松手或抖动结束，计数立即归零。
        return True, age, 0

    def step(self, reading: Reading, dt: float = 0.0, *, rumble_level: float | None = None,
             receiver_camera: bool = False, resume_look: tuple[float, float] | None = None) -> Command:
        if receiver_camera != self._receiver_camera:
            # 模式切换只隔离视角历史，保留按键、扳机和连接状态。
            self._smooth_look_x = self._smooth_look_y = 0.0
            self._receiver_camera = receiver_camera
        if not reading.connected:
            released = self._previous
            self._previous = frozenset()
            self._l2_down = False
            self._r2_down = False
            self._l2_age = 0.0
            self._r2_age = 0.0
            self._l2_low_frames = 0
            self._r2_low_frames = 0
            self._smooth_look_x = 0.0
            self._smooth_look_y = 0.0
            self.axial_suppressor.reset()
            return Command(just_released=released)

        cfg = self.config
        pressed = set(reading.pressed)
        report = reading.frames or reading.packet_number
        self.report_fresh = None if report is None else report != self._last_report
        fresh = not self.chitu or self.report_fresh is not False
        self._last_report = report
        lt, rt = reading.left_trigger, reading.right_trigger
        if self.chitu:
            if Button.L2 in pressed:
                lt = 1.
            if Button.R2 in pressed:
                rt = 1.
        self._l2_down, self._l2_age, self._l2_low_frames = self._update_trigger(
            lt, self._l2_down, self._l2_age, dt, self._l2_low_frames, fresh=fresh
        )
        self._r2_down, self._r2_age, self._r2_low_frames = self._update_trigger(
            rt, self._r2_down, self._r2_age, dt, self._r2_low_frames, side=1, fresh=fresh
        )
        if self._l2_down:
            pressed.add(Button.L2)
        if self._r2_down:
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
        raw_lx, raw_ly = apply_radial_deadzone(
            reading.right_x, reading.right_y, cfg.deadzone_right, cfg.look_curve
        )
        effective_rumble = self._rumble_level if rumble_level is None else float(rumble_level)
        raw_lx, raw_ly = self.axial_suppressor.apply(
            reading.right_x,
            reading.right_y,
            raw_lx,
            raw_ly,
            rumble_level=effective_rumble,
            dt=dt,
        )
        target_lx = raw_lx * cfg.look_sensitivity
        target_ly = raw_ly * cfg.look_sensitivity
        if cfg.invert_y:
            target_ly = -target_ly

        if dt > 0.0 and cfg.look_smoothing > 0.0:
            # 摇杆回中时立即归零（防止松手拖尾）；快速反向时清零旧方向残留，消除反向拖尾；
            # 同向推动中用 τ=0.006..0.030s 一阶平滑滤除回报拍频。
            if target_lx == 0.0 and target_ly == 0.0:
                self._smooth_look_x = 0.0
                self._smooth_look_y = 0.0
            else:
                tau = 0.006 + cfg.look_smoothing * 0.028
                alpha = 1.0 - (2.718281828459045 ** (-dt / tau))
                if receiver_camera:
                    # 只对方向和速度都接近的新样本免去重新起步。绝不发送过期坐标。
                    if resume_look is not None:
                        px, py = resume_look
                        # 以旧速度的 25% 为差向量上限，拒绝反向、明显变速及转弯。
                        if (target_lx - px)**2 + (target_ly - py)**2 <= 0.25**2 * (px*px + py*py):
                            self._smooth_look_x, self._smooth_look_y = target_lx, target_ly
                    # 主方向反转仍立即响应，副轴单独过零则保留连续滤波历史。
                    if self._smooth_look_x * target_lx + self._smooth_look_y * target_ly < 0:
                        self._smooth_look_x = self._smooth_look_y = 0.0
                    self._smooth_look_x = _receiver_axis(self._smooth_look_x, target_lx, target_ly, alpha, dt, tau)
                    self._smooth_look_y = _receiver_axis(self._smooth_look_y, target_ly, target_lx, alpha, dt, tau)
                else:
                    if self._smooth_look_x * target_lx < 0.0:
                        self._smooth_look_x = 0.0
                    if self._smooth_look_y * target_ly < 0.0:
                        self._smooth_look_y = 0.0
                    self._smooth_look_x += (target_lx - self._smooth_look_x) * alpha
                    self._smooth_look_y += (target_ly - self._smooth_look_y) * alpha
                    if target_lx == 0.0 and abs(self._smooth_look_x) < 1e-3:
                        self._smooth_look_x = 0.0
                    if target_ly == 0.0 and abs(self._smooth_look_y) < 1e-3:
                        self._smooth_look_y = 0.0
            look_x = self._smooth_look_x
            look_y = self._smooth_look_y
        else:
            self._smooth_look_x = target_lx
            self._smooth_look_y = target_ly
            look_x = target_lx
            look_y = target_ly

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
