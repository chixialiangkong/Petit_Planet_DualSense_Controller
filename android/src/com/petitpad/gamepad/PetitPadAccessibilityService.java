package com.petitpad.gamepad;

import android.accessibilityservice.AccessibilityService;
import android.accessibilityservice.GestureDescription;
import android.graphics.Path;
import android.os.Handler;
import android.os.Looper;
import android.util.DisplayMetrics;
import android.view.InputDevice;
import android.view.KeyEvent;
import android.view.WindowManager;
import android.view.accessibility.AccessibilityEvent;

/**
 * PetitPad Android 免 Root 无障碍映射服务。
 *
 * - 当用户在已配置的目标窗口（或显式开启 target_any_window 时）前台中操作当前选中的实体手柄时，
 *   通过系统标准 AccessibilityService.onKeyEvent + dispatchGesture 派发屏幕触控手势；
 * - 按住类 (hold) 动作使用 StrokeDescription(willContinue=true) + continueStroke 维持持续按压，
 *   松开时派发最终 willContinue=false 笔划抬手；失焦、暂停、录制、切设备或服务中断时取消所有按住会话；
 * - 支持范围说明：AccessibilityService 仅接收硬件 KeyEvent；摇杆和触控板轴目前仅在 MainActivity
 *   的 dispatchGenericMotionEvent 路径接收，切到游戏后是否能经平台支持路径接收需真机独立验证。
 */
public final class PetitPadAccessibilityService extends AccessibilityService {

    private static volatile PetitPadAccessibilityService activeService;
    private final Handler mainHandler = new Handler(Looper.getMainLooper());
    private PadState padState;
    private HoldGestureController holdController;

    private final HoldGestureController.ActionLookup actionLookup = actionId -> {
        if (padState == null) {
            return null;
        }
        final PadState.ActionSpec spec = padState.getActionSpec(actionId);
        if (spec == null) {
            return null;
        }
        return new HoldGestureController.ActionCoords() {
            @Override
            public float getTouchX() {
                return spec.touchX;
            }

            @Override
            public float getTouchY() {
                return spec.touchY;
            }

            @Override
            public boolean isHold() {
                return "hold".equals(spec.mode);
            }
        };
    };

    private final HoldGestureController.Dispatcher gestureDispatcher = new HoldGestureController.Dispatcher() {
        @Override
        public Object startHold(String actionId, float nx, float ny, long durationMs,
                                Runnable onCompleted, Runnable onCancelled) {
            if (padState == null || !padState.canDispatchGestures()) {
                return null;
            }
            Path path = buildPointPath(nx, ny);
            GestureDescription.StrokeDescription stroke =
                    new GestureDescription.StrokeDescription(path, 0L, Math.max(20L, durationMs), true);
            return dispatchStroke(stroke, onCompleted, onCancelled) ? stroke : null;
        }

        @Override
        public Object continueHold(String actionId, Object prevStroke, float nx, float ny,
                                   long durationMs, boolean willContinue,
                                   Runnable onCompleted, Runnable onCancelled) {
            if (!(prevStroke instanceof GestureDescription.StrokeDescription)) {
                return null;
            }
            if (willContinue && (padState == null || !padState.canDispatchGestures())) {
                return null;
            }
            Path path = buildPointPath(nx, ny);
            GestureDescription.StrokeDescription next = ((GestureDescription.StrokeDescription) prevStroke)
                    .continueStroke(path, 0L, Math.max(10L, durationMs), willContinue);
            return dispatchStroke(next, onCompleted, onCancelled) ? next : null;
        }

        @Override
        public boolean dispatchTap(String actionId, float nx, float ny, long durationMs) {
            if (padState == null || !padState.canDispatchGestures()) {
                return false;
            }
            return dispatchNormalizedTap(nx, ny, durationMs);
        }
    };

    public static PetitPadAccessibilityService getActiveService() {
        return activeService;
    }

    public static void cancelActiveGesturesIfRunning() {
        PetitPadAccessibilityService svc = activeService;
        if (svc != null) {
            svc.cancelAllActiveGestures();
        }
    }

    public void cancelAllActiveGestures() {
        if (holdController != null) {
            holdController.cancelAll();
        }
    }

    @Override
    protected void onServiceConnected() {
        super.onServiceConnected();
        activeService = this;
        padState = PadState.getInstance(this);
        holdController = new HoldGestureController(gestureDispatcher);
        padState.setAccessibilityRunning(true);
    }

    @Override
    public void onDestroy() {
        cancelAllActiveGestures();
        if (padState != null) {
            padState.setAccessibilityRunning(false);
        }
        if (activeService == this) {
            activeService = null;
        }
        super.onDestroy();
    }

    @Override
    public void onAccessibilityEvent(AccessibilityEvent event) {
        if (event == null || padState == null) {
            return;
        }
        if (event.getEventType() == AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED
                && event.getPackageName() != null) {
            padState.setCurrentForegroundPackage(event.getPackageName().toString());
        }
    }

    @Override
    public void onInterrupt() {
        cancelAllActiveGestures();
        if (padState != null) {
            padState.clearInputState();
        }
    }

