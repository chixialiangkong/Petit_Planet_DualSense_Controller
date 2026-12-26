package io.petitpad.poc.overlay

import android.content.Context
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.PixelFormat
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.provider.Settings
import android.view.Gravity
import android.view.View
import android.view.WindowManager
import io.petitpad.poc.input.Frame
import io.petitpad.poc.input.Phase
import io.petitpad.poc.input.Point
import io.petitpad.poc.profile.ContentRect
import io.petitpad.poc.profile.ScreenCoordMapper

data class DebugTargetGuide(
    val label: String,
    val x: Float,
    val y: Float,
)

/**
 * Lightweight, strictly non-touchable full-screen verification overlay that visualizes:
 * - Left-stick calibrated circle & radius
 * - Every live simulated multi-touch contact (pointer ID + exact pixel coordinates)
 * - Short fading ripples (450ms) so rapid taps remain clearly visible over real game UI
 * - Translucent guide rings for key mapped game buttons to spot coordinate drift instantly
 */
internal class TouchDebugHudView(context: Context) : View(context) {
    private val density = resources.displayMetrics.density
    private val scaledDensity = resources.displayMetrics.scaledDensity

    private data class ActiveFinger(val id: Int, val x: Float, val y: Float)
    private data class TapRipple(val x: Float, val y: Float, val createdAtMs: Long)

    private var stickCenterX = 0f
    private var stickCenterY = 0f
    private var stickRadiusPx = 0f
    private var guides: List<DebugTargetGuide> = emptyList()
    private val activeFingers = mutableListOf<ActiveFinger>()
    private val recentRipples = mutableListOf<TapRipple>()

    private val stickRingPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        strokeWidth = 2f * density
        color = Color.argb(175, 123, 227, 188)
    }
    private val stickVectorPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        strokeWidth = 3f * density
        color = Color.argb(235, 34, 197, 94)
    }
    private val guideRingPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        strokeWidth = 1.4f * density
        color = Color.argb(140, 245, 158, 11)
    }
    private val guideTextPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.argb(210, 254, 243, 199)
        textSize = 9.5f * scaledDensity
        textAlign = Paint.Align.CENTER
        isFakeBoldText = true
    }
    private val fingerFillPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.FILL
        color = Color.argb(95, 56, 189, 248)
    }
    private val fingerStrokePaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        strokeWidth = 2.4f * density
        color = Color.argb(245, 56, 189, 248)
    }
    private val ripplePaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        strokeWidth = 2.5f * density
        color = Color.argb(210, 123, 227, 188)
    }
    private val fingerLabelPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.WHITE
        textSize = 10f * scaledDensity
        textAlign = Paint.Align.CENTER
        isFakeBoldText = true
    }

    fun updateGeometry(centerX: Float, centerY: Float, radiusPx: Float, targetGuides: List<DebugTargetGuide>) {
        stickCenterX = centerX
        stickCenterY = centerY
        stickRadiusPx = radiusPx
        guides = targetGuides
        postInvalidateOnAnimation()
    }

    fun recordFrame(frame: Frame) {
        val now = SystemClock.uptimeMillis()
        activeFingers.clear()
        when (frame.phase) {
            Phase.CANCEL -> Unit
            Phase.UP -> {
                frame.contacts.getOrNull(frame.index)?.let { c ->
                    recentRipples.add(TapRipple(c.position.x, c.position.y, now))
                }
            }
            Phase.LEAVE -> {
                frame.contacts.forEachIndexed { idx, c ->
                    if (idx == frame.index) {
                        recentRipples.add(TapRipple(c.position.x, c.position.y, now))
                    } else {
                        activeFingers.add(ActiveFinger(c.id, c.position.x, c.position.y))
                    }
                }
            }
            Phase.DOWN, Phase.JOIN -> {
                frame.contacts.getOrNull(frame.index)?.let { c ->
                    recentRipples.add(TapRipple(c.position.x, c.position.y, now))
                }
                frame.contacts.forEach { c ->
                    activeFingers.add(ActiveFinger(c.id, c.position.x, c.position.y))
                }
            }
            Phase.MOVE -> {
                frame.contacts.forEach { c ->
                    activeFingers.add(ActiveFinger(c.id, c.position.x, c.position.y))
                }
            }
        }
        while (recentRipples.size > 12) recentRipples.removeAt(0)
        postInvalidateOnAnimation()
    }

    fun clearContacts() {
        activeFingers.clear()
        recentRipples.clear()
        postInvalidateOnAnimation()
    }

    override fun onDraw(canvas: Canvas) {
        // 1. Left stick reference ring
        if (stickRadiusPx > 10f) {
            canvas.drawCircle(stickCenterX, stickCenterY, stickRadiusPx, stickRingPaint)
            canvas.drawCircle(stickCenterX, stickCenterY, 5f * density, stickRingPaint)
            canvas.drawText("LS 中心", stickCenterX, stickCenterY - stickRadiusPx - 6f * density, guideTextPaint)
        }

        // 2. Calibrated HUD button guide markers
        val guideR = 20f * density
        for (g in guides) {
            canvas.drawCircle(g.x, g.y, guideR, guideRingPaint)
            canvas.drawText(g.label, g.x, g.y + 3.5f * density, guideTextPaint)
        }

        // 3. Fading tap ripples
        val now = SystemClock.uptimeMillis()
        var hasAnimatingRipple = false
        val iter = recentRipples.iterator()
        while (iter.hasNext()) {
            val rp = iter.next()
            val age = now - rp.createdAtMs
            if (age >= RIPPLE_DURATION_MS) {
                iter.remove()
            } else {
                hasAnimatingRipple = true
                val progress = age.toFloat() / RIPPLE_DURATION_MS
                ripplePaint.alpha = ((1f - progress) * 210f).toInt().coerceIn(0, 255)
                canvas.drawCircle(rp.x, rp.y, (14f + 26f * progress) * density, ripplePaint)
            }
        }

        // 4. Active multi-touch fingers + Left Stick live drag vector arrow
        val fingerR = 22f * density
        for (f in activeFingers) {
            if (stickRadiusPx > 10f) {
                val dx = f.x - stickCenterX
                val dy = f.y - stickCenterY
                if (dx * dx + dy * dy <= (stickRadiusPx * 1.45f) * (stickRadiusPx * 1.45f)) {
                    canvas.drawLine(stickCenterX, stickCenterY, f.x, f.y, stickVectorPaint)
                }
            }
            canvas.drawCircle(f.x, f.y, fingerR, fingerFillPaint)
            canvas.drawCircle(f.x, f.y, fingerR, fingerStrokePaint)
            canvas.drawText(
                "P${f.id} (${f.x.toInt()},${f.y.toInt()})",
                f.x,
                f.y - fingerR - 6f * density,
                fingerLabelPaint,
            )
        }

        if (hasAnimatingRipple) {
            postInvalidateOnAnimation()
        }
    }

    companion object {
        private const val RIPPLE_DURATION_MS = 450L
    }
}

