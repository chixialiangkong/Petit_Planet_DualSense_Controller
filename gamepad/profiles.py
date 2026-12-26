"""手柄原生布局档案与自动型号识别（支持国产手柄品牌识别并归入 Xbox 布局）。

每个档案保留厂商自己的按键命名与图标语义：
- Xbox（含所有国产与第三方 XInput 手柄）：ABXY，A 在下、B 在右，LB/RB/LT/RT
- PlayStation（DualSense / DualSense Edge / DualShock 4）：△○×□，L1/R1/L2/R2
- Switch（Switch Pro / Joy-Con）：任天堂 ABXY，A 在右、B 在下，L/R/ZL/ZR
"""
from __future__ import annotations

from .betop_kunpeng50 import BETOP_KUNPENG50_PIDS, BETOP_VID, is_betop_kunpeng50
from .betop_kunpeng20 import is_betop_kunpeng20, kunpeng20_display_name
from .model import Button, Glyph, Kind, Profile
from .mobapad_chitu import chitu_display_name, is_mobapad_chitu

FACE = "circle"
PILL = "pill"
TRIGGER = "trigger"
STICK = "stick"
DPAD = "dpad"


def _face(labels: tuple[str, str, str, str], accents: tuple[int, int, int, int]) -> dict[Button, Glyph]:
    """按 南/东/西/北 顺序生成四个面键。"""
    order = (Button.SOUTH, Button.EAST, Button.WEST, Button.NORTH)
    return {
        button: Glyph(label, FACE, accent, position)
        for button, label, accent, position in zip(order, labels, accents, ("下", "右", "左", "上"))
    }


PROFILE_XBOX = Profile(
    kind=Kind.XBOX,
    name="Xbox 无线控制器",
    vendor="Microsoft",
    glyphs={
        **_face(("A", "B", "X", "Y"), (7, 8, 1, 6)),
        Button.L1: Glyph("LB", PILL, 0),
        Button.R1: Glyph("RB", PILL, 0),
        Button.L2: Glyph("LT", TRIGGER, 0),
        Button.R2: Glyph("RT", TRIGGER, 0),
        Button.L3: Glyph("LS", STICK, 0),
        Button.R3: Glyph("RS", STICK, 0),
        Button.DPAD_UP: Glyph("↑", DPAD, 0),
        Button.DPAD_DOWN: Glyph("↓", DPAD, 0),
        Button.DPAD_LEFT: Glyph("←", DPAD, 0),
        Button.DPAD_RIGHT: Glyph("→", DPAD, 0),
        Button.START: Glyph("Menu", PILL, 0),
        Button.BACK: Glyph("View", PILL, 0),
        Button.GUIDE: Glyph("Xbox", FACE, 7),
        Button.SHARE: Glyph("Share", PILL, 0),
    },
    notes="ABXY 布局，A 在下、B 在右（含国产 XInput 手柄）",
)

PROFILE_PLAYSTATION = Profile(
    kind=Kind.PLAYSTATION,
    name="DualSense 无线控制器",
    vendor="Sony",
    glyphs={
        **_face(("×", "○", "□", "△"), (0, 0, 0, 0)),
        Button.L1: Glyph("L1", PILL, 0),
        Button.R1: Glyph("R1", PILL, 0),
        Button.L2: Glyph("L2", TRIGGER, 0),
        Button.R2: Glyph("R2", TRIGGER, 0),
        Button.L3: Glyph("L3", STICK, 0),
        Button.R3: Glyph("R3", STICK, 0),
        Button.DPAD_UP: Glyph("↑", DPAD, 0),
        Button.DPAD_DOWN: Glyph("↓", DPAD, 0),
        Button.DPAD_LEFT: Glyph("←", DPAD, 0),
        Button.DPAD_RIGHT: Glyph("→", DPAD, 0),
        Button.START: Glyph("Options", PILL, 0),
        Button.BACK: Glyph("Create", PILL, 0),
        Button.GUIDE: Glyph("PS", FACE, 1),
        Button.SHARE: Glyph("Mute", PILL, 0),
    },
    notes="△○×□ 几何符号，× 在下、○ 在右",
)

