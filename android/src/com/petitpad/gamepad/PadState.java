package com.petitpad.gamepad;

import android.content.Context;
import android.content.SharedPreferences;
import android.hardware.input.InputManager;
import android.os.Build;
import android.os.SystemClock;
import android.os.VibrationEffect;
import android.os.Vibrator;
import android.os.VibratorManager;
import android.view.InputDevice;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.HashMap;
import java.util.HashSet;
import java.util.Iterator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;

/**
 * PetitPad Android 原生状态与算法引擎（进程单例，MainActivity 与 AccessibilityService 共享）。
 *
 * 与 Windows 桌面端完全对齐：
 * - 全部 20 项《星布谷地》动作目录 + 默认键位 + 组合键（如 LB/L1 + 方向键）
 * - 国产手柄品牌识别并归入 Xbox 布局
 * - ChordResolver 修饰键防误触组合键解析器
 * - DualSense 触控板四向手势 / 分半鼠标模式状态机
 * - SharedPreferences 本地持久化自定义按键与参数
 */
public final class PadState {

    private static final String PREFS_NAME = "petitpad_prefs";
    private static final String KEY_BINDINGS = "bindings_json";
    private static final String KEY_SWIPES = "swipes_json";
    private static final String KEY_CONFIG = "config_json";

    private static final int SONY_VID = 0x054C;
    private static final int NINTENDO_VID = 0x057E;
    private static final int MICROSOFT_VID = 0x045E;

    private static final Set<String> VALID_BUTTONS = Collections.unmodifiableSet(new HashSet<>(Arrays.asList(
            "south", "east", "west", "north",
            "l1", "r1", "l2", "r2", "l3", "r3",
            "dpad_up", "dpad_down", "dpad_left", "dpad_right",
            "start", "back", "guide", "share", "touchpad"
    )));

    public static final class ActionSpec {
        public final String id;
        public final String name;
        public final String group;
        public final String output;
        public final String keyLabel;
        public final String mode;
        public final String defaultChord;
        /** 默认横屏移动端 HUD 映射归一化坐标 (nx, ny)，用于免 Root 无障碍点击 */
        public final float touchX;
        public final float touchY;

        ActionSpec(String id, String name, String group, String output, String keyLabel,
                   String mode, String defaultChord, float touchX, float touchY) {
            this.id = id;
            this.name = name;
            this.group = group;
            this.output = output;
            this.keyLabel = keyLabel;
            this.mode = mode;
            this.defaultChord = defaultChord;
            this.touchX = touchX;
            this.touchY = touchY;
        }

        JSONObject toJson() throws JSONException {
            JSONObject o = new JSONObject();
            o.put("id", id);
            o.put("name", name);
            o.put("group", group);
            o.put("output", output);
            o.put("key_label", keyLabel);
            o.put("mode", mode);
            o.put("default_chord", defaultChord);
            return o;
        }
    }

    public static final class DeviceInfo {
        public final String id;
        public final int inputDeviceId;
        public final int index;
        public final String kind;
        public final String name;
        public final String vendor;
        public final boolean domestic;
        public final String usbId;
        public final String transport;
        public final Integer battery;

        DeviceInfo(String id, int inputDeviceId, int index, String kind, String name, String vendor,
                   boolean domestic, String usbId, String transport, Integer battery) {
            this.id = id;
            this.inputDeviceId = inputDeviceId;
            this.index = index;
            this.kind = kind;
            this.name = name;
            this.vendor = vendor;
            this.domestic = domestic;
            this.usbId = usbId;
            this.transport = transport;
            this.battery = battery;
        }

        JSONObject toJson() throws JSONException {
            JSONObject o = new JSONObject();
            o.put("id", id);
            o.put("index", index);
            o.put("kind", kind);
            o.put("name", name);
            o.put("vendor", vendor);
            o.put("domestic", domestic);
            o.put("usb_id", usbId);
            o.put("transport", transport);
            o.put("connected", true);
            o.put("native_hid", "playstation".equals(kind) || "switch".equals(kind));
            if (battery != null) {
                o.put("battery", battery.intValue());
            } else {
                o.put("battery", JSONObject.NULL);
            }
            return o;
        }
    }

    public static final class ActionFrame {
        public final Set<String> heldActions;
        public final Set<String> tappedActions;
        public final Set<String> activeModifiers;

        ActionFrame(Set<String> held, Set<String> tapped, Set<String> mods) {
            this.heldActions = held;
            this.tappedActions = tapped;
            this.activeModifiers = mods;
        }
    }

    public static final class TouchpadEvent {
        public final String mode;
        public final boolean modeChanged;
        public final String swipe;
        public final float mouseDx;
        public final float mouseDy;
        public final boolean leftTap;
        public final boolean rightTap;

        TouchpadEvent(String mode, boolean modeChanged, String swipe,
                      float mouseDx, float mouseDy, boolean leftTap, boolean rightTap) {
            this.mode = mode;
            this.modeChanged = modeChanged;
            this.swipe = swipe;
            this.mouseDx = mouseDx;
            this.mouseDy = mouseDy;
            this.leftTap = leftTap;
            this.rightTap = rightTap;
        }
    }

    private static final class BrandRule {
        final String keyword;
        final String kind;
        final String vendor;
        final boolean domestic;

        BrandRule(String keyword, String kind, String vendor, boolean domestic) {
            this.keyword = keyword;
            this.kind = kind;
            this.vendor = vendor;
            this.domestic = domestic;
        }
    }

