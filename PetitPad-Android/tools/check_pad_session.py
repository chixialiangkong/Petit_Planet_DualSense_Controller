"""Direct protocol regression with a Bluetooth uinput fixture on a disposable AVD."""
import json, os, re, subprocess, sys, time
from pathlib import Path
from device_ui import adb
from pad_fixture import sequence
from check_mixed_trace import verify_mixed

assert os.environ.get("ANDROID_SERIAL", "").startswith("emulator-")
assert adb("shell","getprop","ro.kernel.qemu").strip() == "1"
assert "PetitPadApi" in adb("emu","avd","name")
package = "io.petitpad.receiver"
uid = re.search("package:"+re.escape(package)+r" uid:(\d+)",adb("shell","pm list packages -U "+package))[1]
apk = adb("shell","pm path io.petitpad.poc").strip().split(":")[-1]
mixed = "--keys" not in sys.argv
rotate = "--rotate" in sys.argv
home = "--home" in sys.argv
alias = "--alias" in sys.argv
adb("shell","wm user-rotation lock 1")
adb("shell","am start -W -n io.petitpad.poc/.MainActivity")
time.sleep(.8)
events = sequence(mixed,4500,"Wireless Controller" if alias else "DualSense Wireless Controller")
path = Path("build/pad042.json")
path.write_text("\n".join(map(json.dumps,events)),encoding="utf8")
adb("push",str(path),"/data/local/tmp/pad042.json")
before = adb("logcat","-d","-v","raw","-s","PadMixed:I","PadReceiver:I")
pad = subprocess.Popen(["adb","shell","uinput","/data/local/tmp/pad042.json"])
p = subprocess.Popen(["adb","shell","-T",f"CLASSPATH={apk} /system/bin/app_process / io.petitpad.poc.local.LocalInputMain"],
    stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True,encoding="utf-8")
def cmd(line):
    if line:
        p.stdin.write(line+"\n")
        p.stdin.flush()
    response = p.stdout.readline().strip()
    assert response.startswith("PP1 "),response
    return response[4:]
try:
    assert cmd("") == "READY 2000 true true"
    assert cmd(f"open {uid} {package}") == "true"
    bindings = ("799606 961022 111 79258 59 113 61 33 41 54 48 31 63117 0 0 0 51 47 29 32 -4 -3 -2 -1"
                if mixed else "62 34 111 46 59 113 61 33 41 54 48 31 66 0 0 0 51 47 29 32 0 0 0 0")
    assert cmd("prepare "+bindings) == "true"
    start=time.monotonic()
    while cmd("ready")!="true":
        reason=cmd("error")
        assert reason=="-" and time.monotonic()-start < 4, reason
        time.sleep(.05)
    print("ready before game launch",round(time.monotonic()-start,3),flush=True)
    assert "Status: ok" in adb("shell","am start -W -n io.petitpad.receiver/.KeyTestActivity")
    assert cmd("foreground")=="true"
    size=re.search(r"cur=(\d+)x(\d+)",adb("shell","dumpsys window displays | grep cur="))
    w,h=map(int,size.groups())
    if mixed:
        assert cmd("pad 1000 600")=="false"
    assert cmd(f"pad {w} {h}")=="true"
    print("active",w,h,flush=True)
    for i in range(90):
        time.sleep(.16)
        if (rotate or home) and i==4:
            adb("shell","wm user-rotation lock 0" if rotate else "input keyevent HOME")
            time.sleep(.8)
            assert cmd("foreground")=="false"
            break
        if cmd("error")!="-" or pad.poll() is not None: break
    status=cmd("release")
    print("release",status,flush=True)
    assert status=="0" and cmd("release")=="0"
    p.stdin.write("end\n")
    p.stdin.flush()
    p.wait(5)
    pad.wait(18)
    time.sleep(.4)
    trace=adb("logcat","-d","-v","raw","-s","PadMixed:I","PadReceiver:I").removeprefix(before)
    print(trace)
    keys=re.findall(r"\b(DOWN|UP) (\w+) .*?src=257 dev=-1",trace)
    if rotate or home:
        assert not keys and "ACTION_DOWN" not in trace
    else:
        if mixed and (w,h)==(1280,720): verify_mixed(trace)
        expected=[("DOWN","W"),("DOWN","D")]
        if not mixed: expected += [("DOWN","SPACE"),("UP","SPACE")]
        expected += [("UP","D"),("UP","W")]
        for key in ["F","R","SHIFT_LEFT","CTRL_LEFT","ENTER","T","C","M","Z","TAB","E","S"]:
            if mixed and key in ("F","R","ENTER"): continue
            expected += [("DOWN",key),("UP",key)]
        assert keys==expected,keys
        assert "held=[]" in [s for s in trace.splitlines() if "src=257 dev=-1" in s][-1]
        if mixed:
            assert trace.count("ACTION_DOWN")==5 and trace.count("ACTION_UP")+trace.count("ACTION_CANCEL")==5
    print("PASS",len(keys),"keyboard events")
finally:
    p.stdin.close()
    if p.poll() is None: p.wait(8)
    pad.wait(18)
    adb("shell","wm user-rotation lock 0")