PROFILE_SWITCH = Profile(
    kind=Kind.SWITCH,
    name="Nintendo Switch Pro 控制器",
    vendor="Nintendo",
    glyphs={
        **_face(("B", "A", "Y", "X"), (9, 9, 9, 9)),
        Button.L1: Glyph("L", PILL, 0),
        Button.R1: Glyph("R", PILL, 0),
        Button.L2: Glyph("ZL", TRIGGER, 0),
        Button.R2: Glyph("ZR", TRIGGER, 0),
        Button.L3: Glyph("LS", STICK, 0),
        Button.R3: Glyph("RS", STICK, 0),
        Button.DPAD_UP: Glyph("↑", DPAD, 0),
        Button.DPAD_DOWN: Glyph("↓", DPAD, 0),
        Button.DPAD_LEFT: Glyph("←", DPAD, 0),
        Button.DPAD_RIGHT: Glyph("→", DPAD, 0),
        Button.START: Glyph("+", PILL, 0),
        Button.BACK: Glyph("−", PILL, 0),
        Button.GUIDE: Glyph("Home", FACE, 9),
        Button.SHARE: Glyph("Capture", PILL, 0),
    },
    notes="任天堂布局，A 在右、B 在下，与 Xbox 相反",
)

PROFILE_GENERIC = Profile(
    kind=Kind.GENERIC,
    name="通用 XInput 手柄",
    vendor="第三方",
    glyphs={
        **_face(("A", "B", "X", "Y"), (9, 9, 9, 9)),
        Button.L1: Glyph("LB", PILL, 0),
        Button.R1: Glyph("RB", PILL, 0),
        Button.L2: Glyph("LT", TRIGGER, 0),
        Button.R2: Glyph("RT", TRIGGER, 0),
        Button.L3: Glyph("LS", STICK, 0),
        Button.R3: Glyph("RS", STICK, 0),
        Button.DPAD_UP: Glyph("↑", DPAD, 0),
        Button.DPAD_DOWN: Glyph("↓", DPAD, 0),
        Button.DPAD_LEFT: Glyph("←", DPAD, 0),
        Button.DPAD_RIGHT: Glyph("→", DPAD, 0),
        Button.START: Glyph("Start", PILL, 0),
        Button.BACK: Glyph("Select", PILL, 0),
        Button.GUIDE: Glyph("Guide", FACE, 9),
        Button.SHARE: Glyph("Extra", PILL, 0),
    },
    notes="按 Xbox / XInput 标准 ABXY 归类",
)

PROFILES: dict[Kind, Profile] = {
    Kind.XBOX: PROFILE_XBOX,
    Kind.PLAYSTATION: PROFILE_PLAYSTATION,
    Kind.SWITCH: PROFILE_SWITCH,
    Kind.GENERIC: PROFILE_GENERIC,
}


def profile_for(kind: Kind) -> Profile:
    return PROFILES.get(kind, PROFILE_XBOX)


SONY_VID = 0x054C
NINTENDO_VID = 0x057E
MICROSOFT_VID = 0x045E

SONY_NAMES = {
    0x0CE6: "DualSense Wireless Controller",
    0x0DF2: "DualSense Edge Wireless Controller",
    0x05C4: "DualShock 4 无线控制器",
    0x09CC: "DualShock 4 无线控制器 v2",
    0x0CDA: "DualSense Wireless Controller",
}

NINTENDO_NAMES = {
    0x2069: "Nintendo Switch 2 Pro 控制器",
    0x2009: "Nintendo Switch Pro 控制器",
    0x2006: "Joy-Con (L)",
    0x2007: "Joy-Con (R)",
    0x200E: "N64 控制器",
    0x2017: "SNES 控制器",
}

XBOX_PIDS = {
    0x028E, 0x02D1, 0x02DD, 0x02E0, 0x02E3, 0x02E6, 0x02EA, 0x02FD,
    0x0B00, 0x0B05, 0x0B0A, 0x0B12, 0x0B13, 0x0B20, 0x0B21, 0x0B22,
}

# 国产与第三方手柄 VID 识别表 -> (品牌名, 是否国产品牌)
# 所有国产及第三方 XInput 手柄在准确识别品牌/型号后，统一归入 Kind.XBOX 布局。
DOMESTIC_AND_THIRD_PARTY_VIDS: dict[int, tuple[str, bool]] = {
    0x3285: ("飞智 Flydigi", True),
    0x0B43: ("飞智 Flydigi", True),
    0x2F24: ("盖世小鸡 GameSir", True),
    0x37D7: ("飞智 Flydigi", True),
    0x20BC: ("北通 BETOP", True),
    0x1A34: ("北通 BETOP", True),
    0x3537: ("盖世小鸡 GameSir", True),
    0x2E24: ("盖世小鸡 GameSir", True),
    0x357B: ("盖世小鸡 GameSir", True),
    0x2DC8: ("八位堂 8BitDo", True),
    0x2563: ("八位堂 8BitDo", True),
    0x352D: ("墨将 BIGBIG WON", True),
    0x31E3: ("谷粒 GuliKit", True),
    0x2345: ("雷神 Machenike", True),
    0x12BD: ("EasySMX 易速马", True),
    0x0079: ("国产通用手柄", True),
    0x1949: ("国产通用手柄", True),
    0x0F0D: ("HORI", False),
    0x20D6: ("PowerA", False),
    0x1532: ("Razer 雷蛇", False),
    0x046D: ("Logitech 罗技", False),
}

