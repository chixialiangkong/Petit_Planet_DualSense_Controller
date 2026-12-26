package io.petitpad.poc.overlay

import android.annotation.SuppressLint
import android.content.Context
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.PixelFormat
import android.graphics.RectF
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import android.view.Gravity
import android.view.MotionEvent
import android.view.View
import android.view.WindowManager
import io.petitpad.poc.profile.ContentRect
import io.petitpad.poc.profile.GameProfile
import io.petitpad.poc.profile.PadButton
import io.petitpad.poc.profile.PadTouch
import io.petitpad.poc.profile.PetitPlanetGameRuleSet
import io.petitpad.poc.profile.ResolvedActionOutput
import io.petitpad.poc.profile.ScreenCoordMapper
import kotlin.math.hypot
import android.widget.Toast
import io.petitpad.poc.profile.ProfileRepository
import kotlinx.coroutines.*

data class MvpCalibrationPoint(
    val id: String,
    val label: String,
    val padButton: PadButton?, // null for Left Stick center
    val u: Float,
    val v: Float,
    val color: Int,
)

data class MvpCalibrationResult(
    val leftCenterU: Float,
    val leftCenterV: Float,
    val leftRadius: Float,
    val buttonPoints: Map<PadButton, Pair<Float, Float>>,
)

/**
 * Pure helper resolving initial MVP calibration points (Left Stick + 5 touch buttons) from [GameProfile].
 */
internal object MvpCalibrationDefaults {
    private data class Spec(
        val id: String,
        val label: String,
        val padButton: PadButton,
        val actionId: String,
        val defaultU: Float,
        val defaultV: Float,
        val color: Int,
    )

    private val BUTTON_SPECS = listOf(
        Spec("interact", "A 交互", PadButton.CROSS, "interact", 0.845f, 0.565f, 0xFF38BDF8.toInt()),
        Spec("use_tool", "RT 工具", PadButton.R2, "use_tool", 0.885f, 0.720f, 0xFFF59E0B.toInt()),
        Spec("sprint", "LB 冲刺", PadButton.L1, "sprint", 0.788f, 0.818f, 0xFFA78BFA.toInt()),
        Spec("bag", "X 背包", PadButton.SQUARE, "bag", 0.950f, 0.072f, 0xFF2DD4BF.toInt()),
        Spec("planet_build", "Y 建设", PadButton.TRIANGLE, "planet_build", 0.069f, 0.189f, 0xFFFB7185.toInt()),
    )

    // Preserve the raw default anchor on save so it continues adapting after a resize.
    fun displayPoint(pt: MvpCalibrationPoint, radius: Float, rect: ContentRect) =
        if (pt.padButton != null) ScreenCoordMapper.toScreen(pt.u, pt.v, rect)
        else ScreenCoordMapper.stickCenter(
            pt.u, pt.v, radius, rect,
            PetitPlanetGameRuleSet.resolveDefaultLeftStickAnchor(pt.u, pt.v, true),
        )

    fun extractFromProfile(profile: GameProfile, rect: ContentRect? = null): List<MvpCalibrationPoint> {
        val effective = profile.forMapping()
        val list = mutableListOf<MvpCalibrationPoint>()
        list.add(
            MvpCalibrationPoint(
                id = "left_stick",
                label = "左摇杆",
                padButton = null,
                u = effective.centerX.coerceIn(0.05f, 0.95f),
                v = effective.centerY.coerceIn(0.05f, 0.95f),
                color = 0xFF22C55E.toInt(),
            ),
        )
        for (spec in BUTTON_SPECS) {
            val out = PetitPlanetGameRuleSet.resolveOutput(
                actionId = spec.actionId,
                customBindings = profile.buttons,
                fullTouch = true,
                hybridTouch = true,
            )
            val (u, v) = if (out is ResolvedActionOutput.Touch) {
                if (!out.target.isUserCalibrated && rect != null) {
                    val adapted = ScreenCoordMapper.resolveAdaptiveHudPoint(out.target.u, out.target.v, rect)
                    val norm = ScreenCoordMapper.toNormalized(adapted.x, adapted.y, rect)
                    norm.u to norm.v
                } else {
                    out.target.u to out.target.v
                }
            } else {
                spec.defaultU to spec.defaultV
            }
            list.add(
                MvpCalibrationPoint(
                    id = spec.id,
                    label = spec.label,
                    padButton = spec.padButton,
                    u = u.coerceIn(0.03f, 0.97f),
                    v = v.coerceIn(0.03f, 0.97f),
                    color = spec.color,
                ),
            )
        }
        return list
    }

