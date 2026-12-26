"""Optional local icon matching. No screenshots, HWNDs or audio leave the worker."""
import ctypes as c
import json
import math
import threading
import time

from .feedback_config import atomic
from .sink import foreground_game_client

SIZE = (24, 16)
# A calibrated waiting icon can confirm a cast. A bite needs a rising edge.
NEXT = {"cast": ("wait", "FishingCast"), "wait": ("hooked", "FishingBite"),
        "reel": ("pull", "FishingPull")}


def roi(bounds, rect):
    x, y, right, bottom = bounds
    w, h = right - x, bottom - y
    a, b, d, e = rect
    return round(x+a*w), round(y+b*h), round(x+d*w), round(y+e*h)


def normalize(values):
    mean = sum(values) / len(values)
    centered = [v-mean for v in values]
    norm = math.sqrt(sum(v*v for v in centered))
    if norm < 12 * math.sqrt(len(values)):
        return None
    return tuple(v/norm for v in centered)


def validate(data):
    rect, values = data.get("rect"), data.get("values")
    if (not isinstance(rect, list) or len(rect) != 4
            or not all(type(v) in (float, int) and 0 <= v <= 1 for v in rect)
            or not .004 <= rect[2]-rect[0] <= .30 or not .004 <= rect[3]-rect[1] <= .30):
        raise ValueError("请框选单个稳定图标，宽高各不超过画面的 30%")
    if (not isinstance(values, list) or len(values) != math.prod(SIZE)
            or not all(type(v) is int and 0 <= v <= 255 for v in values)
            or not normalize(values)):
        raise ValueError("图标缺少可辨识的明暗对比，请重新框选")
    return dict(rect=rect, values=values)


def grab_region(box):
    # Windows ImageGrab(bbox) may capture the whole desktop before cropping.
    # BitBlt only the client subrectangle and always release all GDI objects.
    from PIL import Image
    x, y, r, b = box
    w, h = r-x, b-y
    if min(w,h) < 4 or w*h > 2000000:
        raise ValueError("采样区域无效")
    ptr, num = c.c_void_p, c.c_int
    def fn(module, name, result, *args):
        call = getattr(module, name)
        call.restype, call.argtypes = result, args
        return call
    user, gdi = c.WinDLL("user32"), c.WinDLL("gdi32")
    select = fn(gdi, "SelectObject", ptr, ptr, ptr)
    screen = fn(user, "GetDC", ptr, ptr)(None)
    mem = bitmap = old = None
    try:
        if not screen:
            raise OSError("GetDC")
        mem = fn(gdi, "CreateCompatibleDC", ptr, ptr)(screen)
        bitmap = fn(gdi, "CreateCompatibleBitmap", ptr, ptr, num, num)(screen, w, h)
        if not mem or not bitmap:
            raise OSError("CreateCompatibleBitmap")
        old = select(mem, bitmap)
        if not old or not fn(gdi, "BitBlt", num, ptr, num, num, num, num, ptr, num, num, num)(
                mem, 0, 0, w, h, screen, x, y, 0x00CC0020):
            raise OSError("BitBlt")
        select(mem, old)
        old = None
        info = (num * 10)(40, w, -h, (32 << 16) | 1)
        pixels = c.create_string_buffer(w*h*4)
        if fn(gdi, "GetDIBits", num, ptr, ptr, num, num, ptr, ptr, num)(
                mem, bitmap, 0, h, pixels, info, 0) != h:
            raise OSError("GetDIBits")
        image = Image.frombytes("RGB", (w,h), pixels.raw, "raw", "BGRX")
        return list(image.convert("L").resize(SIZE, Image.Resampling.BILINEAR).tobytes())
    finally:
        if old:
            select(mem, old)
        if bitmap:
            fn(gdi, "DeleteObject", num, ptr)(bitmap)
        if mem:
            fn(gdi, "DeleteDC", num, ptr)(mem)
        if screen:
            fn(user, "ReleaseDC", num, ptr, ptr)(None, screen)