    @Override
    protected boolean onKeyEvent(KeyEvent event) {
        if (event == null) {
            return false;
        }
        if (padState == null) {
            padState = PadState.getInstance(this);
        }
        if (holdController == null) {
            holdController = new HoldGestureController(gestureDispatcher);
        }
        int sources = event.getSource();
        boolean fromGamepad = (sources & InputDevice.SOURCE_GAMEPAD) == InputDevice.SOURCE_GAMEPAD
                || (sources & InputDevice.SOURCE_JOYSTICK) == InputDevice.SOURCE_JOYSTICK
                || (sources & InputDevice.SOURCE_DPAD) == InputDevice.SOURCE_DPAD;
        if (!fromGamepad) {
            return false;
        }

        // 统一检查：服务开关、非录制、目标窗口允许、且事件来自当前选中的物理手柄
        if (!padState.canDispatchGestures() || !padState.matchesActiveDevice(event.getDeviceId())) {
            return false;
        }

        String btn = mapKeyCodeToButton(event.getKeyCode(), padState);
        if (btn == null) {
            return false;
        }

        boolean down = event.getAction() == KeyEvent.ACTION_DOWN;
        boolean up = event.getAction() == KeyEvent.ACTION_UP;
        if (!down && !up) {
            return false;
        }
        if (down && event.getRepeatCount() > 0) {
            return true;
        }

        padState.setButtonPressed(btn, down);
        PadState.ActionFrame frame = padState.stepResolver();
        holdController.syncHeldActions(frame.heldActions, actionLookup);
        for (String actionId : frame.tappedActions) {
            holdController.triggerTap(actionId, actionLookup);
        }
        return true;
    }

    public void triggerActionGesture(String actionId) {
        if (padState == null || actionId == null || actionId.isEmpty()) {
            return;
        }
        if (!padState.canDispatchGestures()) {
            return;
        }
        if (holdController == null) {
            holdController = new HoldGestureController(gestureDispatcher);
        }
        holdController.triggerTap(actionId, actionLookup);
    }

    private Path buildPointPath(float nx, float ny) {
        DisplayMetrics dm = new DisplayMetrics();
        WindowManager wm = (WindowManager) getSystemService(WINDOW_SERVICE);
        if (wm != null && wm.getDefaultDisplay() != null) {
            wm.getDefaultDisplay().getRealMetrics(dm);
        } else {
            dm = getResources().getDisplayMetrics();
        }
        float x = Math.max(8f, Math.min(dm.widthPixels - 8f, nx * dm.widthPixels));
        float y = Math.max(8f, Math.min(dm.heightPixels - 8f, ny * dm.heightPixels));
        Path path = new Path();
        path.moveTo(x, y);
        return path;
    }

    private boolean dispatchStroke(GestureDescription.StrokeDescription stroke,
                                   Runnable onCompleted, Runnable onCancelled) {
        GestureDescription gesture = new GestureDescription.Builder()
                .addStroke(stroke)
                .build();
        GestureResultCallback callback = null;
        if (onCompleted != null || onCancelled != null) {
            callback = new GestureResultCallback() {
                @Override
                public void onCompleted(GestureDescription gestureDescription) {
                    if (onCompleted != null) {
                        onCompleted.run();
                    }
                }

                @Override
                public void onCancelled(GestureDescription gestureDescription) {
                    if (onCancelled != null) {
                        onCancelled.run();
                    }
                }
            };
        }
        return dispatchGesture(gesture, callback, mainHandler);
    }

    public boolean dispatchNormalizedTap(float nx, float ny, long durationMs) {
        Path path = buildPointPath(nx, ny);
        GestureDescription.StrokeDescription stroke =
                new GestureDescription.StrokeDescription(path, 0L, Math.max(30L, durationMs));
        return dispatchStroke(stroke, null, null);
    }

    public static String mapKeyCodeToButton(int keyCode, PadState state) {
        PadState.DeviceInfo active = state.getActiveDevice();
        boolean isSwitch = active != null && "switch".equals(active.kind);
        boolean swapSwitchFace = isSwitch && state.isNintendoConfirmEast();

        switch (keyCode) {
            case KeyEvent.KEYCODE_BUTTON_A:
                return swapSwitchFace ? "east" : "south";
            case KeyEvent.KEYCODE_BUTTON_B:
                return swapSwitchFace ? "south" : "east";
            case KeyEvent.KEYCODE_BUTTON_X:
                return swapSwitchFace ? "north" : "west";
            case KeyEvent.KEYCODE_BUTTON_Y:
                return swapSwitchFace ? "west" : "north";
            case KeyEvent.KEYCODE_BUTTON_L1:
                return "l1";
            case KeyEvent.KEYCODE_BUTTON_R1:
                return "r1";
            case KeyEvent.KEYCODE_BUTTON_L2:
                return "l2";
            case KeyEvent.KEYCODE_BUTTON_R2:
                return "r2";
            case KeyEvent.KEYCODE_BUTTON_THUMBL:
                return "l3";
            case KeyEvent.KEYCODE_BUTTON_THUMBR:
                return "r3";
            case KeyEvent.KEYCODE_BUTTON_START:
                return "start";
            case KeyEvent.KEYCODE_BUTTON_SELECT:
            case KeyEvent.KEYCODE_BACK:
                return keyCode == KeyEvent.KEYCODE_BUTTON_SELECT ? "back" : null;
            case KeyEvent.KEYCODE_BUTTON_MODE:
                return "guide";
            case KeyEvent.KEYCODE_DPAD_UP:
                return "dpad_up";
            case KeyEvent.KEYCODE_DPAD_DOWN:
                return "dpad_down";
            case KeyEvent.KEYCODE_DPAD_LEFT:
                return "dpad_left";
            case KeyEvent.KEYCODE_DPAD_RIGHT:
                return "dpad_right";
            case KeyEvent.KEYCODE_BUTTON_1:
            case KeyEvent.KEYCODE_BUTTON_14:
                return "touchpad";
            case KeyEvent.KEYCODE_MEDIA_RECORD:
            case KeyEvent.KEYCODE_BUTTON_13:
                return "share";
            default:
                return null;
        }
    }
}