# 关键词识别表 -> (关键词, Kind, 品牌名, 是否国产品牌)
# 国产型号关键词（含英文子型号如 Direwolf / Vader / Apex / Cyclone / Asura 等）均自动识别并归为 Kind.XBOX。
BRAND_KEYWORDS: tuple[tuple[str, Kind, str, bool], ...] = (
    # PlayStation
    ("dualsense", Kind.PLAYSTATION, "Sony", False),
    ("dualshock", Kind.PLAYSTATION, "Sony", False),
    ("playstation", Kind.PLAYSTATION, "Sony", False),
    # Nintendo Switch
    ("switch", Kind.SWITCH, "Nintendo", False),
    ("joy-con", Kind.SWITCH, "Nintendo", False),
    ("pro controller", Kind.SWITCH, "Nintendo", False),
    # 飞智 Flydigi
    ("flydigi", Kind.XBOX, "飞智 Flydigi", True),
    ("飞智", Kind.XBOX, "飞智 Flydigi", True),
    ("direwolf", Kind.XBOX, "飞智 Flydigi", True),
    ("冰原狼", Kind.XBOX, "飞智 Flydigi", True),
    ("vader", Kind.XBOX, "飞智 Flydigi", True),
    ("黑武士", Kind.XBOX, "飞智 Flydigi", True),
    ("apex 5", Kind.XBOX, "飞智 Flydigi", True),
    ("apex5", Kind.XBOX, "飞智 Flydigi", True),
    ("apex 4", Kind.XBOX, "飞智 Flydigi", True),
    ("apex 3", Kind.XBOX, "飞智 Flydigi", True),
    ("八爪鱼", Kind.XBOX, "飞智 Flydigi", True),
    ("dune fox", Kind.XBOX, "飞智 Flydigi", True),
    ("沙漠狐", Kind.XBOX, "飞智 Flydigi", True),
    # 北通 BETOP
    ("betop", Kind.XBOX, "北通 BETOP", True),
    ("beitong", Kind.XBOX, "北通 BETOP", True),
    ("北通", Kind.XBOX, "北通 BETOP", True),
    ("asura", Kind.XBOX, "北通 BETOP", True),
    ("阿修罗", Kind.XBOX, "北通 BETOP", True),
    ("zeus", Kind.XBOX, "北通 BETOP", True),
    ("宙斯", Kind.XBOX, "北通 BETOP", True),
    ("kunpeng", Kind.XBOX, "北通 BETOP", True),
    ("鲲鹏", Kind.XBOX, "北通 BETOP", True),
    # 盖世小鸡 GameSir
    ("gamesir", Kind.XBOX, "盖世小鸡 GameSir", True),
    ("盖世小鸡", Kind.XBOX, "盖世小鸡 GameSir", True),
    ("小鸡", Kind.XBOX, "盖世小鸡 GameSir", True),
    ("cyclone", Kind.XBOX, "盖世小鸡 GameSir", True),
    ("风行者", Kind.XBOX, "盖世小鸡 GameSir", True),
    ("kaleid", Kind.XBOX, "盖世小鸡 GameSir", True),
    ("启明星", Kind.XBOX, "盖世小鸡 GameSir", True),
    ("tarantula", Kind.XBOX, "盖世小鸡 GameSir", True),
    ("超新星", Kind.XBOX, "盖世小鸡 GameSir", True),
    # 八位堂 8BitDo
    ("8bitdo", Kind.XBOX, "八位堂 8BitDo", True),
    ("八位堂", Kind.XBOX, "八位堂 8BitDo", True),
    ("猎户座", Kind.XBOX, "八位堂 8BitDo", True),
    # 墨将 BIGBIG WON
    ("bigbigwon", Kind.XBOX, "墨将 BIGBIG WON", True),
    ("bigbig won", Kind.XBOX, "墨将 BIGBIG WON", True),
    ("墨将", Kind.XBOX, "墨将 BIGBIG WON", True),
    ("rainbow 2", Kind.XBOX, "墨将 BIGBIG WON", True),
    ("blitz", Kind.XBOX, "墨将 BIGBIG WON", True),
    ("gale hall", Kind.XBOX, "墨将 BIGBIG WON", True),
    # 谷粒 GuliKit
    ("gulikit", Kind.XBOX, "谷粒 GuliKit", True),
    ("谷粒", Kind.XBOX, "谷粒 GuliKit", True),
    ("kingkong", Kind.XBOX, "谷粒 GuliKit", True),
    ("kk3", Kind.XBOX, "谷粒 GuliKit", True),
    ("kk2", Kind.XBOX, "谷粒 GuliKit", True),
    # 雷神 / 魔派 / 易速马 / 良值 / 莱仕达 / 澳加狮 / 致动 / 达尔优 / 雷柏
    ("machenike", Kind.XBOX, "雷神 Machenike", True),
    ("雷神", Kind.XBOX, "雷神 Machenike", True),
    ("mobapad", Kind.XBOX, "魔派 Mobapad", True),
    ("魔派", Kind.XBOX, "魔派 Mobapad", True),
    ("easysmx", Kind.XBOX, "EasySMX 易速马", True),
    ("易速马", Kind.XBOX, "EasySMX 易速马", True),
    ("iine", Kind.XBOX, "良值 IINE", True),
    ("良值", Kind.XBOX, "良值 IINE", True),
    ("pxn", Kind.XBOX, "莱仕达 PXN", True),
    ("莱仕达", Kind.XBOX, "莱仕达 PXN", True),
    ("aolion", Kind.XBOX, "澳加狮 Aolion", True),
    ("澳加狮", Kind.XBOX, "澳加狮 Aolion", True),
    ("zhidong", Kind.XBOX, "致动 Zhidong", True),
    ("致动", Kind.XBOX, "致动 Zhidong", True),
    ("dareu", Kind.XBOX, "达尔优 Dareu", True),
    ("达尔优", Kind.XBOX, "达尔优 Dareu", True),
    ("rapoo", Kind.XBOX, "雷柏 Rapoo", True),
    ("雷柏", Kind.XBOX, "雷柏 Rapoo", True),
    ("manba", Kind.XBOX, "Manba 曼巴", True),
    # 国际第三方与微软 Xbox
    ("hori", Kind.XBOX, "HORI", False),
    ("powera", Kind.XBOX, "PowerA", False),
    ("logitech", Kind.XBOX, "Logitech 罗技", False),
    ("罗技", Kind.XBOX, "Logitech 罗技", False),
    ("razer", Kind.XBOX, "Razer 雷蛇", False),
    ("雷蛇", Kind.XBOX, "Razer 雷蛇", False),
    ("xbox", Kind.XBOX, "Microsoft", False),
)


