"""HID and XInput output. One writer, one expiring desired state, no delayed stop threads."""
from __future__ import annotations

import weakref
import threading
import time
from dataclasses import dataclass

from .betop_kunpeng50 import BETOP_KUNPENG50_ID, is_betop_kunpeng50
from .betop_kunpeng20 import connection_advice, is_betop_kunpeng20
from .feedback_render import SwitchWindow
from .haptics import build_trigger_off, build_usb_report
from .pxn_p50s import PXN_P50S_ID, infer_connection_transport, match_pxn_p50s

OFF = build_trigger_off()
DEFAULT_XINPUT_START = .12
WRITER_LEASE_SECONDS = .18


@dataclass(frozen=True)
class ControllerCapabilities:
    """Unified hardware vibration capability descriptor for any connected controller."""

    device_kind: str
    name: str
    transport: str
    input_supported: bool
    rumble_supported: bool
    independent_grips: bool
    hd_haptics: bool
    adaptive_triggers: bool
    output_protocol: str
    required_connection: str
    hardware_verified: bool
    requires_quad_verify: bool = False
    hint: str = ""
    vid: int = 0
    pid: int = 0
    xinput_slot: int | None = None
    profile_id: str = ""
    write_permission: bool = False
    output_backend_healthy: bool = False
    # 协议就绪 / 写入成功 / 特定机型实机验证是三件不同的事，诊断必须分开。
    protocol_ready: bool = False
    write_verified: bool = False
    device_generation: int = 0

    def as_dict(self) -> dict:
        return {
            "deviceKind": self.device_kind,
            "name": self.name,
            "transport": self.transport,
            "inputSupported": self.input_supported,
            "rumbleSupported": self.rumble_supported,
            "independentGrips": self.independent_grips,
            "hdHaptics": self.hd_haptics,
            "adaptiveTriggers": self.adaptive_triggers,
            "outputProtocol": self.output_protocol,
            "requiredConnection": self.required_connection,
            "hardwareVerified": self.hardware_verified,
            "requiresQuadVerify": self.requires_quad_verify,
            "hint": self.hint,
            "vid": f"0x{self.vid:04X}" if self.vid else "",
            "pid": f"0x{self.pid:04X}" if self.pid else "",
            "xinputSlot": self.xinput_slot,
            "profileId": self.profile_id,
            "writePermission": self.write_permission,
            "outputBackendHealthy": self.output_backend_healthy,
            "protocolReady": self.protocol_ready,
            "writeVerified": self.write_verified,
            "deviceGeneration": self.device_generation,
        }


def describe_reader_capabilities(reader, *, custom_ids=()) -> ControllerCapabilities:
    """Describe capabilities and the real health of the current output backend."""
    caps = _describe_reader_capabilities_raw(reader, custom_ids=custom_ids)
    if reader is None:
        return caps
    from dataclasses import replace
    writable = bool(getattr(reader, "_writable", getattr(reader, "writable", True)))
    healthy = bool(getattr(reader, "feedback_ready", False))
    gen = getattr(reader, "connection_generation", 0)
    if not isinstance(gen, (int, float)):
        gen = 0
    # 写入成功须来自设备遥测：协议就绪或缓存目标为零都不能证明马达被驱动过。
    wrote = bool(healthy and (
        getattr(reader, "has_written_motors", False)
        or getattr(reader, "_last_switch_rumble", None)
        or getattr(reader, "_last_ds4_rumble", None)
        or any(isinstance(getattr(reader, side, 0), (int, float))
               and getattr(reader, side, 0) > 0
               for side in ("written_left", "written_right"))
    ))
    caps = replace(
        caps,
        write_permission=writable,
        output_backend_healthy=healthy,
        protocol_ready=healthy,
        write_verified=wrote,
        device_generation=int(gen),
    )
    if not healthy:
        # Defense in depth: never trust a protocol label alone. A read-only HID
        # or an uninitialized output backend is input-only, even if the reader
        # still reports a known feedback_kind.
        return replace(
            caps, rumble_supported=False, hd_haptics=False,
            adaptive_triggers=False, independent_grips=False,
            hint=caps.hint or "输入可用，但震动输出后端未就绪或只读，仅按键映射可用。",
        )
    return caps


