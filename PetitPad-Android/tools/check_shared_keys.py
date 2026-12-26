"""Hold two copies of W on the disposable test AVD, then release them separately."""
import json, os, re, subprocess, time
from device_ui import adb,controls
from check_keys import windows
assert os.environ.get("ANDROID_SERIAL", "").startswith("emulator-")
assert adb("shell","getprop","ro.kernel.qemu").strip() == "1"
assert "PetitPadApi" in adb("emu","avd","name")
app = "io.petitpad.poc"
file = "files/profiles/io.petitpad.receiver.json"
original = adb("shell","run-as",app,"cat",file)
profile = json.loads(original)
assert profile["mode"]=="KEYBOARD" and profile["game"]["packageName"]=="io.petitpad.receiver"
def write(text):
    subprocess.run(["adb","shell","-T",f"run-as {app} sh -c 'cat > {file}'"],input=text.encode(),check=True)
def start():
    adb("shell","am start -W -f 0x10008000 -n io.petitpad.poc/.MainActivity")
    time.sleep(1)
    ui=controls()
    assert "输入靶场" in ui and any(t.startswith("本机模式") for t in ui),ui
    l,t,r,b=ui["启动游戏 · 屏幕键盘"]
    adb("shell",f"input tap {(l+r)//2} {(t+b)//2}")
    for _ in range(12):
        time.sleep(.35)
        if "PetitPad-W" in adb("shell","dumpsys window windows"): break
    time.sleep(.3)
    return windows()
def log():
    return adb("logcat","-d","-v","raw","-s","PadReceiver:I")
adb("shell","cmd appops set io.petitpad.poc SYSTEM_ALERT_WINDOW allow")
try:
    buttons=profile["layout"]["keys"]
    other=next(k for k in buttons if k["text"]=="A")
    other.update(code=51,text="W2")
    write(json.dumps(profile))
    keys=start()
    before=log()
    def tap(name):
        adb("shell","input tap "+keys[name])
    tap("锁定")
    tap("W")
    tap("W2")
    time.sleep(.75)
    both=log().removeprefix(before)
    tap("W")
    time.sleep(.5)
    one=log().removeprefix(before+both)
    tap("W2")
    time.sleep(.25)
    trace=log().removeprefix(before)
    print(trace)
    assert both.count("DOWN W ")>=3 and "UP W " not in both
    assert one.count("DOWN W ")>=2 and "UP W " not in one
    assert trace.count("UP W ")==1 and "held=[]" in trace.strip().splitlines()[-1]
    assert len(set(re.findall(r"dt=(\d+) src=257", trace)))==1
    print("PASS shared W kept repeating with both held and after first release")
    tap("结束")
finally:
    write(original)
