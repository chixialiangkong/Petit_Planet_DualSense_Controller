"""Check the 1280 x 720 fullscreen receiver trace captured by check_local_pad.py."""
import re
import sys
from pathlib import Path


def verify_mixed(text):
    active = 0
    starts = []
    moves = 0
    for line in text.splitlines():
        if not line.startswith("ACTION_"):
            continue
        action = line.split()[0].split("(")[0]
        points = [(int(x), int(y)) for x, y in re.findall(r"#\d+\((\d+),(\d+)\)", line)]
        if action == "ACTION_DOWN":
            assert active == 0 and len(points) == 1, line
            starts.append(points[0])
            active = 1
        elif action == "ACTION_POINTER_DOWN":
            assert active == 1 and len(points) == 2 and len(starts) == 1, line
            active = 2
        elif action == "ACTION_POINTER_UP":
            assert active == 2 and len(points) == 2, line
            active = 1
        elif action == "ACTION_MOVE":
            assert active == 2 and len(points) == 2 and points[0] == starts[0], line
            moves += 1
        elif action in ("ACTION_UP", "ACTION_CANCEL"):
            # Some kernels release the held button during unplug before the reader reports EOF.
            assert active == 1 and points == starts[-1:], line
            assert action == "ACTION_UP" or len(starts) == 5, line
            active = 0
        else:
            raise AssertionError(line)
    assert active == 0 and moves >= 3, (active, moves)
    assert starts == [(1007,588), (1215,51), (88,135), (67,46), (1007,588)], starts


if __name__ == "__main__":
    for name in sys.argv[1:]:
        text = Path(name).read_text(encoding="utf-8")
        verify_mixed(text)
        keys = re.findall(r"\b(DOWN|UP) (\w+) .*?src=257 dev=-1", text)
        expected = [("DOWN","W"),("DOWN","D"),("UP","D"),("UP","W")]
        for key in ["SHIFT_LEFT","CTRL_LEFT","T","C","M","Z","TAB","E","S"]:
            expected += [("DOWN",key),("UP",key)]
        assert keys == expected, keys
        assert "held=[]" in [s for s in text.splitlines() if "src=257 dev=-1" in s][-1]
        print(name, "PASS: 22 keyboard events, five touch sequences, no stuck inputs")