    fun applyToProfile(profile: GameProfile, result: MvpCalibrationResult): GameProfile {
        var updatedBindings = profile.buttons
        for ((btn, uv) in result.buttonPoints) {
            updatedBindings = updatedBindings.assign(btn, PadTouch.point(uv.first.coerceIn(0f, 1f), uv.second.coerceIn(0f, 1f)))
        }
        return profile.copy(
            centerX = result.leftCenterU.coerceIn(0.05f, 0.95f),
            centerY = result.leftCenterV.coerceIn(0.05f, 0.95f),
            radius = result.leftRadius.coerceIn(0.05f, 0.25f),
            buttons = updatedBindings,
        )
    }

    fun defaultPoints(rect: ContentRect? = null): List<MvpCalibrationPoint> {
        val def = GameProfile.planet()
        return extractFromProfile(def, rect)
    }
}

/**
 * Compact top-center telemetry pill visible over gameplay without blocking touch input elsewhere.
 * Tap the green "校准" button to enter interactive drag-calibration mode right over the game HUD.
 */
@SuppressLint("ViewConstructor")
private class MvpTelemetryPillView(
    context: Context,
    private val onTapCalibrate: () -> Unit,
) : View(context) {
    private val density = resources.displayMetrics.density
    private var statusText = "MVP 就绪 · 等待输入"
    private val bgRect = RectF()
    private val btnRect = RectF()

    private val bgPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.FILL
        color = Color.argb(196, 15, 23, 42)
    }
    private val borderPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        strokeWidth = 1.2f * density
        color = Color.argb(140, 148, 163, 184)
    }
    private val textPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.rgb(241, 245, 249)
        textSize = 11.5f * density
        isFakeBoldText = true
    }
    private val btnPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.FILL
        color = Color.rgb(16, 185, 129)
    }
    private val btnTextPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.rgb(6, 20, 16)
        textSize = 11.5f * density
        textAlign = Paint.Align.CENTER
        isFakeBoldText = true
    }

    fun updateStatus(text: String) {
        if (statusText == text) return
        statusText = text
        val neededW = computeDesiredWidth(text)
        if (width == 0 || neededW > width || neededW < width - (48f * density).toInt()) {
            requestLayout()
        }
        postInvalidateOnAnimation()
    }

    private fun computeDesiredWidth(text: String): Int {
        val textW = textPaint.measureText(text)
        val btnW = 54f * density
        val padH = 12f * density
        val gap = 10f * density
        return (padH * 2 + textW + gap + btnW).toInt().coerceAtLeast((240f * density).toInt())
    }

    override fun onMeasure(widthMeasureSpec: Int, heightMeasureSpec: Int) {
        val w = computeDesiredWidth(statusText)
        val h = (32f * density).toInt()
        setMeasuredDimension(w, h)
    }

    override fun onDraw(canvas: Canvas) {
        val r = height / 2f
        bgRect.set(1f * density, 1f * density, width - 1f * density, height - 1f * density)
        canvas.drawRoundRect(bgRect, r, r, bgPaint)
        canvas.drawRoundRect(bgRect, r, r, borderPaint)

        val btnW = 50f * density
        val btnMargin = 4f * density
        btnRect.set(width - btnW - btnMargin, btnMargin, width - btnMargin, height - btnMargin)
        canvas.drawRoundRect(btnRect, (height - btnMargin * 2) / 2f, (height - btnMargin * 2) / 2f, btnPaint)

        val fm = textPaint.fontMetrics
        val baseline = height / 2f - (fm.ascent + fm.descent) / 2f
        canvas.drawText(statusText, 12f * density, baseline, textPaint)
        canvas.drawText("校准", btnRect.centerX(), baseline, btnTextPaint)
    }

    @SuppressLint("ClickableViewAccessibility")
    override fun onTouchEvent(event: MotionEvent): Boolean {
        if (event.actionMasked == MotionEvent.ACTION_UP) {
            onTapCalibrate()
            return true
        }
        return true
    }
}

