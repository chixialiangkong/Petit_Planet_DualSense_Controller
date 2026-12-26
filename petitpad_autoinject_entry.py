"""PyInstaller 入口：PetitPad + 自动注入原生手柄模式。"""
from __future__ import annotations

import sys
from pathlib import Path

_ROOT = str(Path(__file__).resolve().parent)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from petitpad_native_launcher import start_auto_inject  # noqa: E402
from gamepad.__main__ import main  # noqa: E402

if __name__ == "__main__":
    start_auto_inject()
    main()