    private static final List<BrandRule> BRAND_RULES = Arrays.asList(
            new BrandRule("dualsense", "playstation", "Sony", false),
            new BrandRule("dualshock", "playstation", "Sony", false),
            new BrandRule("playstation", "playstation", "Sony", false),
            new BrandRule("wireless controller", "playstation", "Sony", false),
            new BrandRule("switch", "switch", "Nintendo", false),
            new BrandRule("joy-con", "switch", "Nintendo", false),
            new BrandRule("pro controller", "switch", "Nintendo", false),
            new BrandRule("flydigi", "xbox", "飞智 Flydigi", true),
            new BrandRule("飞智", "xbox", "飞智 Flydigi", true),
            new BrandRule("direwolf", "xbox", "飞智 Flydigi", true),
            new BrandRule("冰原狼", "xbox", "飞智 Flydigi", true),
            new BrandRule("vader", "xbox", "飞智 Flydigi", true),
            new BrandRule("黑武士", "xbox", "飞智 Flydigi", true),
            new BrandRule("apex 4", "xbox", "飞智 Flydigi", true),
            new BrandRule("apex 3", "xbox", "飞智 Flydigi", true),
            new BrandRule("八爪鱼", "xbox", "飞智 Flydigi", true),
            new BrandRule("betop", "xbox", "北通 BETOP", true),
            new BrandRule("beitong", "xbox", "北通 BETOP", true),
            new BrandRule("北通", "xbox", "北通 BETOP", true),
            new BrandRule("asura", "xbox", "北通 BETOP", true),
            new BrandRule("gamesir", "xbox", "盖世小鸡 GameSir", true),
            new BrandRule("小鸡", "xbox", "盖世小鸡 GameSir", true),
            new BrandRule("cyclone", "xbox", "盖世小鸡 GameSir", true),
            new BrandRule("kaleid", "xbox", "盖世小鸡 GameSir", true),
            new BrandRule("8bitdo", "xbox", "八位堂 8BitDo", true),
            new BrandRule("八位堂", "xbox", "八位堂 8BitDo", true),
            new BrandRule("bigbigwon", "xbox", "墨将 BIGBIG WON", true),
            new BrandRule("bigbig won", "xbox", "墨将 BIGBIG WON", true),
            new BrandRule("墨将", "xbox", "墨将 BIGBIG WON", true),
            new BrandRule("gulikit", "xbox", "谷粒 GuliKit", true),
            new BrandRule("谷粒", "xbox", "谷粒 GuliKit", true),
            new BrandRule("kingkong", "xbox", "谷粒 GuliKit", true),
            new BrandRule("machenike", "xbox", "雷神 Machenike", true),
            new BrandRule("雷神", "xbox", "雷神 Machenike", true),
            new BrandRule("mobapad", "xbox", "魔派 Mobapad", true),
            new BrandRule("魔派", "xbox", "魔派 Mobapad", true),
            new BrandRule("easysmx", "xbox", "EasySMX 易速马", true),
            new BrandRule("iine", "xbox", "良值 IINE", true),
            new BrandRule("pxn", "xbox", "莱仕达 PXN", true),
            new BrandRule("aolion", "xbox", "澳加狮 Aolion", true),
            new BrandRule("dareu", "xbox", "达尔优 Dareu", true),
            new BrandRule("rapoo", "xbox", "雷柏 Rapoo", true),
            new BrandRule("hori", "xbox", "HORI", false),
            new BrandRule("powera", "xbox", "PowerA", false),
            new BrandRule("logitech", "xbox", "Logitech 罗技", false),
            new BrandRule("razer", "xbox", "Razer 雷蛇", false),
            new BrandRule("xbox", "xbox", "Microsoft", false)
    );

    private static final Map<Integer, String> DOMESTIC_VIDS = new HashMap<>();
    static {
        DOMESTIC_VIDS.put(0x3285, "飞智 Flydigi");
        DOMESTIC_VIDS.put(0x0B43, "飞智 Flydigi");
        DOMESTIC_VIDS.put(0x2F24, "飞智 Flydigi");
        DOMESTIC_VIDS.put(0x37D7, "飞智 Flydigi");
        DOMESTIC_VIDS.put(0x20BC, "北通 BETOP");
        DOMESTIC_VIDS.put(0x1A34, "北通 BETOP");
        DOMESTIC_VIDS.put(0x0E6F, "北通 BETOP");
        DOMESTIC_VIDS.put(0x24C6, "北通 BETOP");
        DOMESTIC_VIDS.put(0x3537, "盖世小鸡 GameSir");
        DOMESTIC_VIDS.put(0x2E24, "盖世小鸡 GameSir");
        DOMESTIC_VIDS.put(0x357B, "盖世小鸡 GameSir");
        DOMESTIC_VIDS.put(0x2DC8, "八位堂 8BitDo");
        DOMESTIC_VIDS.put(0x2563, "八位堂 8BitDo");
        DOMESTIC_VIDS.put(0x352D, "墨将 BIGBIG WON");
        DOMESTIC_VIDS.put(0x31E3, "谷粒 GuliKit");
        DOMESTIC_VIDS.put(0x2345, "雷神 Machenike");
        DOMESTIC_VIDS.put(0x12BD, "EasySMX 易速马");
        DOMESTIC_VIDS.put(0x0079, "国产通用手柄");
    }

    public static final List<ActionSpec> ACTION_CATALOG = Collections.unmodifiableList(Arrays.asList(
            new ActionSpec("use_tool", "使用手持工具", "core", "mouse_left", "鼠标左键", "hold", "r2", 0.88f, 0.78f),
            new ActionSpec("sprint", "冲刺 / 取消冲刺", "core", "mouse_right", "鼠标右键", "tap", "r1", 0.79f, 0.82f),
            new ActionSpec("interact", "交互 / 拾取", "core", "F", "F", "hold", "south", 0.78f, 0.62f),
            new ActionSpec("vault", "翻越", "core", "SPACE", "Space", "hold", "north", 0.89f, 0.58f),
            new ActionSpec("close_ui", "关闭当前界面", "core", "ESC", "Esc", "tap", "east", 0.94f, 0.09f),
            new ActionSpec("slow_walk", "慢走", "core", "LCTRL", "LeftCtrl", "hold", "l3", 0.14f, 0.86f),
            new ActionSpec("meal", "便携餐食", "core", "Z", "Z", "tap", "dpad_down", 0.68f, 0.84f),
            new ActionSpec("show_mouse", "显示鼠标", "core", "LALT", "Alt", "hold", "r3", 0.50f, 0.50f),
            new ActionSpec("stow_tool", "快速收起工具", "core", "R", "R", "tap", "l1", 0.72f, 0.72f),
            new ActionSpec("tool_wheel", "工具环", "menu", "TAB", "Tab", "hold", "l2", 0.91f, 0.44f),
            new ActionSpec("bag", "背包", "menu", "E", "E", "tap", "west", 0.92f, 0.12f),
            new ActionSpec("phone", "手机", "menu", "ESC", "Esc", "tap", "start", 0.06f, 0.11f),
            new ActionSpec("map", "地图", "menu", "M", "M", "tap", "dpad_up", 0.11f, 0.14f),
            new ActionSpec("camera", "相机", "menu", "C", "C", "tap", "dpad_right", 0.82f, 0.11f),
            new ActionSpec("emote", "表情动作", "menu", "Q", "Q", "tap", "dpad_left", 0.75f, 0.11f),
            new ActionSpec("starbay", "星湾", "menu", "X", "X", "tap", "l1+dpad_up", 0.87f, 0.11f),
            new ActionSpec("guidebook", "生活指南", "menu", "G", "G", "tap", "l1+dpad_down", 0.70f, 0.11f),
            new ActionSpec("lomi_trace", "络米足迹", "menu", "L", "L", "tap", "l1+dpad_left", 0.64f, 0.11f),
            new ActionSpec("memo", "备忘录", "menu", "J", "J", "tap", "l1+dpad_right", 0.58f, 0.11f),
            new ActionSpec("chat", "聊天打字", "menu", "ENTER", "Enter", "tap", "l1+north", 0.14f, 0.92f)
    ));