/**
 * Full-screen interactive drag-calibration overlay shown right on top of the live game HUD.
 * Users drag the 1 joystick circle + 5 button targets directly onto the game's real icons and tap "保存生效".
 */
@SuppressLint("ViewConstructor")
private class MvpDragCalibrationView(
    context: Context,
    private val rectProvider: () -> ContentRect,
    private val onSave: (MvpCalibrationResult) -> Unit,
    private val onCancel: () -> Unit,
) : View(context) {
    private val density = resources.displayMetrics.density
    private val points = mutableListOf<MvpCalibrationPoint>()
    private var stickRadiusFraction: Float = 0.13f
    private var draggingIndex: Int = -1

    private val saveRect = RectF()
    private val resetRect = RectF()
    private val radiusMinusRect = RectF()
    private val radiusPlusRect = RectF()
    private val cancelRect = RectF()

    private val scrimPaint = Paint().apply { color = Color.argb(85, 2, 6, 23) }
    private val toolbarPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply { color = Color.argb(225, 15, 23, 42) }
    private val btnFillPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply { style = Paint.Style.FILL }
    private val btnTextPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.WHITE
        textSize = 12f * density
        textAlign = Paint.Align.CENTER
        isFakeBoldText = true
    }
    private val guideTextPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.WHITE
        textSize = 11.5f * density
        textAlign = Paint.Align.CENTER
        isFakeBoldText = true
    }
    private val circleFillPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply { style = Paint.Style.FILL }
    private val circleStrokePaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        strokeWidth = 2.6f * density
    }
    private val stickRingPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        strokeWidth = 2.2f * density
        color = Color.argb(215, 34, 197, 94)
    }

    fun load(initialPoints: List<MvpCalibrationPoint>, initialRadius: Float) {
        points.clear()
        points.addAll(initialPoints)
        stickRadiusFraction = initialRadius.coerceIn(0.05f, 0.25f)
        draggingIndex = -1
        invalidate()
    }

    override fun onDraw(canvas: Canvas) {
        canvas.drawRect(0f, 0f, width.toFloat(), height.toFloat(), scrimPaint)
        val rect = effectiveRect()

        // Top toolbar with action buttons
        val barH = 44f * density
        val barW = minOf(width - 32f * density, 540f * density)
        val barL = (width - barW) / 2f
        val barT = 10f * density
        canvas.drawRoundRect(RectF(barL, barT, barL + barW, barT + barH), 22f * density, 22f * density, toolbarPaint)

        val gap = 6f * density
        val pad = 8f * density
        val innerW = barW - pad * 2 - gap * 4
        val wSave = innerW * 0.25f
        val wReset = innerW * 0.21f
        val wRad = innerW * 0.17f
        val wCancel = innerW * 0.20f
        var x = barL + pad
        val bTop = barT + 6f * density
        val bBot = barT + barH - 6f * density

        saveRect.set(x, bTop, x + wSave, bBot); x += wSave + gap
        radiusMinusRect.set(x, bTop, x + wRad, bBot); x += wRad + gap
        radiusPlusRect.set(x, bTop, x + wRad, bBot); x += wRad + gap
        resetRect.set(x, bTop, x + wReset, bBot); x += wReset + gap
        cancelRect.set(x, bTop, x + wCancel, bBot)

        drawButton(canvas, saveRect, "保存生效", Color.rgb(16, 185, 129))
        drawButton(canvas, radiusMinusRect, "圈-", Color.rgb(51, 65, 85))
        drawButton(canvas, radiusPlusRect, "圈+", Color.rgb(51, 65, 85))
        drawButton(canvas, resetRect, "默认", Color.rgb(71, 85, 105))
        drawButton(canvas, cancelRect, "取消", Color.rgb(220, 38, 38))

        canvas.drawText(
            "直接拖动圆点对齐游戏图标（B 键默认系统返回）",
            width / 2f,
            barT + barH + 18f * density,
            guideTextPaint,
        )

        val handleR = 27f * density
        val stickRadiusPx = ScreenCoordMapper.circularStickRadiusPx(rect, stickRadiusFraction)

        points.forEachIndexed { idx, pt ->
            val screen = MvpCalibrationDefaults.displayPoint(pt, stickRadiusFraction, rect)
            val isStick = pt.padButton == null
            if (isStick) {
                canvas.drawCircle(screen.x, screen.y, stickRadiusPx, stickRingPaint)
            }
            circleFillPaint.color = Color.argb(if (idx == draggingIndex) 170 else 115, Color.red(pt.color), Color.green(pt.color), Color.blue(pt.color))
            circleStrokePaint.color = pt.color
            canvas.drawCircle(screen.x, screen.y, handleR, circleFillPaint)
            canvas.drawCircle(screen.x, screen.y, handleR, circleStrokePaint)

            val fm = guideTextPaint.fontMetrics
            val baseline = screen.y - (fm.ascent + fm.descent) / 2f
            canvas.drawText(pt.label, screen.x, baseline, guideTextPaint)
        }
    }

    private fun drawButton(canvas: Canvas, rect: RectF, label: String, color: Int) {
        btnFillPaint.color = color
        canvas.drawRoundRect(rect, rect.height() / 2f, rect.height() / 2f, btnFillPaint)
        val fm = btnTextPaint.fontMetrics
        val baseline = rect.centerY() - (fm.ascent + fm.descent) / 2f
        canvas.drawText(label, rect.centerX(), baseline, btnTextPaint)
    }

    private fun effectiveRect() = rectProvider()

    @SuppressLint("ClickableViewAccessibility")
    override fun onTouchEvent(event: MotionEvent): Boolean {
        val tx = event.x
        val ty = event.y
        val rect = effectiveRect()
        when (event.actionMasked) {
            MotionEvent.ACTION_DOWN -> {
                if (saveRect.contains(tx, ty)) {
                    emitSave()
                    return true
                }
                if (cancelRect.contains(tx, ty)) {
                    onCancel()
                    return true
                }
                if (resetRect.contains(tx, ty)) {
                    load(MvpCalibrationDefaults.defaultPoints(rect), GameProfile.planet().radius)
                    return true
                }
                if (radiusMinusRect.contains(tx, ty)) {
                    stickRadiusFraction = (stickRadiusFraction - 0.015f).coerceIn(0.05f, 0.25f)
                    invalidate()
                    return true
                }
                if (radiusPlusRect.contains(tx, ty)) {
                    stickRadiusFraction = (stickRadiusFraction + 0.015f).coerceIn(0.05f, 0.25f)
                    invalidate()
                    return true
                }
                val hitR = 46f * density
                var bestIdx = -1
                var bestDist = hitR
                points.forEachIndexed { idx, pt ->
                    val sp = MvpCalibrationDefaults.displayPoint(pt, stickRadiusFraction, rect)
                    val d = hypot(tx - sp.x, ty - sp.y)
                    if (d < bestDist) {
                        bestDist = d
                        bestIdx = idx
                    }
                }
                draggingIndex = bestIdx
                invalidate()
                return true
            }
            MotionEvent.ACTION_MOVE -> {
                if (draggingIndex in points.indices) {
                    val norm = ScreenCoordMapper.toNormalized(tx, ty, rect)
                    val cur = points[draggingIndex]
                    points[draggingIndex] = cur.copy(
                        u = if (cur.padButton == null) norm.u.coerceIn(0.05f, 0.95f) else norm.u.coerceIn(0.03f, 0.97f),
                        v = if (cur.padButton == null) norm.v.coerceIn(0.05f, 0.95f) else norm.v.coerceIn(0.03f, 0.97f),
                    )
                    invalidate()
                }
                return true
            }
            MotionEvent.ACTION_UP, MotionEvent.ACTION_CANCEL -> {
                draggingIndex = -1
                invalidate()
                return true
            }
        }
        return true
    }

    private fun emitSave() {
        val stick = points.firstOrNull { it.padButton == null }
        val buttons = linkedMapOf<PadButton, Pair<Float, Float>>()
        for (pt in points) {
            val btn = pt.padButton ?: continue
            buttons[btn] = pt.u to pt.v
        }
        onSave(
            MvpCalibrationResult(
                leftCenterU = stick?.u ?: 0.16f,
                leftCenterV = stick?.v ?: 0.74f,
                leftRadius = stickRadiusFraction,
                buttonPoints = buttons,
            ),
        )
    }
}

