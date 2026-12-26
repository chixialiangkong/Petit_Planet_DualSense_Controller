"""Run against one unlocked development device. Only tap identified PetitPad controls."""
import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET


def adb(*args):
    return subprocess.check_output(["adb", *args], timeout=35).decode("utf-8", "replace")


def controls():
    path = "/data/local/tmp/petitpad-controls.xml"
    for _ in range(4):
        if "dumped" in adb("shell", "uiautomator", "dump", path):
            break
        time.sleep(.6)
    else:
        raise RuntimeError("No active UI tree")
    root = ET.fromstring(adb("exec-out", "cat", path))
    return {node.get("text"): list(map(int, re.findall(r"\d+", node.get("bounds"))))
            for node in root.iter("node") if node.get("text")
            and node.get("package") in ("io.petitpad.poc", "io.petitpad.receiver")}


if __name__ == "__main__":
    for action in sys.argv[1:]:
        if action == "open":
            adb("shell", "am", "start", "-W", "-n", "io.petitpad.poc/.MainActivity")
        elif action == "show":
            print(controls())
        else:
            items = controls()
            if action not in items:
                raise SystemExit(f"Missing {action} in {items}")
            l, t, r, b = items[action]
            adb("shell", "input", "tap", str((l+r)//2), str((t+b)//2))
        time.sleep(0.8)
