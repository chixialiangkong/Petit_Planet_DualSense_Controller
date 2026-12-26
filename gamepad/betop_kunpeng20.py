"""Dedicated BETOP Kunpeng 20 (北通鲲鹏 20) identification.

This module ONLY identifies Kunpeng 20 and describes its connection modes.
It deliberately does NOT reuse the Kunpeng 50 preset/identity: despite sharing
the BETOP vendor ID, the two models have different PIDs and different hardware
(trigger vibration, mechanical ABXY, TMR sticks), so treating a Kunpeng 20 as a
Kunpeng 50 would be incorrect.

Public hardware facts (compiled from open sources, NOT vendor-confirmed for our
build; every PID below must still be validated on real hardware before any
capability is advertised as verified):

- Vendor ID: 0x20BC (BETOP / ShenZhen ShanWan).
- Observed Kunpeng 20 PIDs / product strings (open controller databases and
  open-source hardware notes):
    * 0x5191  BTP-KP20EB  — 2.4GHz receiver, standard XInput mode
    * 0x5190              — USB wired, standard XInput mode
    * 0x5172              — HID / keyboard-mouse fallback state
    * 0x5158  BTP-KP20D   — wired controller body (XINPUT WIRED interface)
    * 0x5159  BTP-KP20D   — 2.4GHz dongle (XINPUT DONGLE interface)
  A known variant uses receiver VID 0x20DD with PID 0x5191 in idle state.
- PC connection modes reported by open sources: USB wired XInput, 2.4GHz
  receiver XInput, Bluetooth XInput. A Switch-Pro profile also exists but is
  out of scope here.
- In standard XInput mode the controller exposes the normal 20-byte XInput
  report and two ERM motors via XInputSetState (low/high frequency), 0..65535.
  XInput does not expose independent trigger motors or HD audio haptics.

The 0x5158/0x5159 dongle/body interfaces may also enumerate a vendor HID page
(usage page 0x00FF / usage 0x0003, 64-byte reports, report id 0x02) that carries
battery/telemetry only. PetitPad does NOT send unknown output reports to that
interface; identification and diagnostics are provided so users can choose a
known-good connection mode.

Reference sources (public, retrieved 2026-12):
- https://gamepadla.com/beitong-kp20.html
- https://gyroscopegaming.com/controllers/beitong-kunpeng-20.html
- https://github.com/JimmyRespawn/vigil-watt/blob/main/docs/hardware/betop.md
All capability flags remain hardware_verified=False until real-device testing.
"""
from __future__ import annotations

BETOP_VID = 0x20BC
# Alternate receiver VID observed for one Kunpeng 20 dongle variant in idle state.
BETOP_RECEIVER_VID = 0x20DD

BETOP_KUNPENG20_ID = "betop_kunpeng_20"
BETOP_KUNPENG20_DISPLAY = "北通鲲鹏 20"

# Verified-from-open-sources PIDs only. Do not fabricate additional PIDs.
BETOP_KUNPENG20_PIDS: dict[int, str] = {
    0x5191: "北通鲲鹏 20 (BTP-KP20EB / 2.4G XInput)",
    0x5190: "北通鲲鹏 20 (USB 有线 XInput)",
    0x5172: "北通鲲鹏 20 (HID / 键鼠回退)",
    0x5158: "北通鲲鹏 20 (BTP-KP20D 有线本体)",
    0x5159: "北通鲲鹏 20 (BTP-KP20D 2.4G 接收器)",
}

# Compact lowercase alphanumeric tokens that unambiguously identify Kunpeng 20.
# "kunpeng20" and "鲲鹏20" are the canonical tokens; keep a few product-string
# variants but NEVER any generic Xbox / wireless-controller name.
_KP20_NAME_TOKENS = (
    "kunpeng20",
    "鲲鹏20",
    "btpkp20",
    "kp20a",
    "kp20b",
    "kp20d",
    "kp20eb",
    "kp20",
)

# Connection modes we can describe without claiming real-device verification.
CONNECTION_MODES: tuple[dict, ...] = (
    {
        "mode": "usb_xinput",
        "label": "USB 数据线 · PC/XInput",
        "input": "标准 XInput 20B 报文",
        "rumble": "XInputSetState 左右双马达",
        "verified": False,
    },
    {
        "mode": "receiver_24g_xinput",
        "label": "2.4G 接收器 · PC/XInput",
        "input": "标准 XInput 20B 报文",
        "rumble": "XInputSetState 左右双马达",
        "verified": False,
    },
    {
        "mode": "bluetooth_xinput",
        "label": "蓝牙 · PC/XInput",
        "input": "标准 XInput 20B 报文",
        "rumble": "XInputSetState 左右双马达",
        "verified": False,
    },
    {
        "mode": "vendor_hid",
        "label": "厂商 HID / 键鼠回退态",
        "input": "0x02 遥测报文（电量等），非标准游戏输入",
        "rumble": "不发送未知输出报文；需切换到 PC/XInput 模式",
        "verified": False,
    },
)


def _compact(text: str) -> str:
    return "".join(ch for ch in (text or "").casefold() if ch.isalnum())