# 匹配常见的空格、连字符、接收器名称及中文型号。共享 ID 不能唯一确定型号时只按名称匹配。
_RUMBLE_MODELS = (
    ("飞智 Flydigi", ("dunefox", "沙漠狐")),
    ("飞智 Flydigi", ("direwolf4", "冰原狼4")),
    ("飞智 Flydigi", ("vader5s", "黑武士5s")),
    ("北通 BETOP", ("kunpeng", "鲲鹏", "btpkp")),
    ("盖世小鸡 GameSir", ("nova2lite", "novalite2", "启明星2")),
    ("盖世小鸡 GameSir", ("supernova", "超新星")),
)
_XUSB_NAMES = {
    (0x37D7, 0x2414): "飞智 冰原狼 4 (Direwolf 4)",
    (0x37D7, 0x2801): "飞智 黑武士 5S (Vader 5S)",
    (0x20BC, 0x5134): "北通鲲鹏 50 (BTP-KP50B)",
    (0x20BC, 0x514A): "北通鲲鹏 50 (BTP-KP50C)",
    (0x20BC, 0x5154): "北通 鲲鹏 BTP-KP40D",
    (0x3537, 0x100F): "盖世小鸡 启明星 2 (Nova 2 Lite)",
}


def rumble_model_vendor(name: str) -> str:
    compact = "".join(ch for ch in name.casefold() if ch.isalnum())
    for vendor, matches in _RUMBLE_MODELS:
        if any(alias in compact for alias in matches):
            return vendor
    return ""