    private static final Map<String, ActionSpec> ACTIONS_BY_ID = new LinkedHashMap<>();
    static {
        for (ActionSpec spec : ACTION_CATALOG) {
            ACTIONS_BY_ID.put(spec.id, spec);
        }
    }

    private static volatile PadState instance;

    public static PadState getInstance(Context ctx) {
        if (instance == null) {
            synchronized (PadState.class) {
                if (instance == null) {
                    instance = new PadState(ctx.getApplicationContext());
                }
            }
        }
        return instance;
    }

    private final Context appContext;
    private final SharedPreferences prefs;

    private boolean enabled = true;
    private boolean captureActive = false;
    private volatile boolean accessibilityRunning = false;
    private volatile String currentForegroundPackage = "";

    private final List<DeviceInfo> devices = new ArrayList<>();
    private String selectedDeviceId = "";

    // 实时输入状态
    private final Set<String> pressedButtons = new HashSet<>();
    private float lx = 0f, ly = 0f, rx = 0f, ry = 0f, lt = 0f, rt = 0f;
    private boolean touchActive = false;
    private float touchX = 0f, touchY = 0f;
    private int touchPointerId = -1;
    private final Set<String> activeActions = new HashSet<>();
    private final Set<String> activeModifiers = new HashSet<>();

    // 用户键位与配置
    private final Map<String, String> bindings = new LinkedHashMap<>();
    private final Map<String, String> touchpadSwipes = new LinkedHashMap<>();
    private float deadzoneLeft = 0.18f;
    private float deadzoneRight = 0.12f;
    private float sprintThreshold = 0.88f;
    private float triggerThreshold = 0.35f;
    private float lookSensitivity = 1.0f;
    private float touchpadSensitivity = 1.0f;
    private boolean invertY = false;
    private boolean nintendoConfirmEast = false;
    private boolean targetAnyWindow = false;
    private String targetPackage = "";
    private boolean autoAltMouseMode = false;

    // ChordResolver 状态
    private final Set<String> prevPressed = new HashSet<>();
    private final Set<String> modifierUsed = new HashSet<>();
    private final Set<String> consumedKeys = new HashSet<>();
    private final Set<String> activeChords = new HashSet<>();

    // Touchpad 状态机
    private String touchpadMode = "gesture";
    private String touchpadLastEvent = "";
    private double touchpadLastEventAt = 0.0;
    private boolean tpPrevClick = false;
    private boolean tpTouching = false;
    private int tpTouchId = -1;
    private float tpStartX = 0f, tpStartY = 0f, tpPrevX = 0f, tpPrevY = 0f;
    private long tpStartTimeMs = 0L;
    private float tpMaxTravel = 0f;
    private boolean tpSwipeFired = false;
    private boolean tpClickedDuringTouch = false;

