"""HID and XInput output. One writer, one expiring desired state, no delayed stop threads."""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass

from .betop_kunpeng50 import BETOP_KUNPENG50_ID, is_betop_kunpeng50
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
        }


def describe_reader_capabilities(reader, *, custom_ids=()) -> ControllerCapabilities:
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
    kind = str(getattr(reader, "feedback_kind", "") or "dualsense")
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
            hardware_verified=True,
            requires_quad_verify=False,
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
        conn_transport = infer_connection_transport(hid_path, "xinput")
        is_kp50 = is_betop_kunpeng50(vid, pid, name)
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
            output_protocol="北通鲲鹏 50 · XInput 标准双马达震动" if is_kp50 else "XInput 标准双马达震动",
            required_connection="USB 有线 / 2.4G 无线接收器 / 蓝牙（请确保手柄处于 PC/XInput 模式且机身屏幕震动未关闭）"
            if is_kp50
            else "有线 / 蓝牙 / 2.4G 接收器（PC / XInput 模式）",
            hardware_verified=not is_kp50,
            requires_quad_verify=False,
            hint=(
                "北通鲲鹏 50 通过标准 XInput 驱动左右握把马达；不支持 DualSense 自适应扳机与四声道音频触觉。请确认手柄 2 英寸彩屏中的机身震动未被关闭。"
                if is_kp50 else ""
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

    def encode(self):
        if not (0 <= self.left <= .55 and 0 <= self.right <= .55):
            raise ValueError("震动强度越界")
        packet = bytearray(build_usb_report(low=0 if self.audio else self.left,
                                            high=0 if self.audio else self.right))
        packet[1] |= 0x0c  # Both trigger blocks, including explicit release, are valid.
        for offset, block in ((11, self.r2), (22, self.l2)):
            if len(block) != 11 or block[0] not in (5, 0x21, 0x26):
                raise ValueError("未知扳机报文")
            packet[offset:offset + 11] = block
        return bytes(packet)


RESET = Output()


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
        self.thread = threading.Thread(target=self._run, name="petitpad-hid-output", daemon=True)

    def set(self, reader=None, state=RESET):
        generation = getattr(reader, "connection_generation", None)
        self.desired = (reader, state, time.perf_counter() + WRITER_LEASE_SECONDS, generation)
        self.wake.set()

    def _send(self, reader, state):
        try:
            write_out = getattr(reader, "write_output", None)
            if callable(write_out):
                if write_out(state):
                    return True
                err_msg = str(getattr(reader, "motor_error", "") or "震动输出写入失败")
            elif reader.write_feedback(state.encode()):
                return True
            else:
                err_msg = "HID 反馈报文写入失败"
        except Exception as exc:
            err_msg = f"{type(exc).__name__}: {exc}"
        self.errors += 1
        self.last_error = err_msg
        self.last_error_at = time.time()
        return False

    def _run(self):
        old = None
        generation = None
        refresh_at = None
        last = None
        pending_stop = None  # (reader, remaining_retries)
        try:
            while not self.done.is_set():
                timeout = .03 if refresh_at is None else max(0., min(.03, refresh_at - time.perf_counter()))
                self.wake.wait(timeout)
                self.wake.clear()
                reader, state, expires, requested_generation = self.desired
                current_generation = getattr(reader, "connection_generation", None)
                # Never replay a queued pulse from the previous connection.
                if time.perf_counter() >= expires or requested_generation != current_generation:
                    state = RESET
                if pending_stop is not None:
                    p_reader, remaining = pending_stop
                    if p_reader is reader:
                        pending_stop = None
                    elif self._send(p_reader, RESET) or remaining <= 1:
                        pending_stop = None
                    else:
                        pending_stop = (p_reader, remaining - 1)
                if old is not reader or generation != current_generation:
                    refresh_at = None
                    self.applied = (None, RESET)
                    if old is not None and old is not reader and last != RESET:
                        if not self._send(old, RESET):
                            pending_stop = (old, 4)
                    last, old, generation = None, reader, current_generation
                if reader is None:
                    continue
                if last is None or (last.audio != state.audio and (last.left or last.right)):
                    if not self._send(reader, RESET):
                        continue
                    last = RESET
                if last != state or (refresh_at is not None and time.perf_counter() >= refresh_at):
                    refresh_at = None
                    if not self._send(reader, state):
                        self.applied = (None, RESET)
                        last = None
                        continue
                    last = state
                    interval = getattr(reader, "rumble_refresh", 0)
                    if (state.left or state.right) and isinstance(interval, (int, float)) and interval > 0:
                        refresh_at = time.perf_counter() + interval
                self.applied = (reader, last)
        finally:
            targets = []
            if pending_stop is not None:
                targets.append(pending_stop[0])
            if old is not None and old not in targets:
                targets.append(old)
            for target in targets:
                for attempt in range(3):
                    if self._send(target, RESET):
                        break
                    if attempt < 2:
                        time.sleep(.01)

    def close(self):
        self.done.set()
        self.wake.set()
        if self.thread.is_alive():
            self.thread.join(1)
