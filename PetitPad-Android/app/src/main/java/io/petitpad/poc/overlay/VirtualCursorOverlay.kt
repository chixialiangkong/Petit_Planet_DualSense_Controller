package io.petitpad.poc.overlay

import android.content.Context
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.PixelFormat
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import android.view.Gravity
import android.view.View
import android.view.WindowManager
import kotlin.math.abs

/**
 * Lightweight pure-View full-screen overlay for rendering the R3 virtual cursor.
 * Uses [postInvalidateOnAnimation] for partial/vsync-aligned redraws without ever calling
 * `WindowManager.updateViewLayout()` during cursor movement.
 */
class VirtualCursorView(context: Context) : View(context) {
    private val density = resources.displayMetrics.density
    private val outerRadius = 15f * density
    private val innerRadius = 5f * density
    private val crosshairLen = 6f * density
    private val dirtyPad = (outerRadius + crosshairLen + 6f * density).toInt()

    private val haloPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        strokeWidth = 3.5f * density
        color = Color.argb(190, 15, 23, 42)
    }

    private val ringPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        strokeWidth = 2.0f * density
        color = Color.argb(245, 255, 255, 255)
    }

    private val dotPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.FILL
        color = Color.argb(245, 56, 189, 248)
    }

    var cursorX: Float = 0f
        private set
    var cursorY: Float = 0f
        private set
    var cursorVisible: Boolean = false
        private set

    fun setCursorState(visible: Boolean, x: Float, y: Float) {
        val prevVisible = cursorVisible
        val prevX = cursorX
        val prevY = cursorY
        val changed = prevVisible != visible || abs(x - prevX) > 0.25f || abs(y - prevY) > 0.25f
        if (!changed) return

        cursorVisible = visible
        cursorX = x
        cursorY = y

        // Compute tight dirty rectangle covering previous & current cursor positions for partial redraw
        val left = (minOf(prevX, x) - dirtyPad).toInt().coerceAtLeast(0)
        val top = (minOf(prevY, y) - dirtyPad).toInt().coerceAtLeast(0)
        val right = (maxOf(prevX, x) + dirtyPad).toInt()
        val bottom = (maxOf(prevY, y) + dirtyPad).toInt()
        if (right > left && bottom > top) {
            postInvalidateOnAnimation(left, top, right, bottom)
        } else {
            postInvalidateOnAnimation()
        }
    }

    override fun onDraw(canvas: Canvas) {
        if (!cursorVisible) return
        val cx = cursorX
        val cy = cursorY
        canvas.drawCircle(cx, cy, outerRadius, haloPaint)
        canvas.drawCircle(cx, cy, outerRadius, ringPaint)
        canvas.drawCircle(cx, cy, innerRadius, dotPaint)
        // Subtle 4-direction ticks for crisp visual alignment in game menus
        val inner = outerRadius + 1.5f * density
        val outer = inner + crosshairLen
        canvas.drawLine(cx - outer, cy, cx - inner, cy, ringPaint)
        canvas.drawLine(cx + inner, cy, cx + outer, cy, ringPaint)
        canvas.drawLine(cx, cy - outer, cx, cy - inner, ringPaint)
        canvas.drawLine(cx, cy + inner, cx, cy + outer, ringPaint)
    }
}

/**
 * Manages attaching, showing, updating, and hiding [VirtualCursorView]:
 * - Accessibility Engine uses `TYPE_ACCESSIBILITY_OVERLAY`.
 * - Wireless ADB / Shizuku Engine uses `TYPE_APPLICATION_OVERLAY`.
 * - Always sets `FLAG_NOT_FOCUSABLE | FLAG_NOT_TOUCHABLE | FLAG_LAYOUT_IN_SCREEN | FLAG_LAYOUT_NO_LIMITS`
 *   and `LAYOUT_IN_DISPLAY_CUTOUT_MODE_SHORT_EDGES`.
 * - Shown ONLY when `isMenuMode == true`; updates cursor via [VirtualCursorView.setCursorState]
 *   (`postInvalidateOnAnimation()`) without calling `updateViewLayout()`.
 */
class CursorOverlayManager(
    private val context: Context,
    private val useAccessibilityOverlay: Boolean,
) {
    private val mainHandler = Handler(Looper.getMainLooper())
    private val windowManager: WindowManager? by lazy {
        context.getSystemService(WindowManager::class.java)
    }

    private var cursorView: VirtualCursorView? = null
    private var attached = false

    fun buildLayoutParams(): WindowManager.LayoutParams {
        val windowType = if (useAccessibilityOverlay) {
            WindowManager.LayoutParams.TYPE_ACCESSIBILITY_OVERLAY
        } else {
            WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY
        }
        val flags = WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or
            WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE or
            WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN or
            WindowManager.LayoutParams.FLAG_LAYOUT_NO_LIMITS
        return WindowManager.LayoutParams(
            WindowManager.LayoutParams.MATCH_PARENT,
            WindowManager.LayoutParams.MATCH_PARENT,
            windowType,
            flags,
            PixelFormat.TRANSLUCENT,
        ).apply {
            gravity = Gravity.TOP or Gravity.START
            layoutInDisplayCutoutMode = WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_SHORT_EDGES
            title = "PetitPlanetVirtualCursor"
        }
    }

    fun update(visible: Boolean, x: Float, y: Float) {
        if (Looper.myLooper() == Looper.getMainLooper()) {
            updateOnMain(visible, x, y)
        } else {
            mainHandler.post { updateOnMain(visible, x, y) }
        }
    }

    fun hide() {
        update(visible = false, x = 0f, y = 0f)
    }

    fun destroy() {
        if (Looper.myLooper() == Looper.getMainLooper()) {
            destroyOnMain()
        } else {
            mainHandler.post { destroyOnMain() }
        }
    }

    private fun updateOnMain(visible: Boolean, x: Float, y: Float) {
        if (!visible) {
            cursorView?.let { view ->
                view.setCursorState(visible = false, x = view.cursorX, y = view.cursorY)
                view.visibility = View.GONE
            }
            return
        }
        if (!useAccessibilityOverlay && !Settings.canDrawOverlays(context)) {
            return
        }
        val view = ensureAttachedOnMain() ?: return
        if (view.visibility != View.VISIBLE) {
            view.visibility = View.VISIBLE
        }
        view.setCursorState(visible = true, x = x, y = y)
    }

    private fun ensureAttachedOnMain(): VirtualCursorView? {
        if (attached && cursorView != null) return cursorView
        val wm = windowManager ?: return null
        val view = cursorView ?: VirtualCursorView(context).also { cursorView = it }
        val ok = runCatching {
            wm.addView(view, buildLayoutParams())
            true
        }.getOrDefault(false)
        attached = ok
        return if (ok) view else null
    }

    private fun destroyOnMain() {
        val view = cursorView
        cursorView = null
        if (attached && view != null) {
            runCatching { windowManager?.removeViewImmediate(view) }
        }
        attached = false
    }
}
