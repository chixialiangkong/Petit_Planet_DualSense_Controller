"""PyInstaller 独立入口脚本（避免相对包导入问题）。"""
from gamepad.__main__ import main

if __name__ == "__main__":
    main()
