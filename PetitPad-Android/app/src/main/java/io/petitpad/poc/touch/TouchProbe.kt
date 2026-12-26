package io.petitpad.poc.touch

import android.accessibilityservice.GestureDescription
import android.content.Context
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.Path
import android.graphics.Rect
import android.os.Handler
import android.os.Looper
import android.util.Log
import android.view.Display
import android.view.MotionEvent
import android.view.View
import androidx.compose.runtime.mutableStateOf

interface GestureBackend {
    fun submit(gesture: GestureDescription, result: (Boolean) -> Unit): Boolean
}

class TouchProbe {
    val result = mutableStateOf("等待运行。也可用手指触碰靶区观察原始事件。")
    val busy = mutableStateOf(false)
    private val handler = Handler(Looper.getMainLooper())
    private var run: Run? = null
    private val sampleTimeout = Runnable { finish("等待系统手势回调超时") }

    private class Run(val case: TouchCase, val trace: TouchTrace)

    fun start(case: TouchCase, surface: TouchSurface?, backend: GestureBackend?) {
        if (busy.value) return
        if (backend == null) {
            result.value = "请先在系统设置启用 PetitPad 无障碍服务。"
            return
        }
        val gesture = surface?.buildGesture(case)
        if (gesture == null) {
            result.value = "请确保靶区完整显示在当前获得焦点的主屏窗口中，再试一次。"
            return
        }
        val current = Run(case, TouchTrace())
        run = current
        busy.value = true
        result.value = "${case.title}已发起，等待系统和靶区结果。"
        handler.postDelayed(sampleTimeout, 4000)
        try {
            if (!backend.submit(gesture) { completed ->
                    if (run === current) {
                        if (completed) handler.postDelayed({
                            if (run === current) finish("系统回调完成", assess = true)
                        }, 140)
                        else finish("系统取消手势")
                    }
                }) finish("系统拒绝分发手势")
        } catch (error: RuntimeException) {
            Log.w("PetitPad", "Gesture dispatch failed", error)
            finish("分发异常 · ${error.javaClass.simpleName}")
        }
    }

    fun record(action: Action, id: Int, samples: List<Sample>, time: Long) {
        val current = run
        if (current != null) current.trace.record(action, id, samples, time)
        if (action != Action.MOVE) {
            val ids = samples.joinToString { it.id.toString() }
            Log.i("PetitPadTouch", "origin=${current?.case ?: "unclassified"} action=$action changed=$id " +
                "ids=[$ids] t=$time")
        }
    }

    fun stopWhenHidden() = finish("靶区失焦，结果作废")

    private fun finish(reason: String, assess: Boolean = false) {
        val current = run ?: return
        run = null
        handler.removeCallbacks(sampleTimeout)
        val outcome = if (assess && current.trace.matches(current.case)) "靶区事件通过" else "本次未通过"
        result.value = "${current.case.title} · $reason · $outcome\n${current.trace.describe()}"
        Log.i("PetitPadTouch", result.value.replace('\n', ' '))
        busy.value = false
    }
}

class TouchSurface(context: Context, private val probe: TouchProbe) : View(context) {
    private val pen = Paint(Paint.ANTI_ALIAS_FLAG)
    private var points = emptyList<Sample>()
    var rawEvent = mutableStateOf("等待触控事件")
        private set

    init {
        contentDescription = "触控靶区，显示触点与滑动路径"
    }

    override fun onDraw(canvas: Canvas) {
        canvas.drawColor(Color.rgb(20, 31, 39))
        pen.color = Color.rgb(50, 72, 80)
        pen.strokeWidth = 1f
        for (index in 1..3) {
            val x = width * index / 4f
            val y = height * index / 4f
            canvas.drawLine(x, 0f, x, height.toFloat(), pen)
            canvas.drawLine(0f, y, width.toFloat(), y, pen)
        }
        val guideRadius = resources.displayMetrics.density * 5f
        pen.color = Color.rgb(89, 146, 148)
        pen.strokeWidth = guideRadius / 3
        for (stroke in strokesFor(TouchCase.MULTI)) {
            canvas.drawLine(stroke.from.x * width, stroke.from.y * height,
                stroke.to.x * width, stroke.to.y * height, pen)
            canvas.drawCircle(stroke.from.x * width, stroke.from.y * height, guideRadius, pen)
        }
        points.forEach {
            pen.color = if (it.id % 2 == 0) Color.rgb(133, 246, 205) else Color.rgb(255, 210, 128)
            canvas.drawCircle(it.point.x * width, it.point.y * height, guideRadius * 2, pen)
        }
    }

    override fun onTouchEvent(event: MotionEvent): Boolean {
        if (!event.isFromSource(android.view.InputDevice.SOURCE_TOUCHSCREEN)) return false
        val action = when (event.actionMasked) {
            MotionEvent.ACTION_DOWN -> Action.DOWN
            MotionEvent.ACTION_MOVE -> Action.MOVE
            MotionEvent.ACTION_POINTER_DOWN -> Action.POINTER_DOWN
            MotionEvent.ACTION_POINTER_UP -> Action.POINTER_UP
            MotionEvent.ACTION_UP -> Action.UP
            MotionEvent.ACTION_CANCEL -> Action.CANCEL
            else -> Action.OTHER
        }
        if (action == Action.DOWN) parent?.requestDisallowInterceptTouchEvent(true)
        val id = event.getPointerId(event.actionIndex)
        val samples = (0 until event.pointerCount).map { index ->
            Sample(event.getPointerId(index), Point(event.getX(index) / width, event.getY(index) / height))
        }
        points = when (action) {
            Action.UP, Action.CANCEL -> emptyList()
            Action.POINTER_UP -> samples.filterNot { it.id == id }
            else -> samples
        }
        if (action != Action.MOVE) rawEvent.value = "$action · IDs ${samples.joinToString { it.id.toString() }}"
        probe.record(action, id, samples, event.eventTime)
        invalidate()
        if (action == Action.UP) performClick()
        return true
    }

    override fun performClick(): Boolean = super.performClick()

    fun buildGesture(case: TouchCase): GestureDescription? {
        val visible = Rect()
        if (!hasWindowFocus() || display?.displayId != Display.DEFAULT_DISPLAY || width <= 0 || height <= 0 ||
            !getLocalVisibleRect(visible) || visible.width() != width || visible.height() != height) return null
        val screen = IntArray(2).also(::getLocationOnScreen)
        val gesture = GestureDescription.Builder()
        for (stroke in strokesFor(case)) {
            val path = Path().apply {
                moveTo(screen[0] + stroke.from.x * width, screen[1] + stroke.from.y * height)
                if (stroke.from != stroke.to) lineTo(screen[0] + stroke.to.x * width, screen[1] + stroke.to.y * height)
            }
            gesture.addStroke(GestureDescription.StrokeDescription(path, stroke.start, stroke.duration))
        }
        return gesture.build()
    }
}
