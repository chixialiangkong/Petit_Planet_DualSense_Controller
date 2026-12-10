"""PyInstaller / 命令行独立入口脚本（避免相对包导入与工作目录依赖问题）。

UAC 提权重启后 Windows 常把新进程的工作目录重置为 C:\\Windows\\System32，
此时 `python -m gamepad` 找不到包会直接退出。这里先把脚本自身所在目录
加入 sys.path，再用绝对脚本路径启动，无论工作目录在哪里都能加载 gamepad。
"""
from __future__ import annotations

import sys
from pathlib import Path

_ROOT = str(Path(__file__).resolve().parent)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from gamepad.__main__ import main  # noqa: E402

if __name__ == "__main__":
    main()
