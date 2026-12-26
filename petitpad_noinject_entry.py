"""PyInstaller 入口：PetitPad 不注入版（原生手柄适配，不触碰游戏进程）。"""
from __future__ import annotations

import sys
from pathlib import Path

_ROOT = str(Path(__file__).resolve().parent)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from gamepad.__main__ import main  # noqa: E402

if __name__ == "__main__":
    main()