internal class TouchDebugOverlayManager(
    private val context: Context,
    private val useAccessibilityOverlay: Boolean,
) {
    private val mainHandler = Handler(Looper.getMainLooper())
    private val windowManager: WindowManager? by lazy {
        context.getSystemService(WindowManager::class.java)
    }
    private var view: TouchDebugHudView? = null
    private var attached = false
    private var enabled = false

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
            title = "PetitPlanetTouchDebug"
        }
    }

    fun configure(
        show: Boolean,
        rect: ContentRect,
        leftCenterU: Float,
        leftCenterV: Float,
        leftRadiusFraction: Float,
        guidePoints: List<Pair<String, Point>>,
    ) {
        runOnMain {
            enabled = show
            if (!show) {
                view?.clearContacts()
                view?.visibility = View.GONE
                return@runOnMain
            }
            if (!useAccessibilityOverlay && !Settings.canDrawOverlays(context)) return@runOnMain
            val hud = ensureAttachedOnMain() ?: return@runOnMain
            if (hud.visibility != View.VISIBLE) hud.visibility = View.VISIBLE
            val radiusPx = ScreenCoordMapper.circularStickRadiusPx(rect, leftRadiusFraction)
            val rawCenter = ScreenCoordMapper.toScreen(leftCenterU, leftCenterV, rect)
            val safeCenter = ScreenCoordMapper.clampStickCenterForRadius(rawCenter, radiusPx, rect)
            hud.updateGeometry(
                centerX = safeCenter.x,
                centerY = safeCenter.y,
                radiusPx = radiusPx,
                targetGuides = guidePoints.map { (lbl, pt) -> DebugTargetGuide(lbl, pt.x, pt.y) },
            )
        }
    }

    fun recordFrame(frame: Frame) {
        if (!enabled) return
        runOnMain {
            if (!enabled) return@runOnMain
            view?.recordFrame(frame)
        }
    }

    fun hide() {
        runOnMain {
            enabled = false
            view?.clearContacts()
            view?.visibility = View.GONE
        }
    }

    fun destroy() {
        runOnMain {
            enabled = false
            val v = view
            view = null
            if (attached && v != null) {
                runCatching { windowManager?.removeViewImmediate(v) }
            }
            attached = false
        }
    }

    private fun ensureAttachedOnMain(): TouchDebugHudView? {
        if (attached && view != null) return view
        val wm = windowManager ?: return null
        val v = view ?: TouchDebugHudView(context).also { view = it }
        val ok = runCatching {
            wm.addView(v, buildLayoutParams())
            true
        }.getOrDefault(false)
        attached = ok
        return if (ok) v else null
    }

    private fun runOnMain(block: () -> Unit) {
        if (Looper.myLooper() == Looper.getMainLooper()) block()
        else mainHandler.post(block)
    }
}
