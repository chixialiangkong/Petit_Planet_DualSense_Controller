"""Test the active PetitPad keyboard target. Physical devices require --device."""
import re
import sys
import time
from device_ui import adb


def shell(command):
    return adb("shell", command)


def windows():
    data = shell("dumpsys window windows")
    assert "io.petitpad.receiver/.KeyTestActivity" in data or "io.petitpad.receiver.KeyTestActivity" in data
    result = {}
    for block in re.split(r"Window #\d+ Window\{", data):
        name = re.match(r"\w+ u0 PetitPad-([^}]+)}:", block)
        frame = re.search(r" frame=\[(\d+),(\d+)\]\[(\d+),(\d+)\]", block)
        if name and frame:
            l, t, r, b = map(int, frame.groups())
            result[name[1]] = f"{(l+r)//2} {(t+b)//2}"
    return result


if __name__ == "__main__":
    assert adb("get-serialno").strip().startswith("emulator-") or sys.argv[1:] == ["--device"]
    assert "io.petitpad.receiver.KeyTestActivity" in shell("dumpsys window | grep mCurrentFocus")
    keys = windows()
    log = lambda: adb("logcat", "-d", "-v", "raw", "-s", "PadReceiver:I")
    before = log()
    tap = lambda name: "input tap " + keys[name]
    names = "W A S D Space Shift Ctrl Alt Enter Esc Tab".split()
    ops = ["input swipe {0} {0} 750".format(keys["W"])]
    ops += list(map(tap, ["锁定", "W", "Shift", "W", "Shift", "锁定", *names, "锁定", "A", "结束"]))
    shell("; ".join(ops))
    time.sleep(1)
    trace = log().removeprefix(before)
    print(trace)
    held = {}
    events = []
    repeated = False
    for action, code, count, meta, start in re.findall(
            r"(DOWN|UP) (\w+) .*?×(\d+) meta=(\d+) dt=(\d+) src=257 dev=-1", trace):
        if int(count):
            assert held[code] == start
            repeated = True
            continue
        events.append((action, code, int(meta)))
        if action == "DOWN":
            assert code not in held
            held[code] = start
        else:
            assert held.pop(code) == start
    assert not held and repeated
    assert events[2:6] == [("DOWN","W",0),("DOWN","SHIFT_LEFT",65),("UP","W",65),("UP","SHIFT_LEFT",0)]
    assert len(set(code for _, code, _ in events)) == 11
    assert events[-1] == ("UP", "A", 0)
    print("P1 PASS")
