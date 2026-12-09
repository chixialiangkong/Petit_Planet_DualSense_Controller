package com.petitpad.gamepad;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.content.Context;
import android.content.Intent;
import android.graphics.Color;
import android.hardware.input.InputManager;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.provider.Settings;
import android.view.InputDevice;
import android.view.KeyEvent;
import android.view.MotionEvent;
import android.view.View;
import android.view.Window;
import android.webkit.JavascriptInterface;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;

import org.json.JSONObject;

/**
 * PetitPad Android 主窗口：
 * - 加载纯白 Muse 风格 + Steam 线稿控制台 UI (file:///android_asset/index.html)
 * - 实时监听蓝牙 / OTG USB 手柄热插拔、摇杆、扳机、按键与 DualSense 触控板
 * - 通过 window.AndroidPad 桥接所有自定义改键、组合键、触控板模式与震动测试
 */
public final class MainActivity extends Activity implements InputManager.InputDeviceListener {

    private static final long UI_PUSH_INTERVAL_MS = 16L; // ~60 Hz

    private WebView webView;
    private PadState padState;
    private InputManager inputManager;
    private final Handler uiHandler = new Handler(Looper.getMainLooper());
    private boolean pageReady = false;
    private boolean running = false;

    private final Runnable pushStateLoop = new Runnable() {
        @Override
        public void run() {
            if (!running) {
                return;
            }
            if (pageReady && webView != null) {
                pushStateToWeb();
            }
            uiHandler.postDelayed(this, UI_PUSH_INTERVAL_MS);
        }
    };

    @SuppressLint("SetJavaScriptEnabled")
    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        Window w = getWindow();
        w.setStatusBarColor(Color.WHITE);
        w.setNavigationBarColor(Color.WHITE);
        if (Build.VERSION.SDK_INT >= 23) {
            View decor = w.getDecorView();
            int flags = decor.getSystemUiVisibility() | View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR;
            if (Build.VERSION.SDK_INT >= 26) {
                flags |= View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR;
            }
            decor.setSystemUiVisibility(flags);
        }

        padState = PadState.getInstance(this);
        padState.setCurrentForegroundPackage(getPackageName());
        inputManager = (InputManager) getSystemService(Context.INPUT_SERVICE);

        webView = new WebView(this);
        webView.setBackgroundColor(Color.WHITE);
        webView.setOverScrollMode(View.OVER_SCROLL_NEVER);

        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setAllowFileAccess(true);
        settings.setBuiltInZoomControls(false);
        settings.setDisplayZoomControls(false);

        webView.addJavascriptInterface(new AndroidPadBridge(), "AndroidPad");
        webView.setWebViewClient(new WebViewClient() {
            @Override
            public void onPageFinished(WebView view, String url) {
                pageReady = true;
                pushStateToWeb();
            }
        });