    private PadState(Context ctx) {
        this.appContext = ctx;
        this.prefs = ctx.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE);
        resetDefaultsInMemory();
        loadFromPrefs();
        scanDevices();
    }

    private void resetDefaultsInMemory() {
        bindings.clear();
        for (ActionSpec spec : ACTION_CATALOG) {
            bindings.put(spec.id, spec.defaultChord);
        }
        touchpadSwipes.clear();
        touchpadSwipes.put("up", "map");
        touchpadSwipes.put("down", "camera");
        touchpadSwipes.put("left", "lomi_trace");
        touchpadSwipes.put("right", "memo");
    }

    private void loadFromPrefs() {
        try {
            String rawB = prefs.getString(KEY_BINDINGS, null);
            if (rawB != null) {
                JSONObject obj = new JSONObject(rawB);
                Iterator<String> it = obj.keys();
                while (it.hasNext()) {
                    String k = it.next();
                    if (ACTIONS_BY_ID.containsKey(k)) {
                        bindings.put(k, normalizeChord(obj.optString(k, "")));
                    }
                }
            }
            String rawS = prefs.getString(KEY_SWIPES, null);
            if (rawS != null) {
                JSONObject obj = new JSONObject(rawS);
                for (String dir : new String[]{"up", "down", "left", "right"}) {
                    if (obj.has(dir)) {
                        String val = obj.optString(dir, "");
                        if (val.isEmpty() || ACTIONS_BY_ID.containsKey(val)) {
                            touchpadSwipes.put(dir, val);
                        }
                    }
                }
            }
            String rawC = prefs.getString(KEY_CONFIG, null);
            if (rawC != null) {
                applyConfigPatchLocked(new JSONObject(rawC));
            }
        } catch (Exception ignored) {
        }
        sanitizeIncompatibleBindings(bindings);
    }

    private void saveToPrefsLocked() {
        try {
            JSONObject bObj = new JSONObject();
            for (Map.Entry<String, String> e : bindings.entrySet()) {
                bObj.put(e.getKey(), e.getValue());
            }
            JSONObject sObj = new JSONObject();
            for (Map.Entry<String, String> e : touchpadSwipes.entrySet()) {
                sObj.put(e.getKey(), e.getValue());
            }
            prefs.edit()
                    .putString(KEY_BINDINGS, bObj.toString())
                    .putString(KEY_SWIPES, sObj.toString())
                    .putString(KEY_CONFIG, configToJsonLocked().toString())
                    .apply();
        } catch (Exception ignored) {
        }
    }

    public static String normalizeChord(String raw) {
        if (raw == null || raw.trim().isEmpty()) {
            return "";
        }
        String[] parts = raw.split("\\+");
        List<String> clean = new ArrayList<>(2);
        for (String p : parts) {
            String token = p.trim().toLowerCase(Locale.ROOT);
            if (VALID_BUTTONS.contains(token) && !clean.contains(token)) {
                clean.add(token);
                if (clean.size() == 2) {
                    break;
                }
            }
        }
        if (clean.isEmpty()) {
            return "";
        }
        return clean.size() == 1 ? clean.get(0) : (clean.get(0) + "+" + clean.get(1));
    }

    public static String validateBindings(Map<String, String> candidate) {
        Map<String, String> modifierFirstChord = new HashMap<>();
        List<String[]> singles = new ArrayList<>();
        for (Map.Entry<String, String> entry : candidate.entrySet()) {
            String actId = entry.getKey();
            if (!ACTIONS_BY_ID.containsKey(actId)) {
                continue;
            }
            String norm = normalizeChord(entry.getValue());
            if (norm.isEmpty()) {
                continue;
            }
            int plus = norm.indexOf('+');
            if (plus > 0) {
                String mod = norm.substring(0, plus);
                if (!modifierFirstChord.containsKey(mod)) {
                    modifierFirstChord.put(mod, actId);
                }
            } else {
                singles.add(new String[]{actId, norm});
            }
        }
        for (String[] s : singles) {
            String actId = s[0];
            String key = s[1];
            ActionSpec spec = ACTIONS_BY_ID.get(actId);
            if (spec != null && "hold".equals(spec.mode) && modifierFirstChord.containsKey(key)) {
                ActionSpec chordSpec = ACTIONS_BY_ID.get(modifierFirstChord.get(key));
                String chordName = chordSpec != null ? chordSpec.name : modifierFirstChord.get(key);
                return "按键 " + key + " 已用于按住操作「" + spec.name
                        + "」，不能同时作为组合键「" + chordName + "」的修饰键";
            }
        }
        return null;
    }

    public static List<String> sanitizeIncompatibleBindings(Map<String, String> map) {
        List<String> cleared = new ArrayList<>();
        Map<String, List<String>> modifierChords = new HashMap<>();
        Map<String, List<String>> holdSingles = new HashMap<>();

        for (Map.Entry<String, String> entry : map.entrySet()) {
            String actId = entry.getKey();
            ActionSpec spec = ACTIONS_BY_ID.get(actId);
            if (spec == null) {
                continue;
            }
            String norm = normalizeChord(entry.getValue());
            if (norm.isEmpty()) {
                continue;
            }
            int plus = norm.indexOf('+');
            if (plus > 0) {
                String mod = norm.substring(0, plus);
                List<String> list = modifierChords.get(mod);
                if (list == null) {
                    list = new ArrayList<>();
                    modifierChords.put(mod, list);
                }
                list.add(actId);
            } else if ("hold".equals(spec.mode)) {
                List<String> list = holdSingles.get(norm);
                if (list == null) {
                    list = new ArrayList<>();
                    holdSingles.put(norm, list);
                }
                list.add(actId);
            }
        }

        for (Map.Entry<String, List<String>> entry : holdSingles.entrySet()) {
            String btn = entry.getKey();
            List<String> chordIds = modifierChords.get(btn);
            if (chordIds == null || chordIds.isEmpty()) {
                continue;
            }
            boolean allChordsDefault = true;
            for (String cid : chordIds) {
                ActionSpec cSpec = ACTIONS_BY_ID.get(cid);
                String cur = normalizeChord(map.get(cid));
                if (cSpec == null || !cur.equals(cSpec.defaultChord)) {
                    allChordsDefault = false;
                    break;
                }
            }
            List<String> customHolds = new ArrayList<>();
            for (String hid : entry.getValue()) {
                ActionSpec hSpec = ACTIONS_BY_ID.get(hid);
                String cur = normalizeChord(map.get(hid));
                if (hSpec != null && !cur.equals(hSpec.defaultChord)) {
                    customHolds.add(hid);
                }
            }
            if (allChordsDefault && !customHolds.isEmpty()) {
                for (String hid : customHolds) {
                    map.put(hid, "");
                    cleared.add(hid);
                }
            } else {
                for (String cid : chordIds) {
                    map.put(cid, "");
                    cleared.add(cid);
                }
            }
        }
        return cleared;
    }

    public synchronized void setAccessibilityRunning(boolean running) {
        this.accessibilityRunning = running;
        if (!running) {
            clearInputStateLocked();
        }
    }

    public boolean isAccessibilityRunning() {
        return accessibilityRunning;
    }

    public synchronized void setCurrentForegroundPackage(String pkg) {
        String next = pkg == null ? "" : pkg.trim();
        boolean changed = !next.equals(this.currentForegroundPackage);
        this.currentForegroundPackage = next;
        if (changed && !isTargetWindowAllowedLocked()) {
            clearInputStateLocked();
            PetitPadAccessibilityService.cancelActiveGesturesIfRunning();
        }
    }

    public String getCurrentForegroundPackage() {
        return currentForegroundPackage;
    }

    public synchronized boolean isTargetAnyWindow() {
        return targetAnyWindow;
    }

    public synchronized String getTargetPackage() {
        return targetPackage;
    }

    private boolean isTargetWindowAllowedLocked() {
        String fg = currentForegroundPackage;
        // 未知前景窗口采取保守策略：不派发手势
        if (fg == null || fg.isEmpty()) {
            return false;
        }
        if (appContext != null && appContext.getPackageName().equals(fg)) {
            return false;
        }
        if (targetAnyWindow) {
            return true;
        }
        return !targetPackage.isEmpty() && targetPackage.equals(fg);
    }

    public synchronized boolean isTargetWindowAllowed() {
        return isTargetWindowAllowedLocked();
    }

    public synchronized boolean matchesActiveDevice(int eventDeviceId) {
        if (eventDeviceId <= 0) {
            return false;
        }
        DeviceInfo active = getActiveDevice();
        if (active == null) {
            scanDevices();
            active = getActiveDevice();
        }
        return active != null && active.inputDeviceId == eventDeviceId;
    }

    public synchronized boolean canDispatchGestures() {
        return accessibilityRunning
                && enabled
                && !captureActive
                && isTargetWindowAllowedLocked()
                && getActiveDevice() != null;
    }

    public synchronized void clearInputState() {
        clearInputStateLocked();
        PetitPadAccessibilityService.cancelActiveGesturesIfRunning();
    }

    private void clearInputStateLocked() {
        pressedButtons.clear();
        lx = 0f;
        ly = 0f;
        rx = 0f;
        ry = 0f;
        lt = 0f;
        rt = 0f;
        touchActive = false;
        touchX = 0f;
        touchY = 0f;
        touchPointerId = -1;
        tpPrevClick = false;
        tpTouching = false;
        tpTouchId = -1;
        tpMaxTravel = 0f;
        tpSwipeFired = false;
        tpClickedDuringTouch = false;
        resetResolverLocked();
    }

    public synchronized boolean isEnabled() {
        return enabled;
    }

    public synchronized boolean isCaptureActive() {
        return captureActive;
    }

    public synchronized float getTriggerThreshold() {
        return triggerThreshold;
    }

    public synchronized boolean isNintendoConfirmEast() {
        return nintendoConfirmEast;
    }

    public ActionSpec getActionSpec(String id) {
        return ACTIONS_BY_ID.get(id);
    }

    public synchronized DeviceInfo getActiveDevice() {
        if (devices.isEmpty()) {
            return null;
        }
        if (!selectedDeviceId.isEmpty()) {
            for (DeviceInfo d : devices) {
                if (d.id.equals(selectedDeviceId)) {
                    return d;
                }
            }
        }
        return devices.get(0);
    }

    public synchronized List<DeviceInfo> scanDevices() {
        DeviceInfo prevActive = getActiveDevice();
        String prevId = prevActive == null ? "" : prevActive.id;

        devices.clear();
        InputManager im = (InputManager) appContext.getSystemService(Context.INPUT_SERVICE);
        if (im == null) {
            if (!prevId.isEmpty()) {
                selectedDeviceId = "";
                clearInputStateLocked();
                PetitPadAccessibilityService.cancelActiveGesturesIfRunning();
            }
            return new ArrayList<>(devices);
        }
        int[] ids = im.getInputDeviceIds();
        int idx = 0;
        for (int devId : ids) {
            InputDevice dev = InputDevice.getDevice(devId);
            if (dev == null || dev.isVirtual()) {
                continue;
            }
            int sources = dev.getSources();
            boolean isGamepad = (sources & InputDevice.SOURCE_GAMEPAD) == InputDevice.SOURCE_GAMEPAD
                    || (sources & InputDevice.SOURCE_JOYSTICK) == InputDevice.SOURCE_JOYSTICK;
            if (!isGamepad) {
                continue;
            }
            int vid = dev.getVendorId();
            int pid = dev.getProductId();
            String rawName = dev.getName() == null ? "" : dev.getName().trim();
            DeviceInfo info = classifyDevice(dev, idx, vid, pid, rawName);
            devices.add(info);
            idx++;
        }
        if (!devices.isEmpty()) {
            boolean found = false;
            for (DeviceInfo d : devices) {
                if (d.id.equals(selectedDeviceId)) {
                    found = true;
                    break;
                }
            }
            if (!found) {
                selectedDeviceId = devices.get(0).id;
            }
        } else {
            selectedDeviceId = "";
        }
        DeviceInfo nextActive = getActiveDevice();
        String nextId = nextActive == null ? "" : nextActive.id;
        if (!prevId.equals(nextId)) {
            clearInputStateLocked();
            PetitPadAccessibilityService.cancelActiveGesturesIfRunning();
        }
        return new ArrayList<>(devices);
    }

    private DeviceInfo classifyDevice(InputDevice dev, int index, int vid, int pid, String rawName) {
        String lower = rawName.toLowerCase(Locale.ROOT);
        String kind = "xbox";
        String vendor = "第三方";
        String displayName = rawName.isEmpty() ? "通用 Xbox 手柄" : rawName;
        boolean domestic = false;
        boolean matched = false;

        for (BrandRule r : BRAND_RULES) {
            if (lower.contains(r.keyword)) {
                kind = r.kind;
                vendor = r.vendor;
                domestic = r.domestic;
                matched = true;
                break;
            }
        }
        if (!matched) {
            if (vid == SONY_VID) {
                kind = "playstation";
                vendor = "Sony";
                if (pid == 0x0CE6) {
                    displayName = "DualSense Wireless Controller";
                } else if (pid == 0x0DF2) {
                    displayName = "DualSense Edge Wireless Controller";
                } else if (pid == 0x05C4 || pid == 0x09CC) {
                    displayName = "DualShock 4 无线控制器";
                }
            } else if (vid == NINTENDO_VID) {
                kind = "switch";
                vendor = "Nintendo";
                if (pid == 0x2009) {
                    displayName = "Nintendo Switch Pro Controller";
                }
            } else if (vid == MICROSOFT_VID) {
                kind = "xbox";
                vendor = "Microsoft";
                if (rawName.isEmpty()) {
                    displayName = "Xbox Wireless Controller";
                }
            } else if (DOMESTIC_VIDS.containsKey(vid)) {
                kind = "xbox";
                vendor = DOMESTIC_VIDS.get(vid);
                domestic = true;
                if (rawName.isEmpty()) {
                    displayName = vendor + " 手柄";
                }
            }
        }

        String usbId = (vid > 0 || pid > 0)
                ? String.format(Locale.ROOT, "%04X:%04X", vid & 0xFFFF, pid & 0xFFFF)
                : "";
        String desc = dev.getDescriptor() == null ? "" : dev.getDescriptor().toLowerCase(Locale.ROOT);
        String transport = (desc.contains("usb") || lower.contains("usb")) ? "android-usb" : "android-bt";

        Integer battery = null;
        if (Build.VERSION.SDK_INT >= 31) {
            try {
                if (dev.getBatteryState().isPresent()) {
                    float cap = dev.getBatteryState().getCapacity();
                    if (cap >= 0f && cap <= 1f) {
                        battery = Math.round(cap * 100f);
                    }
                }
            } catch (Throwable ignored) {
            }
        }

        String id = "android:" + dev.getId();
        return new DeviceInfo(id, dev.getId(), index, kind, displayName, vendor, domestic, usbId, transport, battery);
    }

    public synchronized boolean rumble(float strength, float durationSec) {
        DeviceInfo active = getActiveDevice();
        if (active == null) {
            return false;
        }
        InputDevice dev = InputDevice.getDevice(active.inputDeviceId);
        if (dev == null) {
            return false;
        }
        long ms = Math.max(40L, Math.min(1500L, Math.round(durationSec * 1000f)));
        int amp = Math.max(30, Math.min(255, Math.round(strength * 255f)));
        try {
            if (Build.VERSION.SDK_INT >= 31) {
                VibratorManager vm = dev.getVibratorManager();
                if (vm != null && vm.getVibratorIds().length > 0) {
                    Vibrator v = vm.getDefaultVibrator();
                    if (v != null && v.hasVibrator()) {
                        v.vibrate(VibrationEffect.createOneShot(ms, amp));
                        return true;
                    }
                }
            }
            @SuppressWarnings("deprecation")
            Vibrator legacy = dev.getVibrator();
            if (legacy != null && legacy.hasVibrator()) {
                legacy.vibrate(VibrationEffect.createOneShot(ms, amp));
                return true;
            }
        } catch (Throwable ignored) {
        }
        return false;
    }

    public synchronized void setButtonPressed(String button, boolean down) {
        if (!VALID_BUTTONS.contains(button)) {
            return;
        }
        if (down) {
            pressedButtons.add(button);
        } else {
            pressedButtons.remove(button);
        }
    }

    public synchronized void updateAxes(float lx, float ly, float rx, float ry, float lt, float rt,
                                        float hatX, float hatY) {
        this.lx = clamp(lx, -1f, 1f);
        this.ly = clamp(ly, -1f, 1f);
        this.rx = clamp(rx, -1f, 1f);
        this.ry = clamp(ry, -1f, 1f);
        this.lt = clamp(lt, 0f, 1f);
        this.rt = clamp(rt, 0f, 1f);

        setButtonPressed("l2", this.lt >= triggerThreshold);
        setButtonPressed("r2", this.rt >= triggerThreshold);
        if (hatX < -0.5f) {
            pressedButtons.add("dpad_left");
            pressedButtons.remove("dpad_right");
        } else if (hatX > 0.5f) {
            pressedButtons.add("dpad_right");
            pressedButtons.remove("dpad_left");
        } else {
            pressedButtons.remove("dpad_left");
            pressedButtons.remove("dpad_right");
        }

        if (hatY < -0.5f) {
            pressedButtons.add("dpad_up");
            pressedButtons.remove("dpad_down");
        } else if (hatY > 0.5f) {
            pressedButtons.add("dpad_down");
            pressedButtons.remove("dpad_up");
        } else {
            pressedButtons.remove("dpad_up");
            pressedButtons.remove("dpad_down");
        }
    }

    public synchronized void updateTouchpad(boolean active, float x, float y, int pointerId, boolean clicked) {
        this.touchActive = active;
        this.touchX = clamp(x, 0f, 1f);
        this.touchY = clamp(y, 0f, 1f);
        this.touchPointerId = active ? pointerId : -1;
        setButtonPressed("touchpad", clicked);
    }

    public synchronized ActionFrame stepResolver() {
        Set<String> pressed = new HashSet<>(pressedButtons);
        Set<String> justPressed = new HashSet<>(pressed);
        justPressed.removeAll(prevPressed);
        Set<String> justReleased = new HashSet<>(prevPressed);
        justReleased.removeAll(pressed);

        consumedKeys.removeAll(justReleased);

        List<String[]> chords = new ArrayList<>();
        List<String[]> singles = new ArrayList<>();
        Set<String> modifiers = new HashSet<>();

        for (Map.Entry<String, String> entry : bindings.entrySet()) {
            String actId = entry.getKey();
            String norm = normalizeChord(entry.getValue());
            if (norm.isEmpty() || !ACTIONS_BY_ID.containsKey(actId)) {
                continue;
            }
            int plus = norm.indexOf('+');
            if (plus > 0) {
                String mod = norm.substring(0, plus);
                String key = norm.substring(plus + 1);
                chords.add(new String[]{actId, mod, key});
                modifiers.add(mod);
            } else {
                singles.add(new String[]{actId, norm});
            }
        }

        Set<String> held = new HashSet<>();
        Set<String> tapped = new HashSet<>();
        Set<String> nextActiveChords = new HashSet<>();

        for (String[] c : chords) {
            String actId = c[0], mod = c[1], key = c[2];
            ActionSpec spec = ACTIONS_BY_ID.get(actId);
            if (pressed.contains(mod) && pressed.contains(key)) {
                modifierUsed.add(mod);
                consumedKeys.add(key);
                nextActiveChords.add(actId);
                if ("hold".equals(spec.mode)) {
                    held.add(actId);
                } else if (!activeChords.contains(actId)) {
                    tapped.add(actId);
                }
            }
        }

        activeChords.clear();
        activeChords.addAll(nextActiveChords);

        for (String[] s : singles) {
            String actId = s[0], key = s[1];
            ActionSpec spec = ACTIONS_BY_ID.get(actId);
            if (modifiers.contains(key)) {
                if ("hold".equals(spec.mode)) {
                    if (pressed.contains(key) && !modifierUsed.contains(key)) {
                        held.add(actId);
                    }
                } else {
                    if (justReleased.contains(key) && !modifierUsed.contains(key)) {
                        tapped.add(actId);
                    }
                }
                continue;
            }
            if (consumedKeys.contains(key)) {
                continue;
            }
            if ("hold".equals(spec.mode)) {
                if (pressed.contains(key)) {
                    held.add(actId);
                }
            } else {
                if (justPressed.contains(key)) {
                    tapped.add(actId);
                }
            }
        }

        modifierUsed.removeAll(justReleased);
        prevPressed.clear();
        prevPressed.addAll(pressed);

        activeActions.clear();
        activeActions.addAll(held);
        activeActions.addAll(tapped);

        activeModifiers.clear();
        for (String m : modifiers) {
            if (pressed.contains(m)) {
                activeModifiers.add(m);
            }
        }

        return new ActionFrame(held, tapped, new HashSet<>(activeModifiers));
    }

    public synchronized TouchpadEvent stepTouchpad() {
        long nowMs = SystemClock.uptimeMillis();
        boolean clicked = pressedButtons.contains("touchpad");
        boolean modeChanged = false;
        if (clicked && !tpPrevClick) {
            touchpadMode = "gesture".equals(touchpadMode) ? "mouse" : "gesture";
            modeChanged = true;
            tpClickedDuringTouch = true;
            tpSwipeFired = true;
            markTouchpad("mode_" + touchpadMode);
        }
        tpPrevClick = clicked;
        if (clicked) {
            tpClickedDuringTouch = true;
        }

        String swipe = "";
        float mdx = 0f, mdy = 0f;
        boolean leftTap = false, rightTap = false;

        if (touchActive) {
            boolean isNew = (!tpTouching) || (touchPointerId != tpTouchId);
            if (isNew) {
                tpTouching = true;
                tpTouchId = touchPointerId;
                tpStartX = touchX;
                tpStartY = touchY;
                tpPrevX = touchX;
                tpPrevY = touchY;
                tpStartTimeMs = nowMs;
                tpMaxTravel = 0f;
                tpSwipeFired = false;
                tpClickedDuringTouch = clicked;
            } else {
                float dxTotal = touchX - tpStartX;
                float dyTotal = touchY - tpStartY;
                float dist = (float) Math.hypot(dxTotal, dyTotal);
                if (dist > tpMaxTravel) {
                    tpMaxTravel = dist;
                }
                if ("gesture".equals(touchpadMode)) {
                    if (!tpSwipeFired && !tpClickedDuringTouch) {
                        if (Math.abs(dxTotal) >= 0.22f || Math.abs(dyTotal) >= 0.22f) {
                            if (Math.abs(dyTotal) >= Math.abs(dxTotal)) {
                                swipe = dyTotal < 0f ? "up" : "down";
                            } else {
                                swipe = dxTotal < 0f ? "left" : "right";
                            }
                            tpSwipeFired = true;
                            markTouchpad("swipe_" + swipe);
                        }
                    }
                } else if (!clicked) {
                    float stepDx = touchX - tpPrevX;
                    float stepDy = touchY - tpPrevY;
                    if (Math.abs(stepDx) < 0.35f && Math.abs(stepDy) < 0.35f) {
                        float scale = 1550f * clamp(touchpadSensitivity, 0.3f, 2.5f);
                        mdx = stepDx * scale;
                        mdy = stepDy * scale * 0.62f;
                    }
                }
                tpPrevX = touchX;
                tpPrevY = touchY;
            }
        } else if (tpTouching) {
            long elapsed = nowMs - tpStartTimeMs;
            if ("mouse".equals(touchpadMode) && !tpClickedDuringTouch && !modeChanged
                    && elapsed <= 250L && tpMaxTravel <= 0.065f) {
                if (tpStartX < 0.5f) {
                    leftTap = true;
                    markTouchpad("tap_left");
                } else {
                    rightTap = true;
                    markTouchpad("tap_right");
                }
            }
            tpTouching = false;
            tpTouchId = -1;
            tpSwipeFired = false;
            tpClickedDuringTouch = false;
        }

        if (!swipe.isEmpty()) {
            String swipeAction = touchpadSwipes.get(swipe);
            if (swipeAction != null && !swipeAction.isEmpty()) {
                activeActions.add(swipeAction);
            }
        }
        return new TouchpadEvent(touchpadMode, modeChanged, swipe, mdx, mdy, leftTap, rightTap);
    }

    public synchronized String getSwipeAction(String direction) {
        String act = touchpadSwipes.get(direction);
        return act == null ? "" : act;
    }

    private void markTouchpad(String label) {
        touchpadLastEvent = label;
        touchpadLastEventAt = System.currentTimeMillis() / 1000.0;
    }

    public synchronized String callApi(String path, String bodyJson) {
        try {
            JSONObject payload = (bodyJson == null || bodyJson.trim().isEmpty())
                    ? new JSONObject()
                    : new JSONObject(bodyJson);

            if ("/api/toggle".equals(path)) {
                enabled = payload.has("enabled") ? payload.optBoolean("enabled", !enabled) : !enabled;
                if (!enabled) {
                    clearInputStateLocked();
                    PetitPadAccessibilityService.cancelActiveGesturesIfRunning();
                }
                return new JSONObject().put("enabled", enabled).toString();
            }
            if ("/api/config".equals(path)) {
                applyConfigPatchLocked(payload);
                if (!isTargetWindowAllowedLocked()) {
                    clearInputStateLocked();
                    PetitPadAccessibilityService.cancelActiveGesturesIfRunning();
                }
                saveToPrefsLocked();
                return new JSONObject().put("config", configToJsonLocked()).toString();
            }
            if ("/api/device".equals(path)) {
                String targetId = payload.optString("id", "");
                boolean ok = false;
                for (DeviceInfo d : devices) {
                    if (d.id.equals(targetId)) {
                        selectedDeviceId = targetId;
                        clearInputStateLocked();
                        PetitPadAccessibilityService.cancelActiveGesturesIfRunning();
                        ok = true;
                        break;
                    }
                }
                return new JSONObject().put("ok", ok).toString();
            }
            if ("/api/rescan".equals(path)) {
                List<DeviceInfo> scanned = scanDevices();
                JSONArray arr = new JSONArray();
                for (DeviceInfo d : scanned) {
                    arr.put(d.toJson());
                }
                return new JSONObject().put("devices", arr).toString();
            }
            if ("/api/rumble".equals(path)) {
                float strength = (float) payload.optDouble("strength", 0.45);
                float duration = (float) payload.optDouble("duration", 0.22);
                boolean ok = rumble(strength, duration);
                return new JSONObject().put("ok", ok).toString();
            }
            if ("/api/bindings".equals(path)) {
                Map<String, String> nextBindings = new LinkedHashMap<>(bindings);
                JSONObject bPatch = payload.optJSONObject("bindings");
                if (bPatch != null) {
                    Iterator<String> it = bPatch.keys();
                    while (it.hasNext()) {
                        String actId = it.next();
                        if (!ACTIONS_BY_ID.containsKey(actId)) {
                            continue;
                        }
                        String norm = normalizeChord(bPatch.optString(actId, ""));
                        if (!norm.isEmpty()) {
                            for (Map.Entry<String, String> entry : nextBindings.entrySet()) {
                                if (!entry.getKey().equals(actId) && norm.equals(entry.getValue())) {
                                    entry.setValue("");
                                }
                            }
                        }
                        nextBindings.put(actId, norm);
                    }
                }
                String validationError = validateBindings(nextBindings);
                if (validationError != null) {
                    JSONObject err = bindingsPayloadLocked();
                    err.put("ok", false);
                    err.put("error", validationError);
                    return err.toString();
                }
                bindings.clear();
                bindings.putAll(nextBindings);
                JSONObject sPatch = payload.optJSONObject("touchpad_swipes");
                if (sPatch != null) {
                    for (String dir : new String[]{"up", "down", "left", "right"}) {
                        if (sPatch.has(dir)) {
                            String actId = sPatch.optString(dir, "");
                            if (actId.isEmpty() || ACTIONS_BY_ID.containsKey(actId)) {
                                touchpadSwipes.put(dir, actId);
                            }
                        }
                    }
                }
                resetResolverLocked();
                saveToPrefsLocked();
                return bindingsPayloadLocked().toString();
            }
            if ("/api/bindings/reset".equals(path)) {
                resetDefaultsInMemory();
                resetResolverLocked();
                saveToPrefsLocked();
                return bindingsPayloadLocked().toString();
            }
            if ("/api/touchpad/mode".equals(path)) {
                String mode = payload.optString("mode", "gesture");
                if ("gesture".equals(mode) || "mouse".equals(mode)) {
                    touchpadMode = mode;
                    tpSwipeFired = true;
                    tpClickedDuringTouch = true;
                    markTouchpad("mode_" + mode);
                }
                return new JSONObject().put("mode", touchpadMode).toString();
            }
            if ("/api/capture".equals(path)) {
                captureActive = payload.optBoolean("active", false);
                if (captureActive) {
                    clearInputStateLocked();
                    PetitPadAccessibilityService.cancelActiveGesturesIfRunning();
                } else {
                    resetResolverLocked();
                }
                return new JSONObject().put("capture_active", captureActive).toString();
            }
        } catch (Exception ignored) {
        }
        return "{}";
    }

    private void resetResolverLocked() {
        prevPressed.clear();
        modifierUsed.clear();
        consumedKeys.clear();
        activeChords.clear();
        activeActions.clear();
        activeModifiers.clear();
    }

    private void applyConfigPatchLocked(JSONObject patch) {
        if (patch.has("deadzone_left")) {
            deadzoneLeft = clamp((float) patch.optDouble("deadzone_left", deadzoneLeft), 0.02f, 0.45f);
        }
        if (patch.has("deadzone_right")) {
            deadzoneRight = clamp((float) patch.optDouble("deadzone_right", deadzoneRight), 0.02f, 0.45f);
        }
        if (patch.has("sprint_threshold")) {
            sprintThreshold = clamp((float) patch.optDouble("sprint_threshold", sprintThreshold), 0.55f, 0.99f);
        }
        if (patch.has("trigger_threshold")) {
            triggerThreshold = clamp((float) patch.optDouble("trigger_threshold", triggerThreshold), 0.05f, 0.90f);
        }
        if (patch.has("look_sensitivity")) {
            lookSensitivity = clamp((float) patch.optDouble("look_sensitivity", lookSensitivity), 0.25f, 3.0f);
        }
        if (patch.has("touchpad_sensitivity")) {
            touchpadSensitivity = clamp((float) patch.optDouble("touchpad_sensitivity", touchpadSensitivity), 0.30f, 2.5f);
        }
        if (patch.has("invert_y")) {
            invertY = patch.optBoolean("invert_y", invertY);
        }
        if (patch.has("nintendo_confirm_east")) {
            nintendoConfirmEast = patch.optBoolean("nintendo_confirm_east", nintendoConfirmEast);
        }
        if (patch.has("target_any_window")) {
            targetAnyWindow = patch.optBoolean("target_any_window", targetAnyWindow);
        }
        if (patch.has("target_package")) {
            String pkg = patch.optString("target_package", "");
            targetPackage = pkg == null ? "" : pkg.trim();
        }
        if (patch.has("auto_alt_mouse_mode")) {
            autoAltMouseMode = patch.optBoolean("auto_alt_mouse_mode", autoAltMouseMode);
        }
    }

    private JSONObject configToJsonLocked() throws JSONException {
        JSONObject o = new JSONObject();
        o.put("deadzone_left", round3(deadzoneLeft));
        o.put("deadzone_right", round3(deadzoneRight));
        o.put("sprint_threshold", round3(sprintThreshold));
        o.put("trigger_threshold", round3(triggerThreshold));
        o.put("look_sensitivity", round3(lookSensitivity));
        o.put("touchpad_sensitivity", round3(touchpadSensitivity));
        o.put("invert_y", invertY);
        o.put("nintendo_confirm_east", nintendoConfirmEast);
        o.put("target_any_window", targetAnyWindow);
        o.put("target_package", targetPackage);
        o.put("auto_alt_mouse_mode", autoAltMouseMode);
        return o;
    }

    private JSONObject bindingsPayloadLocked() throws JSONException {
        JSONObject bObj = new JSONObject();
        for (Map.Entry<String, String> e : bindings.entrySet()) {
            bObj.put(e.getKey(), e.getValue());
        }
        JSONObject sObj = new JSONObject();
        for (Map.Entry<String, String> e : touchpadSwipes.entrySet()) {
            sObj.put(e.getKey(), e.getValue());
        }
        JSONObject res = new JSONObject();
        res.put("bindings", bObj);
        res.put("touchpad_swipes", sObj);
        return res;
    }

    public synchronized String buildStateJson() {
        try {
            JSONObject root = new JSONObject();
            DeviceInfo active = getActiveDevice();

            root.put("enabled", enabled);
            root.put("device", active == null ? JSONObject.NULL : active.toJson());
            JSONArray devArr = new JSONArray();
            for (DeviceInfo d : devices) {
                devArr.put(d.toJson());
            }
            root.put("devices", devArr);
            root.put("config", configToJsonLocked());

            JSONArray actArr = new JSONArray();
            for (ActionSpec spec : ACTION_CATALOG) {
                actArr.put(spec.toJson());
            }
            root.put("actions", actArr);

            JSONObject bp = bindingsPayloadLocked();
            root.put("bindings", bp.getJSONObject("bindings"));
            root.put("touchpad_swipes", bp.getJSONObject("touchpad_swipes"));

            JSONObject tpObj = new JSONObject();
            tpObj.put("mode", touchpadMode);
            tpObj.put("last_event", touchpadLastEvent);
            tpObj.put("last_event_at", touchpadLastEventAt);
            root.put("touchpad", tpObj);

            JSONObject readObj = new JSONObject();
            readObj.put("connected", active != null);
            JSONArray pressedArr = new JSONArray();
            List<String> sortedPressed = new ArrayList<>(pressedButtons);
            Collections.sort(sortedPressed);
            for (String p : sortedPressed) {
                pressedArr.put(p);
            }
            readObj.put("pressed", pressedArr);
            readObj.put("left_stick", new JSONArray().put(round3(lx)).put(round3(ly)));
            readObj.put("right_stick", new JSONArray().put(round3(rx)).put(round3(ry)));
            readObj.put("triggers", new JSONArray().put(round3(lt)).put(round3(rt)));
            JSONObject touchObj = new JSONObject();
            touchObj.put("active", touchActive);
            touchObj.put("x", round3(touchX));
            touchObj.put("y", round3(touchY));
            touchObj.put("click", pressedButtons.contains("touchpad"));
            readObj.put("touch", touchObj);
            root.put("reading", readObj);

            JSONArray aa = new JSONArray();
            List<String> sortedAct = new ArrayList<>(activeActions);
            Collections.sort(sortedAct);
            for (String a : sortedAct) {
                aa.put(a);
            }
            root.put("active_actions", aa);

            JSONArray am = new JSONArray();
            for (String m : activeModifiers) {
                am.put(m);
            }
            root.put("active_modifiers", am);

            root.put("capture_active", captureActive);
            root.put("fps", 60);
            root.put("game_running", accessibilityRunning);
            root.put("foreground", accessibilityRunning && isTargetWindowAllowedLocked());
            root.put("is_admin", true);
            root.put("game_elevated", false);
            root.put("uipi_blocked", false);
            root.put("send_ok", accessibilityRunning);
            root.put("android_a11y", accessibilityRunning);
            root.put("updated", System.currentTimeMillis() / 1000.0);
            return root.toString();
        } catch (JSONException e) {
            return "{}";
        }
    }

    private static float clamp(float v, float lo, float hi) {
        return Math.max(lo, Math.min(hi, v));
    }

    private static double round3(float v) {
        return Math.round(v * 1000.0) / 1000.0;
    }
}
