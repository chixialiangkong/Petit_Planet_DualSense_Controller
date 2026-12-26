"""DualSense 原生触觉反馈：手柄震动 + 自适应扳机震动（USB / 蓝牙 output report 构造）。

协议依据（Linux hid-playstation.c / SDL_hidapi_ps5.c 交叉核对）：
  - USB output report ID 0x02，47 字节 payload：
      [1]     flags_1：0x01 COMPATIBLE_VIBRATION（允许马达仿真）、
              0x02 HAPTICS_SELECT（选择传统马达/关闭音频触觉）、0x04 右扳机 FFB、0x08 左扳机 FFB
              注意：Linux 驱动停止传统马达时同样置位 0x01|0x02 并写入零马达值；
              仅把 flags 清零会切回音频触觉模式，不等价于显式马达归零。
      [2]     flags_2：0x10 允许玩家指示灯、0x40 允许马达功率
      [3]     高频/右马达，[4] 低频/左马达（0-255）
      [11..21] 右扳机：mode + 10 参数
      [22..32] 左扳机：mode + 10 参数
  - 扳机震动 mode = 0x26：
      [+0] mode 0x26
      [+1..2] 10 位区域掩码（小端）；每个 bit 代表一个扳机行程区域
      [+3..6] 每区域 3bit 强度，打包进 4 字节（小端）
      [+9]   频率（1-255，近似 Hz）= parameters[8]
  - 扳机关闭 mode = 0x05（disengage）
  - 蓝牙 output report ID 0x31：1 字节 report id + 1 字节序号/标志（高 4 位序号、
    低 4 位 tag=0；Linux hid-playstation / dualsensectl 约定，SDL 固定写 0x00）
    + 1 字节 tag(0x10) + 47 字节 payload + 24 字节 reserved + 4 字节 CRC32；
    CRC 以 0xA2 为种子，覆盖除最后 4 字节外的全部字节（小端写入）。

本模块只负责构造字节，不做任何设备 I/O，便于纯单元测试。
"""
from __future__ import annotations

import zlib

# ---- output report 常量 ----
OUTPUT_USB_REPORT_ID = 0x02
OUTPUT_BT_REPORT_ID = 0x31
OUTPUT_BT_TAG = 0x10
BT_CRC_SEED = 0xA2
REPORT_LEN = 48  # USB payload 47 字节 + report id；保留第 48 字节以兼容既有 rumble 实现

FLAG_RUMBLE_EMULATION = 0x01
FLAG_RUMBLE_NO_HAPTICS = 0x02
FLAG_RIGHT_TRIGGER = 0x04
FLAG_LEFT_TRIGGER = 0x08
FLAG_PLAYER_LED = 0x10
FLAG_MOTOR_POWER = 0x40

# ---- 扳机 effect mode ----
TRIGGER_OFF = 0x05        # disengage
TRIGGER_VIBRATION = 0x26  # 扳机震动（本次目标）
TRIGGER_FEEDBACK = 0x21   # 线性阻力（保留供扩展）
TRIGGER_WEAPON = 0x25     # 武器/扳机咔哒（保留供扩展）

TRIGGER_BLOCK_OFFSET_RIGHT = 11
TRIGGER_BLOCK_OFFSET_LEFT = 22
TRIGGER_BLOCK_LEN = 11
FREQUENCY_PARAM_OFFSET = 8  # 扳机块内 parameters[8]


def _clamp_u8(value: float) -> int:
    return max(0, min(255, int(round(value))))


def build_trigger_vibration(
    strength: float,
    frequency: int,
    *,
    start_zone: int = 0,
    zone_count: int = 10,
    ramp: bool = False,
) -> bytes:
    """构造一段 11 字节的扳机震动 effect（mode 0x26）。

    strength: 0.0-1.0，映射到每区域 0-7 档强度。
    frequency: 1-255，近似 Hz。
    start_zone/zone_count: 作用区域范围（0-9），默认全行程。
    ramp: True 时强度随扳机行程线性递增（捕捉昆虫的「线性扳机」手感），
          False 时全行程等强（普通扳机震动）。
    """
    if not 0.0 <= strength <= 1.0:
        raise ValueError("strength must be in [0, 1]")
    if not 1 <= frequency <= 255:
        raise ValueError("frequency must be in [1, 255]")
    start = max(0, min(9, int(start_zone)))
    count = max(1, min(10 - start, int(zone_count)))

    block = bytearray(TRIGGER_BLOCK_LEN)
    block[0] = TRIGGER_VIBRATION

    # 区域掩码：从 start 起连续 count 个 1（10 位，小端）
    zone_bits = ((1 << count) - 1) << start
    block[1] = zone_bits & 0xFF
    block[2] = (zone_bits >> 8) & 0xFF

    # 每区域 3bit 强度，小端打包进 4 字节
    top = max(0, min(7, int(round(strength * 7))))
    packed = 0
    for index, zone in enumerate(range(start, start + count)):
        # 线性递增：从 1 档起步，逐步升到 top；末档保证非零，避免扳机到底反而没反馈。
        level = max(1, round(1 + (top - 1) * index / max(1, count - 1))) if ramp else top
        packed |= min(7, level) << (3 * zone)
    for i in range(4):
        block[3 + i] = (packed >> (8 * i)) & 0xFF

    block[FREQUENCY_PARAM_OFFSET + 1] = _clamp_u8(frequency)  # +1 = 块内 parameters[8]
    return bytes(block)


def build_trigger_off() -> bytes:
    """构造 11 字节的扳机关闭 effect（mode 0x05）。"""
    block = bytearray(TRIGGER_BLOCK_LEN)
    block[0] = TRIGGER_OFF
    return bytes(block)