def _describe_reader_capabilities_raw(reader, *, custom_ids=()) -> ControllerCapabilities:
    """Build an accurate capability descriptor from an active feedback reader/adapter."""
    if reader is None:
        return ControllerCapabilities(
            device_kind="",
            name="未连接手柄",
            transport="none",
            input_supported=False,
            rumble_supported=False,
            independent_grips=False,
            hd_haptics=False,
            adaptive_triggers=False,
            output_protocol="无",
            required_connection="请连接支持的 USB / 蓝牙 / XInput 手柄",
            hardware_verified=False,
            hint="未检测到支持震动的手柄，请检查连接后重新扫描。",
        )
    # 只有真实可用的反馈后端才按已识别协议分类；只读 / 未就绪设备走通用
    # 能力分支，绝不因为缺少写权限而误报「支持震动」。
    kind = str(getattr(reader, "feedback_kind", "") or (
        "dualsense" if getattr(reader, "feedback_ready", False) else ""))
    name = str(getattr(reader, "feedback_name", None) or getattr(reader, "name", None) or "手柄")
    transport = str(getattr(reader, "transport", "") or ("xinput" if kind == "xinput" else "hid-usb"))
    supports_hd = bool(getattr(reader, "supports_hd_audio", kind == "dualsense"))
    supports_triggers = bool(getattr(reader, "supports_triggers", kind in ("dualsense", "dualsense_bt")))
    pid = int(getattr(reader, "pid", 0) or 0)

    if kind == "dualsense":
        is_edge = pid == 0x0DF2
        return ControllerCapabilities(
            device_kind="dualsense",
            name=name,
            transport="usb",
            input_supported=True,
            rumble_supported=True,
            independent_grips=True,
            hd_haptics=supports_hd,
            adaptive_triggers=supports_triggers,
            output_protocol="DualSense USB（HID 震动 / 4 声道高清触觉 + 自适应扳机）",
            required_connection="USB 有线（高清触觉需 USB；蓝牙支持标准震动与扳机）",
            hardware_verified=not is_edge,
            requires_quad_verify=supports_hd,
            hint="" if not is_edge else "DualSense Edge 按标准 DualSense USB 协议驱动（待实机验证）。",
        )
    if kind == "dualsense_bt":
        return ControllerCapabilities(
            device_kind="dualsense_bt",
            name=name,
            transport="bluetooth",
            input_supported=True,
            rumble_supported=True,
            independent_grips=True,
            hd_haptics=False,
            adaptive_triggers=supports_triggers,
            output_protocol="DualSense 蓝牙（HID 0x31 双马达 + 自适应扳机）",
            required_connection="蓝牙直连（如需 4 声道高清触觉请改用 USB 有线）",
            hardware_verified=False,
            requires_quad_verify=False,
            hint="蓝牙模式支持双握把震动和自适应扳机，无需四声道声道校验。",
        )
    if kind == "ds4":
        bt = transport == "hid-bt"
        return ControllerCapabilities(
            device_kind="ds4",
            name=name,
            transport="bluetooth" if bt else "usb",
            input_supported=True,
            rumble_supported=True,
            independent_grips=True,
            hd_haptics=False,
            adaptive_triggers=False,
            output_protocol="DualShock 4 蓝牙（0x11）" if bt else "DualShock 4 USB（0x05）",
            required_connection="USB 或蓝牙直连（不支持自适应扳机与高清音频触觉）",
            hardware_verified=False,
            requires_quad_verify=False,
            hint="DualShock 4 按标准双马达协议驱动（待实机验证）。",
        )
    if kind == "switch_pro":
        bt = transport == "hid-bt"
        return ControllerCapabilities(
            device_kind="switch_pro",
            name=name,
            transport="bluetooth" if bt else "usb",
            input_supported=True,
            rumble_supported=True,
            independent_grips=True,
            hd_haptics=False,
            adaptive_triggers=False,
            output_protocol="Switch Pro HD Rumble（蓝牙）" if bt else "Switch Pro HD Rumble（USB）",
            required_connection="USB 或蓝牙直连（需可写 HID 句柄）",
            # 兼容握手只证明协议可用，不等于该机型已经实机验证。
            hardware_verified=False,
            requires_quad_verify=False,
            hint="Switch Pro HD Rumble 协议已就绪，具体型号/连接方式的物理手感待实机验证。",
        )
    if kind == "switch2_pro":
        return ControllerCapabilities(
            device_kind="switch2_pro",
            name=name,
            transport="usb",
            input_supported=True,
            rumble_supported=True,
            independent_grips=True,
            hd_haptics=False,
            adaptive_triggers=False,
            output_protocol="Switch 2 Pro USB HD Rumble 2（实验性）",
            required_connection="需 USB 数据线连接并完成 WinUSB 初始化",
            hardware_verified=False,
            requires_quad_verify=False,
            hint="Switch 2 Pro 震动为实验性协议（待实机验证），仅支持 USB 连接。",
        )
    if kind == "xinput":
        vid = int(getattr(reader, "vid", 0) or 0)
        slot = getattr(reader, "index", None)
        hid_path = str(getattr(reader, "hid_path", "") or "")
        unified_conn = str(getattr(reader, "connection_mode", "") or "")
        conn_transport = unified_conn if unified_conn and unified_conn != "unconfirmed" else infer_connection_transport(hid_path, "xinput")
        is_kp50 = is_betop_kunpeng50(vid, pid, name)
        is_kp20 = (not is_kp50) and is_betop_kunpeng20(vid, pid, name)
        is_pxn = match_pxn_p50s(vid, pid, name, custom_ids=custom_ids)
        if is_pxn:
            return ControllerCapabilities(
                device_kind="xinput",
                name=name,
                transport=conn_transport,
                input_supported=True,
                rumble_supported=True,
                independent_grips=True,
                hd_haptics=False,
                adaptive_triggers=False,
                output_protocol="莱仕达 PXN-P50S · XInput 标准双马达震动",
                required_connection="USB 有线（推荐）/ 蓝牙 PC-XInput 模式 / 2.4GHz 接收器（待实机验证）",
                hardware_verified=False,
                requires_quad_verify=False,
                hint="PXN-P50S 使用标准 XInput 双马达接口（不支持 DualSense 高清音频触觉与自适应扳机）；物理手感待实机验证。",
                vid=vid,
                pid=pid,
                xinput_slot=int(slot) if slot is not None else None,
                profile_id=PXN_P50S_ID,
            )
        return ControllerCapabilities(
            device_kind="xinput",
            name=name,
            transport=conn_transport,
            input_supported=True,
            rumble_supported=True,
            independent_grips=True,
            hd_haptics=False,
            adaptive_triggers=False,
            output_protocol=(
                "北通鲲鹏 50 · XInput 标准双马达震动" if is_kp50
                else "北通鲲鹏 20 · XInput 标准双马达震动" if is_kp20
                else "XInput 标准双马达震动"
            ),
            required_connection=(
                "USB 有线 / 2.4G 无线接收器 / 蓝牙（请确保手柄处于 PC/XInput 模式且机身屏幕震动未关闭）"
                if is_kp50
                else "USB 数据线 / 2.4G 接收器 / 蓝牙（PC/XInput 模式；模式键切换）"
                if is_kp20
                else "有线 / 蓝牙 / 2.4G 接收器（PC / XInput 模式）"
            ),
            # XInput 槽位、通用 VID/PID 都不构成实体身份；未建立有记录的
            # 机型+连接方式前，不能把协议可用误报成“已实机验证”。
            hardware_verified=False,
            requires_quad_verify=False,
            hint=(
                "北通鲲鹏 50 通过标准 XInput 驱动左右握把马达；不支持 DualSense 自适应扳机与四声道音频触觉。请确认手柄 2 英寸彩屏中的机身震动未被关闭。"
                if is_kp50
                else ("北通鲲鹏 20 在 PC/XInput 模式下提供完整按键与左右双马达震动；不支持自适应扳机/高清触觉。"
                      + connection_advice(name, conn_transport) + " 型号/协议来自公开资料，待实机验证。")
                if is_kp20 else "XInput 标准协议已就绪；具体品牌与固件的物理手感待实机验证。"
            ),
            vid=vid,
            pid=pid,
            xinput_slot=int(slot) if slot is not None else None,
            profile_id=BETOP_KUNPENG50_ID if is_kp50 else "generic_xinput",
        )
    return ControllerCapabilities(
        device_kind=kind,
        name=name,
        transport=transport,
        input_supported=True,
        rumble_supported=bool(getattr(reader, "feedback_ready", False)),
        independent_grips=True,
        hd_haptics=supports_hd,
        adaptive_triggers=supports_triggers,
        output_protocol="标准握把震动",
        required_connection="标准连接",
        hardware_verified=False,
        requires_quad_verify=supports_hd,
        hint="" if getattr(reader, "feedback_ready", False)
             else "输入可用，但震动输出后端未就绪或只读，仅按键映射可用。",
    )


