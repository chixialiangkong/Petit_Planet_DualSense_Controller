"""Verify the capabilities of a freshly built PetitPad EXE without starting it."""
from __future__ import annotations

import argparse
import dis
from pathlib import Path

from PyInstaller.archive.readers import CArchiveReader


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("exe", type=Path)
    parser.add_argument("--check-source", action="store_true", help="validate normal full release against this source tree")
    parser.add_argument("variant", choices=("full", "lite"))
    args = parser.parse_args()
    expected = args.variant == "full"

    archive = CArchiveReader(str(args.exe))
    required_assets = {"ui/index.html", "ui/workbench.css", "ui/workbench-api.js", "ui/workbench.js"}
    required_assets.update({
        "ui/feedback.css", "ui/feedback.js", "PetitAudio.dll",
        "assets/haptics/movement/Footstep.json",
        "assets/haptics/impact/JumpTakeoff.json",
        "assets/haptics/impact/Landing.json",
        "assets/haptics/collection/TreeChop.json",
        "assets/haptics/collection/MiningHit.json",
        "assets/haptics/fishing/FishingBite.json",
        "assets/haptics/fishing/FishingPull.json",
        "assets/haptics/interface/UIConfirm.json",
    })
    repo_root = Path(__file__).resolve().parent.parent
    haptics_dir = repo_root / "assets" / "haptics"
    if haptics_dir.is_dir():
        for item in haptics_dir.glob("*/*.json"):
            required_assets.add(item.relative_to(repo_root).as_posix())
    missing = required_assets - {name.replace("\\", "/") for name in archive.toc}
    if any(name.replace(chr(92), "/").startswith("assets/haptics/environment/") for name in archive.toc):
        parser.error("retired environmental rumble assets included")
    if missing:
        parser.error(f"missing workbench assets: {', '.join(sorted(missing))}")
    toc_lower = [name.replace("\\", "/").lower() for name in archive.toc]
    leaked = [
        name for name in toc_lower
        if any(bad in name for bad in ("settings.json", "verified.txt", "unlabelled/", "haptics.json", ".wav", ".pcm"))
    ]
    if leaked:
        parser.error(f"developer personal files leaked into EXE: {', '.join(sorted(leaked))}")
    pyz = archive.open_embedded_archive("PYZ.pyz")
    for required_mod in (
        "gamepad.mobapad_chitu",
        "gamepad.betop_kunpeng50",
        "gamepad.betop_kunpeng20",
        "gamepad.diagnostics_export",
        "gamepad.pxn_p50s",
        "gamepad.feedback_fallback",
        "gamepad.feedback_state",
        "gamepad.feedback_diag",
        "gamepad.feedback_service",
        "gamepad.feedback_capture",
        "gamepad.feedback_driver_state",
        "gamepad.feedback_manual",
        "gamepad.feedback_tuning",
        "gamepad.fishing_vision",
        "gamepad.feedback_render",
        "gamepad.instance_lock",
        "gamepad.input_trace",
        "gamepad.winmm_axes",
    ):
        if required_mod not in pyz.toc:
            parser.error(f"missing required module in PYZ: {required_mod}")
    code = pyz.extract("gamepad.menu_navigation")
    if code is None:
        parser.error("the menu navigation module is missing")
    instructions = list(dis.get_instructions(code))
    availability = [
        previous.argval
        for previous, current in zip(instructions, instructions[1:])
        if current.opname == "STORE_NAME" and current.argval == "AVAILABLE"
        and previous.opname == "LOAD_CONST"
    ]
    if len(availability) != 1 or availability[0] is not expected:
        parser.error(f"unexpected menu navigation flag for the {args.variant} bundle")
    if ("PIL.ImageGrab" in pyz.toc) != expected:
        parser.error(f"unexpected screenshot dependency for the {args.variant} bundle")

    if args.check_source:
        if not expected:
            parser.error("source comparison requires a full release")
        for name in toc_lower:
            if (name.startswith("native/") or "inject" in name or name.endswith((".json", ".txt"))
                    and not name.startswith("assets/haptics/") and
                    any(s in name for s in ("bindings", "config", "samples/", "preset"))):
                parser.error("unexpected release entry: " + name)
        paths = {name.replace("\\", "/"): name for name in archive.toc}
        for asset in required_assets:
            path = repo_root / ("build/haptics/PetitAudio.dll" if asset == "PetitAudio.dll" else asset)
            if archive.extract(paths[asset]) != path.read_bytes():
                parser.error("resource mismatch: " + asset)
        modules = [name for name in pyz.toc if name == "gamepad" or name.startswith("gamepad.")]
        for name in modules:
            code = pyz.extract(name)
            path = repo_root / ("gamepad/__init__.py" if name == "gamepad" else name.replace(".", "/") + ".py")
            if code != compile(path.read_bytes(), code.co_filename, "exec", dont_inherit=True):
                parser.error("code mismatch: " + name)
        print(f"Matched {len(modules)} gamepad modules and {len(required_assets)} resources (including DLL)")

    print(f"[PetitPad] Verified {args.variant} bundle: menu_nav_available={str(expected).lower()}")


if __name__ == "__main__":
    main()
