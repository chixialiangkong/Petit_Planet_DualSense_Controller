package io.petitpad.receiver

import android.app.Instrumentation
import android.os.Bundle
import android.os.SystemClock
import android.view.InputDevice
import android.view.MotionEvent

/** Exercises the two real overlay windows on the 720x1280 API 33 test AVD. */
class TwoFingerTest : Instrumentation() {
    override fun onCreate(arguments: Bundle?) {
        super.onCreate(arguments)
        start()
    }

    override fun onStart() {
        check(android.os.Build.FINGERPRINT.contains("sdk_slim"))
        val monitor = addMonitor(TouchTestActivity::class.java.name, null, false)
        uiAutomation.executeShellCommand("am start -W -n io.petitpad.poc/.MainActivity").use {
            android.os.ParcelFileDescriptor.AutoCloseInputStream(it).readBytes()
        }
        Thread.sleep(1500)
        val root = checkNotNull(uiAutomation.rootInActiveWindow)
        check(root.packageName == "io.petitpad.poc")
        fun find(node: android.view.accessibility.AccessibilityNodeInfo):
            android.view.accessibility.AccessibilityNodeInfo? {
            if (node.text?.contains("松手后回放") == true) return node
            for (i in 0 until node.childCount) find(node.getChild(i) ?: continue)?.let { return it }
            return null
        }
        var button = checkNotNull(find(root))
        while (!button.isClickable) button = checkNotNull(button.parent)
        check(button.performAction(android.view.accessibility.AccessibilityNodeInfo.ACTION_CLICK))
        val target = checkNotNull(waitForMonitorWithTimeout(monitor,5000))
        Thread.sleep(1800)
        check(target.hasWindowFocus() && target.window.decorView.width == 720)
        val observed = mutableListOf<Int>()
        runOnMainSync {
            val original = target.window.callback
            target.window.callback = object : android.view.Window.Callback by original {
                override fun dispatchTouchEvent(event: MotionEvent): Boolean {
                    check(event.getRawY(0) < 700f)
                    if (event.pointerCount == 2) {
                        check(event.getPointerId(0) != event.getPointerId(1))
                        check(event.getRawX(1) in 535f..545f)
                    }
                    observed.add(event.actionMasked)
                    return original.dispatchTouchEvent(event)
                }
            }
        }
        val clock = SystemClock.uptimeMillis()
        val props = Array(2) { index -> MotionEvent.PointerProperties().apply {
            id = index
            toolType = MotionEvent.TOOL_TYPE_FINGER
        } }
        val points = Array(2) { index -> MotionEvent.PointerCoords().apply {
            x = if (index == 0) 230f else 619f
            y = 746f
            pressure = 1f
            size = .1f
        } }
        fun touch(action: Int, count: Int) {
            val e = MotionEvent.obtain(clock,SystemClock.uptimeMillis(),action,count,props,points,
                0,0,1f,1f,0,0,InputDevice.SOURCE_TOUCHSCREEN,0)
            try { check(uiAutomation.injectInputEvent(e,true)) } finally { e.recycle() }
        }
        touch(MotionEvent.ACTION_DOWN,1)
        Thread.sleep(160)
        touch(MotionEvent.ACTION_POINTER_DOWN or 256,2)
        Thread.sleep(420)
        touch(MotionEvent.ACTION_POINTER_UP or 256,2)
        Thread.sleep(130)
        touch(MotionEvent.ACTION_UP,1)
        Thread.sleep(1600)
        runOnMainSync {
            check(MotionEvent.ACTION_MOVE in observed)
            check(observed.filter { it != MotionEvent.ACTION_MOVE } == listOf(
                MotionEvent.ACTION_DOWN, MotionEvent.ACTION_POINTER_DOWN,
                MotionEvent.ACTION_POINTER_UP, MotionEvent.ACTION_UP))
        }
        finish(-1, Bundle().apply { putString("result","W + Space replay PASS") })
    }
}