def describe_device_capabilities(device, reader=None) -> ControllerCapabilities:
    """Describe capabilities even when the device is input-only (e.g. WinMM / DirectInput)."""
    if reader is not None:
        return describe_reader_capabilities(reader)
    if device is None:
        return describe_reader_capabilities(None)
    transport = str(getattr(device, "transport", "") or "unknown")
    name = str(getattr(device, "name", "") or "未知手柄")
    pid = int(getattr(device, "pid", 0) or 0)
    if transport == "winmm":
        return ControllerCapabilities(
            device_kind="winmm",
            name=name,
            transport="winmm",
            input_supported=True,
            rumble_supported=False,
            independent_grips=False,
            hd_haptics=False,
            adaptive_triggers=False,
            output_protocol="仅输入（WinMM / DirectInput 不支持震动输出）",
            required_connection="请将手柄切换至 PC / XInput 模式后重新扫描",
            hardware_verified=False,
            requires_quad_verify=False,
            hint="当前手柄运行在 DirectInput/WinMM 模式，仅支持按键映射。请切换至 PC/XInput 模式（如长按模式键或拨动背面挡位）后点击「刷新设备」以启用震动。",
        )
    if getattr(device, "native_hid", False) and pid == 0x2069:
        return ControllerCapabilities(
            device_kind="switch2_pro",
            name=name,
            transport=transport,
            input_supported=True,
            rumble_supported=False,
            independent_grips=False,
            hd_haptics=False,
            adaptive_triggers=False,
            output_protocol="Switch 2 Pro 震动未就绪",
            required_connection="需 USB 数据线并完成 WinUSB 初始化",
            hardware_verified=False,
            hint="Switch 2 Pro 震动通道尚未就绪，请检查 USB 数据线并重新插拔。",
        )
    return ControllerCapabilities(
        device_kind=transport,
        name=name,
        transport=transport,
        input_supported=bool(getattr(device, "connected", False)),
        rumble_supported=False,
        independent_grips=False,
        hd_haptics=False,
        adaptive_triggers=False,
        output_protocol="震动通道未就绪",
        required_connection="请检查手柄连接模式（推荐 USB 或 PC/XInput 模式）",
        hardware_verified=False,
        hint="已识别手柄输入，但震动输出通道暂未就绪。请确认手柄未处于只读模式或切换至 XInput/USB 模式。",
    )


def trigger_block(spec, scale=1.0, *, impact=False):
    mode = spec["mode"]
    if mode == "off" or scale <= 0 or not spec["force"]:
        return OFF
    if mode not in ("fixed", "ramp", "segmented", "dynamic", "vibration"):
        raise ValueError("不支持的扳机模式")
    start, end = spec["start"], spec["end"]
    if not 0 <= start <= end <= 9 or not 1 <= spec["frequency"] <= 100:
        raise ValueError("扳机参数超出范围")
    mask = levels = 0
    # Only the short, explicitly selected top vibration preset may use
    # the full three-bit amplitude range. Resistance stays capped at four.
    boost = impact and mode == "vibration" and spec["force"] == 4
    limit = 8 if boost else 4
    strength = 8 if boost else spec["force"]
    for i in range(start, end + 1):
        ratio = (i - start + 1) / (end - start + 1)
        if mode == "segmented":
            ratio = .5 if ratio <= .5 else 1
        elif mode != "ramp":
            ratio = 1
        level = max(1, min(limit, round(strength * scale * ratio)))
        mask |= 1 << i
        levels |= (level - 1) << (3 * i)
    block = bytearray(11)
    block[0] = 0x26 if mode == "vibration" else 0x21
    block[1:3] = mask.to_bytes(2, "little")
    block[3:7] = levels.to_bytes(4, "little")
    if mode == "vibration":
        block[9] = spec["frequency"]
    return bytes(block)