def is_betop_kunpeng20(vid: int = 0, pid: int = 0, product_name: str = "") -> bool:
    """Return True only when VID/PID or an explicit product name reliably identifies Kunpeng 20.

    Generic Xbox names ("Xbox 360 Controller", "Xbox Wireless Controller") and
    Kunpeng 50 PIDs never match. A product-name token match is accepted because
    some XInput-capable variants enumerate with a generic Xbox VID/PID.
    """
    vid_i = int(vid or 0)
    pid_i = int(pid or 0)
    if vid_i in (BETOP_VID, BETOP_RECEIVER_VID) and pid_i in BETOP_KUNPENG20_PIDS:
        return True
    compact = _compact(product_name)
    if not compact:
        return False
    # Guard: never classify an obvious Kunpeng 50 token stream as 20.
    if "kunpeng50" in compact or "鲲鹏50" in compact:
        return False
    return any(tok in compact for tok in _KP20_NAME_TOKENS)


def use_receiver_camera(device, windows_version: tuple[int, int, int]) -> bool:
    """Only confirmed Win10 KP20 XInput receivers. Never infer a receiver from an Xbox slot."""
    major, _, build = windows_version
    if major != 10 or not 10240 <= build < 22000 or device is None:
        return False
    if (device.transport != "xinput" or device.native_hid or device.identity_stale
            or device.connection_mode not in ("2.4g_receiver", "dongle_24g")
            or device.connection_confidence not in ("high", "medium")
            or device.pid in (0x5190, 0x5158, 0x5172)):
        return False
    if not is_betop_kunpeng20(device.vid, device.pid, device.name):
        return False
    raw_name = getattr(device, "product_name", "") or device.name
    mode, confidence = infer_kunpeng20_connection(
        device.vid, device.pid, device.path, raw_name, device.transport,
        instance_id=device.instance_id,
    )
    return mode == "2.4g_receiver" and confidence in ("high", "medium")


def kunpeng20_display_name(vid: int = 0, pid: int = 0, product_name: str = "") -> str:
    """Preferred human-readable model name; keeps a specific variant when known."""
    if int(vid or 0) in (BETOP_VID, BETOP_RECEIVER_VID):
        specific = BETOP_KUNPENG20_PIDS.get(int(pid or 0))
        if specific:
            return specific
    return BETOP_KUNPENG20_DISPLAY


def infer_kunpeng20_connection(
    vid: int = 0,
    pid: int = 0,
    hid_path: str = "",
    product_name: str = "",
    transport: str = "",
    *,
    instance_id: str = "",
) -> tuple[str, str]:
    """Infer Kunpeng 20 connection mode and identification confidence.

    Priority strictly respects physical OS transport evidence first:
    1. Explicit Bluetooth Classic / BLE path/enumerator ALWAYS wins over candidate USB PIDs.
    2. Explicit BETOP 2.4G receiver VID/PID (0x20DD, 0x5191, 0x5159) or dongle tokens.
    3. Explicit BETOP USB wired PID (0x5190, 0x5158) or wired tokens.
    4. Vendor HID fallback PID (0x5172, read-only/diagnostic).
    5. Otherwise returns ``("unconfirmed", "low")`` — never fabricates a transport.
    """
    if not is_betop_kunpeng20(vid, pid, product_name):
        return ("unconfirmed", "none")
    vid_i = int(vid or 0)
    pid_i = int(pid or 0)
    path_l = f"{hid_path or ''} {instance_id or ''}".lower()
    trans_l = str(transport or "").lower()
    # 1) Explicit Bluetooth evidence ALWAYS overrides candidate USB/dongle PID tables
    if ("bthle" in path_l or "00001812" in path_l or "ble" in trans_l):
        return ("bluetooth_ble", "high")
    if ("bth" in path_l or "00001124" in path_l or "bthenum" in path_l
            or "bluetooth" in path_l or trans_l == "hid-bt"):
        return ("bluetooth_classic", "high")
    # 2) Explicit BETOP PIDs
    if vid_i in (BETOP_VID, BETOP_RECEIVER_VID):
        if pid_i in (0x5191, 0x5159) or vid_i == BETOP_RECEIVER_VID:
            return ("2.4g_receiver", "high")
        if pid_i in (0x5190, 0x5158):
            return ("usb_wired", "high")
        if pid_i == 0x5172:
            return ("vendor_hid", "high")
    # 3) Explicit product name hints (never generic Xbox names)
    compact = _compact(product_name)
    if "bluetooth" in compact or "ble" in compact or "蓝牙" in compact:
        return ("bluetooth", "medium")
    if any(tok in compact for tok in ("dongle", "receiver", "24g", "kp20eb", "接收器")):
        return ("2.4g_receiver", "medium")
    if "wired" in compact or "usb" in compact or "有线" in compact:
        return ("usb_wired", "medium")
    return ("unconfirmed", "low")


def connection_advice(product_name: str = "", transport: str = "") -> str:
    """Actionable, non-fabricated guidance when the device is not in XInput mode."""
    compact = _compact(product_name)
    if "hid" in compact or "keyboard" in compact or "回退" in compact:
        return "请通过手柄模式键将鲲鹏 20 切到 PC/XInput 模式后再进游戏。"
    if str(transport).lower() in ("hid", "hid-bt"):
        return "当前为厂商 HID 通道，仅供识别/诊断；请使用 PC/XInput 模式获得完整按键与双马达震动。"
    return "确认手柄处于 PC/XInput 模式；若机身震动被关闭，请在北通智控或组合键中重新开启。"