def classify_detail(vid: int, pid: int, product_name: str = "") -> tuple[Kind, str, str, bool]:
    """精准识别手柄，返回 (归属布局 Kind, 展示型号名, 品牌名, 是否国产品牌)。

    规则：
    - Sony -> Kind.PLAYSTATION
    - Nintendo -> Kind.SWITCH
    - Microsoft Xbox -> Kind.XBOX
    - 所有国产及第三方 XInput 手柄 -> 保留精准品牌/型号名，统一归属 Kind.XBOX 布局。
    """
    name = (product_name or "").strip()
    lower = name.lower()

    # PC 有线和接收器共用这个 ID，Windows 的 XUSB 驱动可能只提供 Xbox 通用名。
    if (vid, pid) == (0x37D7, 0x2501):
        return Kind.XBOX, "飞智 八爪鱼 5 (Flydigi Apex 5)", "飞智 Flydigi", True
    if vid == NINTENDO_VID and pid in (0x2009, 0x2069):
        if is_mobapad_chitu(name):
            return Kind.SWITCH, chitu_display_name(name), "魔派 Mobapad", True
        return Kind.SWITCH, NINTENDO_NAMES[pid], "Nintendo", False
    model = _XUSB_NAMES.get((vid, pid))
    if model:
        return Kind.XBOX, model, DOMESTIC_AND_THIRD_PARTY_VIDS[vid][0], True
    # 赤兔只按产品名识别；通用 Xbox 360 / XInput 名称不会被误判。
    if is_mobapad_chitu(name, vid, pid):
        return Kind.XBOX, chitu_display_name(name), "魔派 Mobapad", True
    if is_betop_kunpeng50(vid, pid, name):
        display = BETOP_KUNPENG50_PIDS.get(pid) if vid == BETOP_VID else None
        return Kind.XBOX, display or (name if "鲲鹏" in name else f"北通鲲鹏 50 ({name})"), "北通 BETOP", True
    if is_betop_kunpeng20(vid, pid, name):
        # 独立识别鲲鹏 20：VID 与鲲鹏 50 相同但 PID/硬件不同，绝不复用鲲鹏 50 身份或调校预设。
        return Kind.XBOX, kunpeng20_display_name(vid, pid, name), "北通 BETOP", True
    vendor = rumble_model_vendor(name)
    if vendor:
        return Kind.XBOX, name, vendor, True

    # 1) 优先按产品名里的明确国产/品牌关键词识别（即使手柄在 XInput 模式下借用了 045E VID）
    for keyword, kind, brand, domestic in BRAND_KEYWORDS:
        if keyword in lower:
            if keyword == "xbox" and vid in DOMESTIC_AND_THIRD_PARTY_VIDS:
                break  # XUSB 驱动通用名不能覆盖已知的厂商 VID。
            if kind == Kind.PLAYSTATION and vid == SONY_VID:
                return kind, SONY_NAMES.get(pid, name), brand, False
            if kind == Kind.SWITCH and vid == NINTENDO_VID:
                return kind, NINTENDO_NAMES.get(pid, name), brand, False
            return kind, name, brand, domestic

    # 2) 按官方 VID 识别
    if vid == SONY_VID:
        return Kind.PLAYSTATION, SONY_NAMES.get(pid, name or "PlayStation 控制器"), "Sony", False
    if vid == NINTENDO_VID:
        return Kind.SWITCH, NINTENDO_NAMES.get(pid, name or "Nintendo 控制器"), "Nintendo", False
    if vid == MICROSOFT_VID:
        return Kind.XBOX, name or "Xbox 无线控制器", "Microsoft", False

    # 3) 按国产 / 第三方 VID 识别（统一归属 Xbox 布局）
    if vid in DOMESTIC_AND_THIRD_PARTY_VIDS:
        brand, domestic = DOMESTIC_AND_THIRD_PARTY_VIDS[vid]
        return Kind.XBOX, name or f"{brand} 手柄", brand, domestic

    # 4) 未匹配到具体品牌时按通用 XInput 归入 Xbox 布局
    return Kind.XBOX, name or "通用 Xbox / XInput 手柄", "第三方", False


def classify(vid: int, pid: int, product_name: str = "") -> tuple[Kind, str]:
    """按 VID/PID 与产品名判断手柄家族，返回 (归属家族, 展示名)。"""
    kind, name, _, _ = classify_detail(vid, pid, product_name)
    return kind, name