@dataclass(frozen=True)
class Output:
    left: float = 0
    right: float = 0
    l2: bytes = OFF
    r2: bytes = OFF
    audio: bool = False
    xinput_start: float = DEFAULT_XINPUT_START  # 仅 XInput 非零输出使用。
    xinput_boost: bool = False
    direct_motors: tuple[float, float] | None = None  # 预映射 [0..1] 电机转速（北通补偿/校准用，避免重复补偿）

    right_start: float | None = None
    switch_hz: tuple[int, ...] = ()
    cue: str = ""

    def encode(self):
        if not (0 <= self.left <= .55 and 0 <= self.right <= .55):
            raise ValueError("震动强度越界")
        packet = bytearray(build_usb_report(low=0 if self.audio else self.left,
                                            high=0 if self.audio else self.right))
        packet[1] |= 0x0c  # Both trigger blocks, including explicit release, are valid.
        if not self.audio:
            # Linux hid-playstation.c: stopping classic rumble also sends the
            # COMPATIBLE_VIBRATION|HAPTICS_SELECT bits with zero motor values,
            # so zeroing motor bytes is actually applied instead of ignored.
            packet[1] |= 0x03
        for offset, block in ((11, self.r2), (22, self.l2)):
            if len(block) != 11 or block[0] not in (5, 0x21, 0x26):
                raise ValueError("未知扳机报文")
            packet[offset:offset + 11] = block
        return bytes(packet)


RESET = Output()
STOP_RETRY_BASE = .015
STOP_RETRY_MAX = .20
# 停震重试上限：区分「临时写入失败」与「设备永久失效」。快速重试耗尽后不再
# 放弃停震任务，而是转入低频恢复，保证设备通信恢复后仍能主动下发归零指令。
MAX_STOP_ATTEMPTS = 8
STOP_RECOVERY_INTERVAL = 1.0
MAX_STOP_RECOVERY_ATTEMPTS = 90
# 一次完整停止过程的总预算（首次写入 + 补发 + 快速重试 + 低频恢复共享）。
# 部分写入成功不得无条件重置，防止“停止→补发→失败→恢复→再补发”无限循环。
MAX_STOP_TOTAL_ATTEMPTS = 24
# 设备层（第三层）持续非零输出上限。混合器归零不代表设备已停止，这里以
# 最后成功写入值而不是软件目标值监测，超时强制归零并登记诊断。
DEVICE_CONTINUOUS_LIMIT = 8.0