def build_usb_report(
    rumble: float = 0.0,
    *,
    trigger_strength: float = 0.0,
    trigger_frequency: int = 40,
    trigger: str = "both",
    trigger_ramp: bool = False,
    high: float | None = None,
    low: float | None = None,
) -> bytes:
    """构造 USB output report（48 字节，含 report id 0x02）。

    rumble: 0.0-1.0 手柄震动强度（现有兼容马达）。
    high/low: 分别覆盖高频(右)与低频(左)马达强度，用于下沉感/步伐感；
              未给出时两者都等于 rumble。
    trigger_strength: 0.0-1.0 扳机震动强度；0 表示不启用扳机震动。
    trigger_ramp: True 时扳机强度随行程线性递增（捕捉昆虫）。
    trigger: 'left' / 'right' / 'both'。
    """
    if not 0.0 <= rumble <= 1.0:
        raise ValueError("rumble must be in [0, 1]")
    if not 0.0 <= trigger_strength <= 1.0:
        raise ValueError("trigger_strength must be in [0, 1]")
    if trigger not in ("left", "right", "both"):
        raise ValueError("trigger must be left/right/both")
    high = rumble if high is None else high
    low = rumble if low is None else low
    for name, value in (("high", high), ("low", low)):
        if not 0.0 <= value <= 1.0:
            raise ValueError(f"{name} must be in [0, 1]")

    pkt = bytearray(REPORT_LEN)
    pkt[0] = OUTPUT_USB_REPORT_ID

    enable_rumble = high > 0.0 or low > 0.0
    enable_right = trigger_strength > 0.0 and trigger in ("right", "both")
    enable_left = trigger_strength > 0.0 and trigger in ("left", "both")

    flags = 0
    if enable_rumble:
        flags |= FLAG_RUMBLE_EMULATION | FLAG_RUMBLE_NO_HAPTICS
    if enable_right:
        flags |= FLAG_RIGHT_TRIGGER
    if enable_left:
        flags |= FLAG_LEFT_TRIGGER
    pkt[1] = flags

    if enable_rumble:
        pkt[3] = _clamp_u8(high * 255)  # 高频/右马达
        pkt[4] = _clamp_u8(low * 255)   # 低频/左马达

    # 扳机块每包都写：启用的写震动 effect，未启用的写 disengage。
    # 关键：即使本次只发马达震动，也必须显式关闭扳机，避免上一包的震动持续运行。
    vib = build_trigger_vibration(
        trigger_strength, trigger_frequency, ramp=trigger_ramp
    ) if (enable_right or enable_left) else None
    off = build_trigger_off()
    pkt[TRIGGER_BLOCK_OFFSET_RIGHT:TRIGGER_BLOCK_OFFSET_RIGHT + TRIGGER_BLOCK_LEN] = vib if enable_right else off
    pkt[TRIGGER_BLOCK_OFFSET_LEFT:TRIGGER_BLOCK_OFFSET_LEFT + TRIGGER_BLOCK_LEN] = vib if enable_left else off

    return bytes(pkt)


def build_bt_report(usb_payload: bytes, sequence: int = 0) -> bytes:
    """把 47 字节 USB payload 包成蓝牙 output report（0x31 + CRC32）。

    usb_payload: 不含 report id 的 47 字节（即 build_usb_report()[1:48]）。
    """
    if len(usb_payload) != REPORT_LEN - 1:
        raise ValueError(f"bt payload must be {REPORT_LEN - 1} bytes")
    body = bytearray()
    body.append(OUTPUT_BT_REPORT_ID)
    # Linux hid-playstation / dualsensectl: 高 4 位为递增序号，低 4 位 tag=0。
    body.append((sequence & 0x0F) << 4)
    body.append(OUTPUT_BT_TAG)
    body.extend(usb_payload)
    body.extend(bytes(24))  # reserved
    crc_input = bytes([BT_CRC_SEED]) + bytes(body)
    crc = zlib.crc32(crc_input) & 0xFFFFFFFF
    body.extend(crc.to_bytes(4, "little"))
    return bytes(body)


def build_ds4_usb_report(left: float = 0.0, right: float = 0.0) -> bytes:
    """Build a 32-byte Sony DualShock 4 USB output report (report ID 0x05).

    Byte 1 flag 0x01 enables standard rumble without touching LED or flash state.
    Byte 4 = weak/high-frequency right motor (0..255), byte 5 = strong/low-frequency left motor (0..255).
    """
    l_val = max(0.0, min(1.0, float(left)))
    r_val = max(0.0, min(1.0, float(right)))
    pkt = bytearray(32)
    pkt[0] = 0x05
    pkt[1] = 0x01
    pkt[4] = _clamp_u8(r_val * 255)
    pkt[5] = _clamp_u8(l_val * 255)
    return bytes(pkt)


def build_ds4_bt_report(left: float = 0.0, right: float = 0.0) -> bytes:
    """Build a 78-byte Sony DualShock 4 Bluetooth output report (report ID 0x11 + CRC32)."""
    l_val = max(0.0, min(1.0, float(left)))
    r_val = max(0.0, min(1.0, float(right)))
    body = bytearray(74)
    body[0] = 0x11
    body[1] = 0xC0  # HID + CRC enable
    body[2] = 0x20
    body[3] = 0x01  # enable rumble only (leave LED unchanged)
    body[6] = _clamp_u8(r_val * 255)
    body[7] = _clamp_u8(l_val * 255)
    crc = zlib.crc32(bytes([BT_CRC_SEED]) + bytes(body)) & 0xFFFFFFFF
    body.extend(crc.to_bytes(4, "little"))
    return bytes(body)