/**
 * Coordinates the compact live telemetry pill and full-screen drag-calibration overlay over the live game.
 */
internal class MvpLiveCalibrationOverlayManager(
    private val context: Context,
    private val useAccessibilityOverlay: Boolean,
    private val rectProvider: () -> ContentRect,
    private val profileProvider: () -> GameProfile,
    private val onEditModeChanged: suspend (editing: Boolean) -> Boolean,
    private val applyLive: suspend (GameProfile) -> Boolean,
) {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private var busy = false
    private var hidden = false
    private val mainHandler = Handler(Looper.getMainLooper())
    private val windowManager: WindowManager? by lazy { context.getSystemService(WindowManager::class.java) }
    private var pillView: MvpTelemetryPillView? = null
    private var pillAttached = false
    private var editorView: MvpDragCalibrationView? = null
    private var editorAttached = false

    @Volatile
    var isEditing: Boolean = false
        private set

    private fun overlayWindowType(): Int = if (useAccessibilityOverlay) {
        WindowManager.LayoutParams.TYPE_ACCESSIBILITY_OVERLAY
    } else {
        WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY
    }

    private fun canDraw(): Boolean = useAccessibilityOverlay || Settings.canDrawOverlays(context)

    fun showPill(telemetryText: String) {
        runOnMain {
            if (!canDraw()) return@runOnMain
            if (isEditing) return@runOnMain
            hidden = false
            val pill = ensurePillOnMain() ?: return@runOnMain
            pill.updateStatus(telemetryText)
            if (pill.visibility != View.VISIBLE) pill.visibility = View.VISIBLE
        }
    }

    fun hideAll() {
        runOnMain {
            hidden = true
            if (isEditing && !busy) finishEditing(null)
            pillView?.visibility = View.GONE
        }
    }

    fun destroy() {
        runOnMain {
            scope.cancel()
            isEditing = false
            val wm = windowManager
            if (editorAttached && editorView != null) {
                runCatching { wm?.removeViewImmediate(editorView) }
            }
            editorAttached = false
            editorView = null
            if (pillAttached && pillView != null) {
                runCatching { wm?.removeViewImmediate(pillView) }
            }
            pillAttached = false
            pillView = null
        }
    }

    private fun notice(message: String) = Toast.makeText(context, message, Toast.LENGTH_SHORT).show()

    private fun openEditorOnMain() {
        if (busy || isEditing || !scope.isActive) return
        val editor = runCatching {
            check(canDraw())
            val profile = profileProvider().forMapping()
            val points = MvpCalibrationDefaults.extractFromProfile(profile, rectProvider())
            checkNotNull(ensureEditorOnMain()).also { it.load(points, profile.radius) }
        }.getOrElse {
            editorView?.visibility = View.GONE
            notice("无法打开校准窗口，请检查悬浮窗权限")
            return
        }
        isEditing = true
        busy = true
        pillView?.visibility = View.GONE
        scope.launch {
            val paused = checkedCalibrationStep { onEditModeChanged(true) }
            busy = false
            if (!paused || hidden) {
                if (!paused) notice("暂停映射失败，已取消校准")
                finishEditing(null)
            } else {
                editor.visibility = View.VISIBLE
            }
        }
    }

    private fun finishEditing(result: MvpCalibrationResult?) {
        if (busy || !isEditing) return
        busy = true
        editorView?.visibility = View.GONE
        scope.launch {
            val outcome = completeCalibration(
                save = result?.let { changes ->
                    suspend {
                        val updated = MvpCalibrationDefaults.applyToProfile(profileProvider(), changes)
                        withContext(Dispatchers.IO) { ProfileRepository(context).save(updated) }
                        updated
                    }
                },
                applyLive = applyLive,
                resume = { onEditModeChanged(false) },
            )
            isEditing = false
            busy = false
            if (!hidden) pillView?.visibility = View.VISIBLE
            outcome?.let { notice(it) }
        }
    }

    private fun ensurePillOnMain(): MvpTelemetryPillView? {
        if (pillAttached && pillView != null) return pillView
        val wm = windowManager ?: return null
        val v = pillView ?: MvpTelemetryPillView(context) { openEditorOnMain() }.also { pillView = it }
        val params = WindowManager.LayoutParams(
            WindowManager.LayoutParams.WRAP_CONTENT,
            WindowManager.LayoutParams.WRAP_CONTENT,
            overlayWindowType(),
            WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN,
            PixelFormat.TRANSLUCENT,
        ).apply {
            gravity = Gravity.TOP or Gravity.CENTER_HORIZONTAL
            y = (6f * context.resources.displayMetrics.density).toInt()
            layoutInDisplayCutoutMode = WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_SHORT_EDGES
            title = "PetitPadMvpTelemetry"
        }
        val ok = runCatching { wm.addView(v, params); true }.getOrDefault(false)
        pillAttached = ok
        return if (ok) v else null
    }

    private fun ensureEditorOnMain(): MvpDragCalibrationView? {
        if (editorAttached && editorView != null) return editorView
        val wm = windowManager ?: return null
        val v = editorView ?: MvpDragCalibrationView(
            context = context,
            rectProvider = rectProvider,
            onSave = ::finishEditing,
            onCancel = { finishEditing(null) },
        ).also { it.visibility = View.GONE; editorView = it }
        val params = WindowManager.LayoutParams(
            WindowManager.LayoutParams.MATCH_PARENT,
            WindowManager.LayoutParams.MATCH_PARENT,
            overlayWindowType(),
            WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or
                WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN or
                WindowManager.LayoutParams.FLAG_LAYOUT_NO_LIMITS,
            PixelFormat.TRANSLUCENT,
        ).apply {
            gravity = Gravity.TOP or Gravity.START
            layoutInDisplayCutoutMode = WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_SHORT_EDGES
            title = "PetitPadMvpCalibration"
        }
        val ok = runCatching { wm.addView(v, params); true }.getOrDefault(false)
        editorAttached = ok
        return if (ok) v else null
    }

    private fun runOnMain(block: () -> Unit) {
        if (Looper.myLooper() == Looper.getMainLooper()) block()
        else mainHandler.post(block)
    }
}