class Writer:
    """Audio owner waits for the mode change before submitting PCM."""
    def __init__(self):
        self.wake = threading.Event()
        self.done = threading.Event()
        self.desired = (None, RESET, 0, None)
        self.applied = (None, RESET)
        self.errors = 0
        self.last_error = ""
        self.last_error_at = 0.0
        self._lock = threading.RLock()
        self._pending_stops: dict[int, dict] = {}
        self._written: dict[int, dict] = {}
        self.stop_failures = 0
        self.stop_attempts = 0
        self.neutral_repeat_attempts = 0
        self.neutral_repeat_failed = 0
        self.last_stop: dict | None = None
        # 期望值(desired) / 最终编码值(encoded) / 最后成功写入值(_written) /
        # 停止状态(stop_status) 分开管理，避免「软件目标为零」被误当成设备已停止。
        self.stop_status: dict[int, dict] = {}
        self.last_encoded = (None, None)
        self.unresolved_stops = 0
        self.device_limit_hits = 0
        self.forced_writes = 0
        self._blocked_generation = None
        self._cancel_window = False
        self._nonzero_since = 0.0
        self._window = SwitchWindow()  # 实例持有，允许外部线程显式取消待发峰值
        # 取消代次：紧急停止/静音配置变化会递增，设备层在每次实际写入前复查，
        # 保证已经进入旧写入调用的非零报文不会在取消后继续补发备用包。
        self._output_cancel_generation = 0
        # 跨“首次停止 → 中性补发 → 恢复”共享的总预算：key->(generation, total)。
        # 独立于 _pending_stops，保证补发失败重建任务时预算不会归零。
        self._stop_total: dict[int, tuple[int, int]] = {}
        self.thread = threading.Thread(target=self._run, name="petitpad-hid-output", daemon=True)

    def _bump_cancel_generation(self, readers=()):
        """Publish a cancellation epoch to the device layer before returning."""
        self._output_cancel_generation += 1
        for reader in readers:
            if reader is None:
                continue
            try:
                setattr(reader, "_output_cancel_generation", self._output_cancel_generation)
            except Exception:
                # Diagnostic/adapter doubles may reject attributes; the writer-side
                # lease check below still prevents a stale replay.
                pass

    def set(self, reader=None, state=RESET):
        if getattr(reader, "input_suspended", False) is True:
            state = RESET
        generation = getattr(reader, "connection_generation", None)
        # A brand-new nonzero command is a new authorization; it may overwrite
        # an older cancellation epoch. RESET never re-authorizes output.
        if reader is not None and state != RESET:
            try:
                setattr(reader, "_output_cancel_generation", self._output_cancel_generation)
            except Exception:
                pass
        self.desired = (reader, state, time.perf_counter() + WRITER_LEASE_SECONDS, generation)
        self.wake.set()

    def cancel_pending_pulse(self, *, left: bool = True, right: bool = True):
        """Discard queued short pulses without issuing a hardware stop.

        Used when a specific action or a single motor is turned off while OTHER
        actions may still be playing: only the stale peak for the disabled
        side(s) is dropped. A new cancellation epoch also stops an in-flight
        Switch report sequence from submitting its fallback packet.
        """
        all_off = not left and not right
        self._bump_cancel_generation((self.desired[0],))
        if all_off or (left and right):
            self._cancel_window = True
            self._window.cancel()
        else:
            # Keep the still-enabled grip's peak; the writer will not discard it.
            self._cancel_window = False
            self._window.cancel_sides(left=left, right=right)
        self.wake.set()

    def force_stop(self, readers=()):
        """Explicitly stop every still-reachable device, even if state already looks stopped."""
        self._cancel_window = True  # 明确停止必须丢弃尚未发送的短脉冲峰值
        self._window.cancel()
        now = time.perf_counter()
        targets: list = []
        for reader in readers:
            if reader is not None and all(reader is not seen for seen in targets):
                targets.append(reader)
        # Set the epoch before the RESET is queued: an in-flight nonzero write
        # must observe it before it can fall back to another report size.
        self._bump_cancel_generation(targets or (self.desired[0],))
        self.set()
        if self.thread.is_alive():
            with self._lock:
                for reader in targets:
                    self._queue_stop_locked(reader, force=True, now=now)
        else:
            # Service not started (tests / early shutdown): attempt one direct stop
            # per device without leaving an undrainable pending-stop entry behind.
            for reader in targets:
                ok = self._send(reader, RESET)
                self._finish_stop(reader, ok, 1)
        self.wake.set()

    def pending_stop_count(self) -> int:
        with self._lock:
            return len(self._pending_stops)

    @property
    def retrying_stops(self) -> bool:
        return self.pending_stop_count() > 0

    def written_motors(self, reader):
        """Return last successfully written (left, right) or (None, None) when no telemetry exists."""
        if reader is None:
            return (None, None)
        with self._lock:
            entry = self._written.get(id(reader))
        if (entry is not None and entry["reader"]() is reader
                and entry["generation"] == getattr(reader, "connection_generation", None)):
            return (entry["left"], entry["right"])
        return (None, None)

    def _interrupt_stop(self, reader) -> None:
        """Force an immediate zeroing task after device-level runaway protection."""
        with self._lock:
            self._queue_stop_locked(reader, force=True, now=time.perf_counter())
        self._mark_stop_status(reader, False, "fast", self.last_error)
        self.wake.set()

    def _zero_required(self, reader) -> bool:
        """A cached RESET must not suppress a real stop when the device may still be driven."""
        generation = getattr(reader, "connection_generation", None)
        with self._lock:
            for item in self._pending_stops.values():
                if (item["reader"] is reader and item["force"]
                        and item["generation"] == generation):
                    return True
        left, right = self.written_motors(reader)
        return bool(left or right)

    def _has_force_stop(self, reader) -> bool:
        # 旧代际的停止任务不得拦截新连接的正常指令。
        generation = getattr(reader, "connection_generation", None)
        with self._lock:
            return any(item["reader"] is reader and item["force"]
                       and item["generation"] == generation
                       for item in self._pending_stops.values())

    def _mark_stop_status(self, reader, ok: bool, phase: str, error: str = "") -> None:
        with self._lock:
            key = id(reader)
            if len(self.stop_status) >= 32:
                self.stop_status.pop(next(iter(self.stop_status)), None)
            self.stop_status[key] = {
                "generation": getattr(reader, "connection_generation", None),
                "ok": bool(ok),
                "phase": phase,
                "error": error,
                "at": time.time(),
            }
            self.unresolved_stops = sum(1 for item in self._pending_stops.values() if item["force"])

    def stop_state(self, reader) -> dict | None:
        if reader is None:
            return None
        with self._lock:
            item = self.stop_status.get(id(reader))
        if (item is not None
                and item["generation"] == getattr(reader, "connection_generation", None)):
            return dict(item)
        return None

    def _queue_stop_locked(self, reader, *, force: bool, now: float, delay: float = 0.0,
                           fresh: bool = True) -> bool:
        """Queue/refresh a stop task under the caller's lock.

        ``fresh=True`` starts a brand-new stop process (explicit user stop,
        protection trigger, generation change) and resets the *shared* total
        budget. ``fresh=False`` is used by the neutral-repeat fallback: it keeps
        the accumulated total budget so a partial success can never restart an
        unbounded stop→repeat→recover→repeat cycle. Returns False when the
        shared budget is already exhausted (caller must record it as uncertain).
        """
        key = id(reader)
        item = self._pending_stops.get(key)
        generation = getattr(reader, "connection_generation", None)
        # 总预算持久化：新过程重置，补发失败保留。
        prev_gen, prev_total = self._stop_total.get(key, (generation, 0))
        if fresh or prev_gen != generation:
            self._stop_total[key] = (generation, 0)
            total = 0
        else:
            total = prev_total
            if total >= MAX_STOP_TOTAL_ATTEMPTS:
                self.unresolved_stops = sum(
                    1 for x in self._pending_stops.values() if x["force"])
                return False
        if item is not None and item["generation"] == generation:
            item["reader"] = reader
            if force:
                item["force"] = True
                item["phase"] = "fast"
                item["attempts"] = 0
                item["recovery"] = 0
                item["total"] = total
                item["delay"] = STOP_RETRY_BASE
                item["due"] = min(item["due"], now + (0. if fresh else delay))
            else:
                item["due"] = min(item["due"], now + delay)
            self.unresolved_stops = sum(1 for x in self._pending_stops.values() if x["force"])
            return True
        self._pending_stops[key] = {
            "reader": reader,
            "generation": generation,
            "attempts": 0,
            "recovery": 0,
            "total": total,
            "phase": "fast",
            "delay": STOP_RETRY_BASE,
            "due": now + delay,
            "force": bool(force),
        }
        self.unresolved_stops = sum(1 for x in self._pending_stops.values() if x["force"])
        return True

    def _finish_stop(self, reader, ok: bool, attempts: int) -> None:
        self.stop_attempts += 1
        now = time.time()
        if ok:
            self.last_stop = {
                "ok": True, "at": now, "attempts": int(attempts),
                "error": "", "reader": type(reader).__name__,
            }
        else:
            self.stop_failures += 1
            self.last_stop = {
                "ok": False, "at": now, "attempts": int(attempts),
                "error": self.last_error or "震动停止写入失败",
                "reader": type(reader).__name__,
            }

    def _send(self, reader, state):
        ok = False
        err_msg = ""
        try:
            write_out = getattr(reader, "write_output", None)
            force = getattr(type(reader), "force_zero", None)
            if state == RESET and callable(force):
                self.forced_writes += 1
                ok = bool(force(reader, state))
                if not ok:
                    err_msg = getattr(reader, "motor_error", "") or "强制归零写入失败"
            elif callable(write_out):
                ok = bool(write_out(state))
                if not ok:
                    err_msg = str(getattr(reader, "motor_error", "") or "震动输出写入失败")
            else:
                ok = bool(reader.write_feedback(state.encode()))
                if not ok:
                    err_msg = "HID 反馈报文写入失败"
        except Exception as exc:
            err_msg = f"{type(exc).__name__}: {exc}"
            ok = False
        if ok:
            with self._lock:
                # Telemetry must not keep disconnected HID handles alive.
                key = id(reader)
                def discard(ref):
                    with self._lock:
                        if self._written.get(key, {}).get("reader") is ref:
                            self._written.pop(key, None)
                try:
                    reference = weakref.ref(reader, discard)
                except TypeError:
                    # Some extension objects lack weak references. Bound their cache.
                    reference = lambda obj=reader: obj
                if key not in self._written and len(self._written) >= 32:
                    self._written.pop(next(iter(self._written)))
                self._written[key] = {
                    "reader": reference,
                    "generation": getattr(reader, "connection_generation", None),
                    "left": float(state.left),
                    "right": float(state.right),
                    "at": time.time(),
                }
            encoded_l = getattr(reader, "written_left", None)
            encoded_r = getattr(reader, "written_right", None)
            self.last_encoded = (
                float(encoded_l) if isinstance(encoded_l, (int, float)) else float(state.left),
                float(encoded_r) if isinstance(encoded_r, (int, float)) else float(state.right),
            )
            return True
        with self._lock:
            self.errors += 1
            self.last_error = err_msg
            self.last_error_at = time.time()
        return False

    def _next_timeout(self, refresh_at) -> float:
        now = time.perf_counter()
        timeout = .03 if refresh_at is None else max(0., min(.03, refresh_at - now))
        with self._lock:
            for item in self._pending_stops.values():
                timeout = min(timeout, max(0., item["due"] - now))
        return max(0., timeout)

    def _run(self):
        old = None
        generation = None
        refresh_at = None
        last = None
        window = self._window
        repeat_neutral = None
        reset_failures = 0
        retry_at = 0.
        try:
            while not self.done.is_set():
                self.wake.wait(self._next_timeout(refresh_at))
                self.wake.clear()
                if repeat_neutral:
                    target, gen, due = repeat_neutral
                    active, wanted = self.desired[:2]
                    if (target.connection_generation != gen or not target.connected
                            or (active is target and wanted != RESET)):
                        repeat_neutral = None
                    elif time.perf_counter() >= due:
                        repeat_neutral = None
                        # 补发也是一次实际停止写入，计入共享总预算。
                        tgen = getattr(target, "connection_generation", None)
                        pgen, ptotal = self._stop_total.get(id(target), (tgen, 0))
                        ptotal = (ptotal + 1) if pgen == tgen else 1
                        self._stop_total[id(target)] = (tgen, ptotal)
                        ok = self._send(target, RESET)
                        self.neutral_repeat_attempts += 1
                        self._finish_stop(target, ok, 2)
                        if not ok:
                            # 中性补发失败不能只记日志：重新建立有限恢复任务，
                            # 通信恢复后继续归零；新动作或新代次会取消该任务。
                            self.neutral_repeat_failed += 1
                            with self._lock:
                                # fresh=False：共享同一个停止过程的总预算，部分成功
                                # 不得重置，避免无限“补发失败→恢复→再补发”循环。
                                queued = self._queue_stop_locked(
                                    target, force=True, now=time.perf_counter(),
                                    delay=.05, fresh=False)
                            if not queued:
                                self._mark_stop_status(
                                    target, False, "budget",
                                    "停止补发已达总预算上限，硬件状态不确定")
                            reason = "NS Pro 中性补发失败，转入有限恢复"
                            self.last_error = reason
                            self.last_error_at = time.time()
                    target = active = None

                # Retry pending stops with exponential backoff. Mapping/HTTP threads
                # never wait on these retries; only this dedicated output thread does.
                now = time.perf_counter()
                with self._lock:
                    pending = list(self._pending_stops.items())
                desired_now = self.desired[0]
                for key, item in pending:
                    if item["due"] > now:
                        continue
                    p_reader = item["reader"]
                    if (item["generation"] != getattr(p_reader, "connection_generation", None)
                            or (p_reader is desired_now and not item["force"])):
                        with self._lock:
                            if self._pending_stops.get(key) is item:
                                self._pending_stops.pop(key, None)
                            self.unresolved_stops = sum(
                                1 for x in self._pending_stops.values() if x["force"])
                        continue
                    # 已明确断开的设备是永久失效：有限清理，禁止无限重试或持有。
                    # 注意只把「显式 False」当断连，None/无属性仍按临时失败重试。
                    disconnected = getattr(p_reader, "connected", None) is False
                    # 每一次实际停止写入（含失败尝试）都计入同一停止过程的总预算。
                    with self._lock:
                        sgen = getattr(p_reader, "connection_generation", None)
                        _, stotal = self._stop_total.get(key, (sgen, 0))
                        stotal += 1
                        self._stop_total[key] = (sgen, stotal)
                        if self._pending_stops.get(key) is item:
                            item["total"] = stotal
                        budget_exhausted = stotal >= MAX_STOP_TOTAL_ATTEMPTS
                    if not disconnected and budget_exhausted:
                        # 总预算耗尽：明确记录“停止状态不确定”，不再安排补发/恢复。
                        with self._lock:
                            self._pending_stops.pop(key, None)
                            self.unresolved_stops = sum(
                                1 for x in self._pending_stops.values() if x["force"])
                        self.last_error = "停震总预算耗尽，硬件状态不确定，请重新连接手柄"
                        self.last_error_at = time.time()
                        self._finish_stop(p_reader, False, item.get("total", 0))
                        self._mark_stop_status(p_reader, False, "budget", self.last_error)
                        repeat_neutral = None
                        continue
                    ok = False if disconnected else self._send(p_reader, RESET)
                    if ok and getattr(p_reader, "switch_paced", False) is True:
                        repeat_neutral = (p_reader, item["generation"], time.perf_counter() + .05)
                    if ok and old is p_reader:
                        window.pending = None
                        last = RESET
                        refresh_at = None
                        self.applied = (p_reader, RESET)
                        reset_failures = 0
                        retry_at = 0.
                    phase = item.get("phase", "fast")
                    attempts = item["attempts"] + 1 if phase == "fast" else item["attempts"]
                    recovery = item.get("recovery", 0) + 1 if phase == "recovery" else 0
                    reason = ""
                    with self._lock:
                        if self._pending_stops.get(key) is not item:
                            continue
                        cur = self._pending_stops.get(key)
                        if ok or disconnected:
                            self._pending_stops.pop(key, None)
                            reason = "" if ok else "设备已断开，放弃停震重试"
                        elif phase == "fast" and attempts >= MAX_STOP_ATTEMPTS:
                            # 曾成功通信过的设备仍「有效」：进入低频恢复等通信恢复；
                            # 从未成功写入的设备按有限清理快速放弃，禁止无限持有。
                            known = self.written_motors(p_reader) != (None, None)
                            cur["phase"] = "recovery"
                            cur["attempts"] = attempts
                            cur["recovery"] = 0
                            cur["recoverable"] = known
                            cur["limit"] = MAX_STOP_RECOVERY_ATTEMPTS if known else 3
                            cur["interval"] = STOP_RECOVERY_INTERVAL if known else .30
                            cur["due"] = time.perf_counter() + cur["interval"]
                            reason = f"快速停震重试 {MAX_STOP_ATTEMPTS} 次失败，转入低频恢复"
                        elif phase == "recovery" and recovery >= item.get("limit", 3):
                            self._pending_stops.pop(key, None)
                            reason = "低频停震恢复已达上限，放弃该设备"
                        else:
                            if phase == "fast":
                                delay = min(STOP_RETRY_MAX, item["delay"] * 2)
                                cur["attempts"] = attempts
                                cur["delay"] = delay
                                cur["due"] = time.perf_counter() + delay
                            else:
                                cur["recovery"] = recovery
                                cur["due"] = time.perf_counter() + item.get("interval", .30)
                            reason = "震动停止写入失败"
                    self._finish_stop(p_reader, ok, attempts + recovery)
                    self._mark_stop_status(p_reader, ok, phase, "" if ok else reason)
                    if not ok and reason:
                        self.last_error = reason
                        self.last_error_at = time.time()

                # Do not pin the final detached reader in the thread's locals.
                pending.clear()
                p_reader = item = cur = desired_now = None
                request = self.desired
                reader, state, expires, requested_generation = request
                current_generation = getattr(reader, "connection_generation", None)
                # 停止指令具有最高优先级：未解决的强制归零期间，任何旧震动任务
                # 都不能在归零之后重新覆盖停止指令。
                if reader is not None and self._has_force_stop(reader):
                    window.pending = None
                    refresh_at = None
                    continue
                # Never replay a queued pulse from the previous connection.
                if time.perf_counter() >= expires or requested_generation != current_generation:
                    state = RESET
                if old is not reader or generation != current_generation:
                    window.cancel()
                    self._cancel_window = False
                    self._nonzero_since = 0.
                    self._blocked_generation = None
                    # 设备代际变化 / 通信恢复：低频恢复任务立即提升为快速归零。
                    with self._lock:
                        for item in self._pending_stops.values():
                            if item["reader"] is reader and item.get("phase") == "recovery":
                                item["phase"] = "fast"
                                item["attempts"] = 0
                                item["recovery"] = 0
                                item["delay"] = STOP_RETRY_BASE
                                item["due"] = time.perf_counter()
                    refresh_at = None
                    self.applied = (None, RESET)
                    if (old is not None and old is not reader and last != RESET
                            and generation == getattr(old, "connection_generation", None)
                            and id(old) not in self._pending_stops):
                        if self._send(old, RESET):
                            self._finish_stop(old, True, 1)
                        else:
                            with self._lock:
                                self._queue_stop_locked(old, force=False, now=time.perf_counter())
                            self._finish_stop(old, False, 1)
                    last, old, generation = None, reader, current_generation
                    reset_failures = 0
                    retry_at = 0.
                if reader is None:
                    continue
                if last is None or (last.audio != state.audio and (last.left or last.right)):
                    # 失败后不按发布速率空转；快速上限耗尽后降为低频恢复，但仍
                    # 持续尝试，绝不因达到重试上限而永久跳过归零指令。
                    if time.perf_counter() < retry_at:
                        continue
                    if not self._send(reader, RESET):
                        refresh_at = None
                        reset_failures = min(MAX_STOP_ATTEMPTS, reset_failures + 1)
                        retry_at = time.perf_counter() + (
                            STOP_RECOVERY_INTERVAL if reset_failures >= MAX_STOP_ATTEMPTS
                            else min(STOP_RETRY_MAX, STOP_RETRY_BASE * 2**(reset_failures-1)))
                        self._finish_stop(reader, False, reset_failures)
                        self._mark_stop_status(
                            reader, False, "fast", self.last_error or "震动停止写入失败")
                        continue
                    if reset_failures:
                        self._finish_stop(reader, True, reset_failures + 1)
                        self._mark_stop_status(reader, True, "fast")
                        # 首次归零失败后恢复成功，同样要补发一次 NS Pro 中性包；
                        # 否则“成功”只代表软件状态，设备可能仍保留马达状态。
                        if getattr(reader, "switch_paced", False) is True:
                            repeat_neutral = (
                                reader, current_generation, time.perf_counter() + .05)
                    reset_failures = 0
                    retry_at = 0.
                    last = RESET
                # Initial reset / stopping an old device may have blocked.
                # Recheck the lease and discard superseded commands before drive.
                if self.desired is not request or self.done.is_set():
                    continue
                if time.perf_counter() >= expires or requested_generation != getattr(reader, "connection_generation", None):
                    state = RESET
                gap = getattr(reader, "input_gap_at", None)
                if (getattr(reader, "input_suspended", False) is True
                        or (isinstance(gap, float) and gap >= expires - WRITER_LEASE_SECONDS)):
                    state = RESET
                if state == RESET:
                    self._blocked_generation = None
                elif self._blocked_generation == (id(reader), current_generation):
                    state = RESET
                if getattr(reader, "switch_paced", False) is True:
                    delay = reader.switch_delay()
                    state = window.select(state, delay, generation=current_generation,
                                          cancel=self._cancel_window)
                    self._cancel_window = False
                    if state is None:
                        refresh_at = time.perf_counter() + delay
                        continue
                # 零值缓存不得跳过停止指令：只要还有未决归零或最后成功写入非零，
                # 即使软件内部 last 已是 RESET，也必须真正下发一次归零。
                if (last != state
                        or (state == RESET and self._zero_required(reader))
                        or (refresh_at is not None and time.perf_counter() >= refresh_at)):
                    refresh_at = None
                    if not self._send(reader, state):
                        if state == RESET:
                            reset_failures = 1
                            retry_at = time.perf_counter() + STOP_RETRY_BASE
                            self._finish_stop(reader, False, 1)
                        self.applied = (None, RESET)
                        last = None
                        continue
                    # Each successful drive starts a new stop cycle. Neutral
                    # retries within that cycle must retain their shared budget.
                    if (state.left or state.right) and getattr(reader, "switch_paced", False) is True:
                        self._stop_total.pop(id(reader), None)
                    if (state == RESET and last != RESET
                            and getattr(reader, "switch_paced", False) is True):
                        repeat_neutral = (reader, current_generation, time.perf_counter() + .05)
                    last = state
                    if state == RESET:
                        # Normal zeroing of the active device is also a real stop result;
                        # record it so diagnostics never report "尚未执行" after a pulse.
                        with self._lock:
                            for stop_key, stop_item in list(self._pending_stops.items()):
                                if stop_item["reader"] is reader and stop_item["force"]:
                                    self._pending_stops.pop(stop_key, None)
                            self.unresolved_stops = sum(
                                1 for x in self._pending_stops.values() if x["force"])
                        self._mark_stop_status(reader, True, "fast")
                        self._finish_stop(reader, True, 1)
                    interval = getattr(reader, "rumble_refresh", 0)
                    if (state.left or state.right) and isinstance(interval, (int, float)) and interval > 0:
                        refresh_at = time.perf_counter() + interval
                self.applied = (reader, last)
                # 第三层保护：以「最后成功写入」而非软件目标值监测设备层持续
                # 非零输出，超时强制归零并恢复，避免混合器归零后设备仍保留马达。
                if last is not None and not last.audio and any(self.last_encoded):
                    if not self._nonzero_since:
                        self._nonzero_since = time.perf_counter()
                    elif time.perf_counter() - self._nonzero_since >= DEVICE_CONTINUOUS_LIMIT:
                        self.device_limit_hits += 1
                        self.last_error = "设备层持续非零输出超过上限，已强制归零"
                        self.last_error_at = time.time()
                        self._blocked_generation = (id(reader), current_generation)
                        self._interrupt_stop(reader)
                        self.applied = (None, RESET)
                        self._nonzero_since = 0.0
                        last = None
                else:
                    self._nonzero_since = 0.0
        finally:
            targets = []
            with self._lock:
                for item in self._pending_stops.values():
                    if item["generation"] != getattr(item["reader"], "connection_generation", None):
                        continue
                    if all(item["reader"] is not target for target in targets):
                        targets.append(item["reader"])
            desired_reader = self.desired[0]
            for candidate in (desired_reader, old):
                if candidate is not None and all(candidate is not target for target in targets):
                    targets.append(candidate)
            for target in targets:
                for attempt in range(5):
                    ok = self._send(target, RESET)
                    self._finish_stop(target, ok, attempt + 1)
                    if ok:
                        break
                    time.sleep(min(.12, STOP_RETRY_BASE * (2 ** attempt)))

    def close(self):
        self.done.set()
        self.wake.set()
        if self.thread.is_alive():
            self.thread.join(1.5)