        setContentView(webView);
        webView.loadUrl("file:///android_asset/index.html");
    }

    @Override
    protected void onResume() {
        super.onResume();
        padState.setCurrentForegroundPackage(getPackageName());
        padState.clearInputState();
        padState.scanDevices();
        if (inputManager != null) {
            inputManager.registerInputDeviceListener(this, uiHandler);
        }
        running = true;
        uiHandler.removeCallbacks(pushStateLoop);
        uiHandler.post(pushStateLoop);
    }

    @Override
    protected void onPause() {
        running = false;
        uiHandler.removeCallbacks(pushStateLoop);
        if (inputManager != null) {
            inputManager.unregisterInputDeviceListener(this);
        }
        if (padState != null) {
            padState.clearInputState();
        }
        super.onPause();
    }

    @Override
    protected void onDestroy() {
        running = false;
        uiHandler.removeCallbacks(pushStateLoop);
        if (webView != null) {
            webView.destroy();
            webView = null;
        }
        super.onDestroy();
    }

    @Override
    public void onInputDeviceAdded(int deviceId) {
        padState.scanDevices();
        pushStateToWeb();
    }

    @Override
    public void onInputDeviceRemoved(int deviceId) {
        padState.scanDevices();
        pushStateToWeb();
    }

    @Override
    public void onInputDeviceChanged(int deviceId) {
        padState.scanDevices();
        pushStateToWeb();
    }

    @Override
    public boolean dispatchKeyEvent(KeyEvent event) {
        int sources = event.getSource();
        boolean fromGamepad = (sources & InputDevice.SOURCE_GAMEPAD) == InputDevice.SOURCE_GAMEPAD
                || (sources & InputDevice.SOURCE_JOYSTICK) == InputDevice.SOURCE_JOYSTICK
                || (sources & InputDevice.SOURCE_DPAD) == InputDevice.SOURCE_DPAD;
        if (fromGamepad && padState.matchesActiveDevice(event.getDeviceId())) {
            String btn = PetitPadAccessibilityService.mapKeyCodeToButton(event.getKeyCode(), padState);
            if (btn != null) {
                boolean down = event.getAction() == KeyEvent.ACTION_DOWN;
                boolean up = event.getAction() == KeyEvent.ACTION_UP;
                if (down || up) {
                    padState.setButtonPressed(btn, down);
                    if (!padState.isCaptureActive()) {
                        padState.stepResolver();
                        padState.stepTouchpad();
                    }
                    pushStateToWeb();
                    return true;
                }
            }
        }
        return super.dispatchKeyEvent(event);
    }

    @Override
    public boolean dispatchGenericMotionEvent(MotionEvent event) {
        int sources = event.getSource();
        InputDevice dev = event.getDevice();
        if (dev == null || !padState.matchesActiveDevice(event.getDeviceId())) {
            return super.dispatchGenericMotionEvent(event);
        }

        // DualSense 触控板事件（Android 12+ 暴露为 SOURCE_TOUCHPAD）
        if ((sources & InputDevice.SOURCE_TOUCHPAD) == InputDevice.SOURCE_TOUCHPAD) {
            handleGamepadTouchpad(event, dev);
            pushStateToWeb();
            return true;
        }

        if ((sources & InputDevice.SOURCE_JOYSTICK) == InputDevice.SOURCE_JOYSTICK
                && event.getAction() == MotionEvent.ACTION_MOVE) {
            float lx = getCenteredAxis(event, dev, MotionEvent.AXIS_X);
            float ly = -getCenteredAxis(event, dev, MotionEvent.AXIS_Y);
            float rx = getCenteredAxis(event, dev, MotionEvent.AXIS_Z);
            float ry = -getCenteredAxis(event, dev, MotionEvent.AXIS_RZ);
            if (Math.abs(rx) < 0.001f && Math.abs(ry) < 0.001f) {
                float altRx = getCenteredAxis(event, dev, MotionEvent.AXIS_RX);
                float altRy = -getCenteredAxis(event, dev, MotionEvent.AXIS_RY);
                if (Math.abs(altRx) > 0.001f || Math.abs(altRy) > 0.001f) {
                    rx = altRx;
                    ry = altRy;
                }
            }
            float lt = Math.max(event.getAxisValue(MotionEvent.AXIS_LTRIGGER),
                    event.getAxisValue(MotionEvent.AXIS_BRAKE));
            float rt = Math.max(event.getAxisValue(MotionEvent.AXIS_RTRIGGER),
                    event.getAxisValue(MotionEvent.AXIS_GAS));
            float hatX = event.getAxisValue(MotionEvent.AXIS_HAT_X);
            float hatY = event.getAxisValue(MotionEvent.AXIS_HAT_Y);

            padState.updateAxes(lx, ly, rx, ry, lt, rt, hatX, hatY);
            if (!padState.isCaptureActive()) {
                padState.stepResolver();
            }
            pushStateToWeb();
            return true;
        }
        return super.dispatchGenericMotionEvent(event);
    }

    private void handleGamepadTouchpad(MotionEvent event, InputDevice dev) {
        int action = event.getActionMasked();
        boolean active = (action == MotionEvent.ACTION_DOWN
                || action == MotionEvent.ACTION_MOVE
                || action == MotionEvent.ACTION_HOVER_MOVE
                || action == MotionEvent.ACTION_HOVER_ENTER);
        boolean clicked = (event.getButtonState() & MotionEvent.BUTTON_PRIMARY) != 0;

        float nx = 0.5f;
        float ny = 0.5f;
        InputDevice.MotionRange xr = dev.getMotionRange(MotionEvent.AXIS_X, InputDevice.SOURCE_TOUCHPAD);
        InputDevice.MotionRange yr = dev.getMotionRange(MotionEvent.AXIS_Y, InputDevice.SOURCE_TOUCHPAD);
        if (xr != null && xr.getRange() > 0f) {
            nx = (event.getX() - xr.getMin()) / xr.getRange();
        }
        if (yr != null && yr.getRange() > 0f) {
            ny = (event.getY() - yr.getMin()) / yr.getRange();
        }
        int pid = event.getPointerCount() > 0 ? event.getPointerId(0) : 0;
        padState.updateTouchpad(active, nx, ny, pid, clicked);
        if (!padState.isCaptureActive()) {
            PadState.TouchpadEvent tp = padState.stepTouchpad();
            PetitPadAccessibilityService svc = PetitPadAccessibilityService.getActiveService();
            if (svc != null && !tp.swipe.isEmpty() && padState.canDispatchGestures()) {
                svc.triggerActionGesture(padState.getSwipeAction(tp.swipe));
            }
        }
    }

    private static float getCenteredAxis(MotionEvent event, InputDevice dev, int axis) {
        float val = event.getAxisValue(axis);
        if (dev != null) {
            InputDevice.MotionRange range = dev.getMotionRange(axis, event.getSource());
            if (range != null && Math.abs(val) <= range.getFlat()) {
                return 0f;
            }
        }
        return val;
    }

    private void pushStateToWeb() {
        if (!pageReady || webView == null) {
            return;
        }
        final String stateJson = padState.buildStateJson();
        final String js = "window.__onAndroidState && window.__onAndroidState(" + JSONObject.quote(stateJson) + ");";
        webView.post(() -> {
            if (webView != null) {
                webView.evaluateJavascript(js, null);
            }
        });
    }

    private final class AndroidPadBridge {
        @JavascriptInterface
        public String getState() {
            return padState.buildStateJson();
        }

        @JavascriptInterface
        public String callApi(String url, String bodyJson) {
            String res = padState.callApi(url, bodyJson);
            uiHandler.post(MainActivity.this::pushStateToWeb);
            return res;
        }

        @JavascriptInterface
        public void openAccessibilitySettings() {
            uiHandler.post(() -> {
                try {
                    Intent intent = new Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS);
                    intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                    startActivity(intent);
                } catch (Exception ignored) {
                }
            });
        }
    }
}
