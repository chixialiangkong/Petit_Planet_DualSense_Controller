package com.petitpad.gamepad;

import android.accessibilityservice.AccessibilityService;
import android.accessibilityservice.GestureDescription;
import android.graphics.Path;
import android.util.DisplayMetrics;
import android.view.InputDevice;
import android.view.KeyEvent;
import android.view.WindowManager;
import android.view.accessibility.AccessibilityEvent;

/**
 * PetitPad Android 免 Root 无障碍映射服务。
 *
 * - 当用户在《星布谷地》或其他游戏前台中操作实体手柄时，通过系统标准
 *   AccessibilityService.onKeyEvent + dispatchGesture 派发屏幕触控手势；
 * - 当 PetitPad 主界面在前台或正在录制按键时，不拦截事件，交由 MainActivity 实时展示与录制。
 */
public final class PetitPadAccessibilityService extends AccessibilityService {

    private static volatile PetitPadAccessibilityService activeService;
    private PadState padState;

    public static PetitPadAccessibilityService getActiveService() {
        return activeService;
    }

    @Override
    protected void onServiceConnected() {
        super.onServiceConnected();
        activeService = this;
        padState = PadState.getInstance(this);
        padState.setAccessibilityRunning(true);
    }

    @Override
    public void onDestroy() {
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
        // 无需额外处理
    }

    @Override
    protected boolean onKeyEvent(KeyEvent event) {
        if (event == null) {
            return false;
        }
        if (padState == null) {
            padState = PadState.getInstance(this);
        }
        int sources = event.getSource();
        boolean fromGamepad = (sources & InputDevice.SOURCE_GAMEPAD) == InputDevice.SOURCE_GAMEPAD
                || (sources & InputDevice.SOURCE_JOYSTICK) == InputDevice.SOURCE_JOYSTICK
                || (sources & InputDevice.SOURCE_DPAD) == InputDevice.SOURCE_DPAD;
        if (!fromGamepad) {
            return false;
        }

        // 在 PetitPad 自身窗口内或处于改键录制模式时，不拦截，让界面自由展示/录制
        if (!padState.isEnabled()
                || padState.isCaptureActive()
                || getPackageName().equals(padState.getCurrentForegroundPackage())) {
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
        for (String actionId : frame.tappedActions) {
            triggerActionGesture(actionId);
        }
        if (down) {
            for (String actionId : frame.heldActions) {
                triggerActionGesture(actionId);
            }
        }
        return true;
    }

    public void triggerActionGesture(String actionId) {
        if (padState == null || actionId == null || actionId.isEmpty()) {
            return;
        }
        PadState.ActionSpec spec = padState.getActionSpec(actionId);
        if (spec == null) {
            return;
        }
        dispatchNormalizedTap(spec.touchX, spec.touchY, "hold".equals(spec.mode) ? 140L : 55L);
    }

    public void dispatchNormalizedTap(float nx, float ny, long durationMs) {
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
        GestureDescription.StrokeDescription stroke =
                new GestureDescription.StrokeDescription(path, 0L, Math.max(30L, durationMs));
        GestureDescription gesture = new GestureDescription.Builder()
                .addStroke(stroke)
                .build();
        dispatchGesture(gesture, null, null);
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
