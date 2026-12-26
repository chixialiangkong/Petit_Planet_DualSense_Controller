"""Android 16 AOSP test AVD only. Requires the paired input target in keyboard mode."""
import json, os, re, subprocess, time, sys
from pathlib import Path
from device_ui import controls, adb
from check_mixed_trace import verify_mixed
from pad_fixture import sequence

assert os.environ.get('ANDROID_SERIAL', '').startswith('emulator-')
assert adb("shell", "getprop", "ro.kernel.qemu").strip() == "1"
assert 'PetitPadApi36' in adb("emu","avd","name")
assert 'moe.shizuku.privileged.api' not in adb('shell','pm list packages -e')
custom = '--custom' in sys.argv
home = '--home' in sys.argv
mixed = '--mixed' in sys.argv  # select 星布谷地混合预设 in the receiver's pad editor first
adb("shell","am","start","-W","-f","0x10008000","-n","io.petitpad.poc/.MainActivity")
time.sleep(1)
ui = controls()
assert '输入靶场' in ui and any(t.startswith('本机模式') for t in ui), ui
print([k for k in ui if '本机模式' in k], flush=True)
events = sequence(mixed, name="Wireless Controller" if "--alias" in sys.argv else "DualSense Wireless Controller")
path = Path("build/controller4.json")
path.write_text("\n".join(map(json.dumps, events)),encoding="utf8")
adb('push',str(path),'/data/local/tmp/pp4-pad.json')
proc=subprocess.Popen(['adb','shell','uinput','/data/local/tmp/pp4-pad.json'])
time.sleep(1.3)
ui=controls()
assert '使用手柄启动' in ui and '输入靶场' in ui,ui
status_before=adb('logcat','-d','-v','raw','-s','PadInput')
before=adb('logcat','-d','-v','raw','-s','PadReceiver:I')
touch_before=adb('logcat','-d','-v','raw','-s','PadMixed:I')
l,t,r,b=ui["使用手柄启动"]
adb('shell','input','tap',str((l+r)//2),str((t+b)//2))
if mixed:
    for _ in range(24):
        if 'io.petitpad.receiver' in adb('shell','dumpsys window | grep mCurrentFocus'): break
        time.sleep(.25)
    adb("shell","wm user-rotation lock 1")
time.sleep(4)
assert 'io.petitpad.receiver' in adb('shell','dumpsys window | grep mCurrentFocus')
if home:
    adb('shell','input keyevent HOME')
proc.wait(timeout=32)
time.sleep(1.5)
trace=adb('logcat','-d','-v','raw','-s','PadReceiver:I').removeprefix(before)
print(trace)
if mixed:
    touches=adb('logcat','-d','-v','raw','-s','PadMixed:I').removeprefix(touch_before)
    print(touches)
    adb("shell","wm user-rotation lock 0")
status=adb('logcat','-d','-v','raw','-s','PadInput').removeprefix(status_before)
print(status)
assert 'release status=0' in status and not re.search(r'release status=[1-9]',status),status
remaining=adb('shell',"ps -A -o ARGS | grep -E '[/]system/bin/getevent|[p]oc.local.LocalInputMain' || true")
assert not remaining.strip(), remaining
keys=re.findall(r"\b(DOWN|UP) (\w+) .*?src=257 dev=-1", trace)
if home:
    assert not keys
else:
    jump='G' if custom else 'SPACE'
    expect=[('DOWN','W'),('DOWN','D'),('DOWN',jump),('UP',jump),('UP','D'),('UP','W')]
    for key in ['F','R','SHIFT_LEFT','CTRL_LEFT','ENTER','T','C','M','Z','TAB','E','S']:
        expect += [('DOWN',key),('UP',key)]
    if mixed:
        expect=[pair for pair in expect if pair[1] not in ['SPACE','F','R','ENTER']]
        verify_mixed(touches)
    assert keys == expect,(keys,expect)
    assert 'held=[]' in trace.strip().splitlines()[-1]
print('PASS',len(keys),'events, no reader or helper left')