class FishingVision:
    def __init__(self, root):
        self.file = root / "vision-icons.json"
        self.templates = {}
        self.job = self.result = self.thread = None
        self.status = "未校准"
        self.score = self.ms = self.fps = 0.
        self.wake, self.done = threading.Event(), threading.Event()
        self.lock = threading.Lock()
        try:
            if self.file.is_file() and self.file.stat().st_size < 20000:
                data = json.loads(self.file.read_bytes())
                self.templates = {k:validate(v) for k,v in data.items() if k in NEXT}
        except (OSError, ValueError, TypeError, AttributeError):
            self.status = "校准文件无效"

    def calibrate(self, data):
        phase = data.get("phase")
        if phase not in NEXT:
            raise ValueError("未知钓鱼阶段")
        with self.lock:
            templates = dict(self.templates)
            if data.get("clear") is True:
                templates.pop(phase, None)
            else:
                templates[phase] = validate(data)
            atomic(self.file, json.dumps(templates).encode())
            self.templates = templates
            self.cancel()
        return {"ok": True, "stages": list(templates)}

    def cancel(self):
        self.job = self.result = None
        self.fps = 0.
        self.wake.set()

    def close(self):
        self.done.set()
        self.cancel()
        if self.thread:
            self.thread.join(.5)

    def request(self, key, phase, now, *, max_age=.14):
        """Observe a candidate result. Consumption is a separate, explicit step.

        A candidate detected slightly before the service's validity window must
        survive until the service decides whether it is still meaningful; the
        old implementation consumed it here, losing a valid recognition edge.
        """
        template = self.templates.get(phase)
        if not key or not template or self.done.is_set():
            if self.job:
                self.cancel()
            return False
        if self.job is None or self.job[0] != key or self.job[1] is not template:
            self.result = None
            self.job = (key, template, phase)
            if not self.thread or not self.thread.is_alive():
                self.thread = threading.Thread(target=self.run, daemon=True, name="petitpad-fishing-region")
                self.thread.start()
            self.wake.set()
        result = self.result
        return bool(result and result[0] is self.job and 0 <= now-result[1] <= max_age)

    def consume(self):
        """Mark the currently observed candidate as accepted for this phase."""
        job = self.result[0] if self.result else None
        self.cancel()
        return job

    def run(self):
        previous = bounds = None
        last = 0.
        hits = 0
        misses = 0
        armed = False
        while not self.done.is_set():
            self.wake.clear()
            job = self.job
            if not job:
                self.wake.wait()
                continue
            started = time.perf_counter()
            try:
                window = foreground_game_client()
                if not window:
                    raise ValueError("非游戏前台")
                if previous is not job or bounds != window or started-last > .16:
                    hits, misses, armed = 0, 0, job[2] != "wait"
                    previous, bounds = job, window
                    reference = normalize(job[1]["values"])
                vector = normalize(grab_region(roi(window, job[1]["rect"])))
                end = time.perf_counter()
                if (self.job is not job or not vector or foreground_game_client() != bounds
                        or end-started > .12):
                    raise ValueError("画面无效或过期")
                self.ms = round((end-started)*1000, 2)
                self.fps = round(1/(started-last), 1) if 0 < started-last < .16 else 0.
                last = started
                self.score = round(sum(a*b for a,b in zip(vector, reference)), 4)
                if self.score < .65:
                    armed = True
                hits = hits+1 if armed and self.score >= .93 else 0
                # 图标消失/连续负匹配必须撤销历史候选：不能仅凭旧的高置信度
                # 结果在图标已经不在画面上时继续触发咬钩（问题6）。
                # 连续两帧强负匹配做迟滞，避免单帧采集异常误撤销合法图标。
                misses = misses + 1 if self.score < .45 else 0
                if misses >= 2 and self.result is not None and self.result[0] is job:
                    self.result = None
                    hits = 0
                    self.status = "图标已消失"
                else:
                    self.status = "匹配中"
                if hits == 2 and self.job is job:
                    self.result = (job, started)
                    self.status = "图标已确认"
            except Exception as exc:
                self.status = "暂不可用 " + type(exc).__name__
                self.result = None
                previous = None
                hits = 0
                self.fps = 0.
            interval = .025 if hits else .04 if job[2] == "wait" else .065
            self.wake.wait(max(.005, interval - (time.perf_counter()-started)))

    def state(self):
        return dict(stages=list(self.templates), active=bool(self.job),
                    status=self.status if self.job else ("待命" if self.templates else "未校准"),
                    confidence=self.score, fps=self.fps, elapsedMs=self.ms)
