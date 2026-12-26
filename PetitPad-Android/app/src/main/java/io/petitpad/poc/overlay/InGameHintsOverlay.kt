package io.petitpad.poc.overlay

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
import android.view.View
import android.view.WindowManager
import io.petitpad.poc.controller.ButtonLayoutFamily
import io.petitpad.poc.controller.GamepadButton
import io.petitpad.poc.mapping.PcPetitPlanetCatalog
import io.petitpad.poc.presentation.GamepadButtonGlyphs

data class HintKeyChip(
    val keyLegend: String,
    val actionLabel: String,
)

data class InGameHintModel(
    val visible: Boolean,
    val modeTag: String,
    val accentArgb: Int,
    val hints: List<HintKeyChip>,
)

/**
 * Pure-Kotlin builder generating layout-aware in-game control hints for《星布谷地》and generic games.
 * Adapts automatically to PlayStation (×○□△ / L1 R1 / L2 R2), Xbox (ABXY / LB RB / LT RT),
 * and Nintendo (BAYX / L R / ZL ZR) legends across Exploration, Build Mode (3 tool groups),
 * and R3 Menu Cursor Mode.
 */
object InGameHintModelBuilder {
    private const val COLOR_EXPLORE = 0xFF7BE3BC.toInt()
    private const val COLOR_BUILD = 0xFFF59E0B.toInt()
    private const val COLOR_MENU = 0xFF38BDF8.toInt()

    fun build(
        enabled: Boolean,
        foregroundActive: Boolean,
        layout: ButtonLayoutFamily,
        buildMode: Boolean,
        buildToolGroup: Int,
        menuMode: Boolean,
        pcSchemeEnabled: Boolean = true,
    ): InGameHintModel {
        if (!enabled || !foregroundActive) {
            return InGameHintModel(visible = false, modeTag = "", accentArgb = COLOR_EXPLORE, hints = emptyList())
        }
        fun k(btn: GamepadButton): String = GamepadButtonGlyphs.label(btn, layout)

        if (menuMode) {
            return InGameHintModel(
                visible = true,
                modeTag = "菜单光标",
                accentArgb = COLOR_MENU,
                hints = listOf(
                    HintKeyChip("LS", "移动光标"),
                    HintKeyChip(k(GamepadButton.SOUTH), "点击"),
                    HintKeyChip("RS", "滑动列表"),
                    HintKeyChip("${k(GamepadButton.EAST)}/R3", "退出"),
                ),
            )
        }

        if (pcSchemeEnabled && buildMode) {
            val groupIdx = buildToolGroup.mod(PcPetitPlanetCatalog.BUILD_TOOL_GROUP_NAMES.size)
            val groupName = PcPetitPlanetCatalog.BUILD_TOOL_GROUP_NAMES[groupIdx]
            return InGameHintModel(
                visible = true,
                modeTag = "建造 · $groupName",
                accentArgb = COLOR_BUILD,
                hints = listOf(
                    HintKeyChip("↑↓→", "工具1-3"),
                    HintKeyChip(k(GamepadButton.RB), "切工具组"),
                    HintKeyChip("${k(GamepadButton.RB)}+${k(GamepadButton.LT)}/${k(GamepadButton.RT)}", "撤销/重做"),
                    HintKeyChip(k(GamepadButton.WEST), "回收"),
                    HintKeyChip("长按←", "退出建造"),
                ),
            )
        }

        if (pcSchemeEnabled) {
            return InGameHintModel(
                visible = true,
                modeTag = "探索",
                accentArgb = COLOR_EXPLORE,
                hints = listOf(
                    HintKeyChip(k(GamepadButton.RT), "工具"),
                    HintKeyChip(k(GamepadButton.SOUTH), "交互"),
                    HintKeyChip(k(GamepadButton.LB), "冲刺"),
                    HintKeyChip(k(GamepadButton.LT), "工具环"),
                    HintKeyChip("长按←", "建造"),
                    HintKeyChip("R3", "光标"),
                ),
            )
        }

        return InGameHintModel(
            visible = true,
            modeTag = "手柄映射",
            accentArgb = COLOR_EXPLORE,
            hints = listOf(
                HintKeyChip("LS", "移动"),
                HintKeyChip("RS", "视角"),
                HintKeyChip(k(GamepadButton.SOUTH), "确认"),
                HintKeyChip(k(GamepadButton.EAST), "返回"),
                HintKeyChip("R3", "菜单光标"),
            ),
        )
    }
}

/**
 * Lightweight, zero-touch-interference pure-View HUD bar rendered at top-center over the game.
 * Draws a sleek semi-transparent capsule with mode pill + brand-aware button prompt badges.
 */
class InGameHintHudView(context: Context) : View(context) {
    private val density = resources.displayMetrics.density
    private val scaledDensity = resources.displayMetrics.scaledDensity

    private var model = InGameHintModel(false, "", 0xFF7BE3BC.toInt(), emptyList())

    private val bgPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.FILL
        color = Color.argb(182, 13, 21, 29)
    }
    private val borderPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        strokeWidth = 1f * density
        color = Color.argb(135, 96, 130, 152)
    }
    private val modeBgPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.FILL
    }
    private val modeTextPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        textSize = 10.5f * scaledDensity
        isFakeBoldText = true
    }
    private val capBgPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.FILL
        color = Color.argb(215, 34, 52, 66)
    }
    private val capBorderPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        strokeWidth = 0.8f * density
        color = Color.argb(165, 118, 155, 178)
    }
    private val capTextPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.WHITE
        textSize = 10f * scaledDensity
        isFakeBoldText = true
    }
    private val labelTextPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.argb(235, 224, 236, 244)
        textSize = 10.5f * scaledDensity
    }

    private val barRect = RectF()
    private val chipRect = RectF()

    fun setHintModel(next: InGameHintModel) {
        if (model == next) return
        model = next
        requestLayout()
        postInvalidateOnAnimation()
    }

    override fun onMeasure(widthMeasureSpec: Int, heightMeasureSpec: Int) {
        val barH = (32f * density).toInt()
        val padH = 12f * density
        val itemGap = 10f * density
        val capPadH = 5.5f * density
        val innerGap = 4f * density

        var totalW = padH * 2f
        if (model.modeTag.isNotEmpty()) {
            totalW += modeTextPaint.measureText(model.modeTag) + capPadH * 2.4f + itemGap
        }
        for (item in model.hints) {
            val capW = capTextPaint.measureText(item.keyLegend) + capPadH * 2f
            val lblW = labelTextPaint.measureText(item.actionLabel)
            totalW += capW + innerGap + lblW + itemGap
        }
        val maxW = (resources.displayMetrics.widthPixels * 0.92f).toInt().coerceAtLeast((220f * density).toInt())
        val finalW = totalW.toInt().coerceIn((120f * density).toInt(), maxW)
        setMeasuredDimension(finalW, barH)
    }

    override fun onDraw(canvas: Canvas) {
        if (!model.visible || model.hints.isEmpty()) return
        val w = width.toFloat()
        val h = height.toFloat()
        val radius = h * 0.5f
        barRect.set(1f * density, 1f * density, w - 1f * density, h - 1f * density)
        canvas.drawRoundRect(barRect, radius, radius, bgPaint)
        canvas.drawRoundRect(barRect, radius, radius, borderPaint)

        val cy = h * 0.5f
        val capH = 19f * density
        val capPadH = 5.5f * density
        val innerGap = 4f * density
        val itemGap = 9f * density
        var x = 10f * density
        val rightLimit = w - 10f * density

        if (model.modeTag.isNotEmpty()) {
            val modeW = modeTextPaint.measureText(model.modeTag) + capPadH * 2.4f
            modeBgPaint.color = Color.argb(
                52,
                Color.red(model.accentArgb),
                Color.green(model.accentArgb),
                Color.blue(model.accentArgb),
            )
            modeTextPaint.color = model.accentArgb
            chipRect.set(x, cy - capH * 0.5f, x + modeW, cy + capH * 0.5f)
            canvas.drawRoundRect(chipRect, capH * 0.5f, capH * 0.5f, modeBgPaint)
            val fm = modeTextPaint.fontMetrics
            canvas.drawText(model.modeTag, x + capPadH * 1.2f, cy - (fm.ascent + fm.descent) * 0.5f, modeTextPaint)
            x += modeW + itemGap
        }

        val capFm = capTextPaint.fontMetrics
        val lblFm = labelTextPaint.fontMetrics
        for (item in model.hints) {
            val capW = capTextPaint.measureText(item.keyLegend) + capPadH * 2f
            val lblW = labelTextPaint.measureText(item.actionLabel)
            if (x + capW + innerGap + lblW > rightLimit) break

            chipRect.set(x, cy - capH * 0.5f, x + capW, cy + capH * 0.5f)
            canvas.drawRoundRect(chipRect, 5f * density, 5f * density, capBgPaint)
            canvas.drawRoundRect(chipRect, 5f * density, 5f * density, capBorderPaint)
            canvas.drawText(item.keyLegend, x + capPadH, cy - (capFm.ascent + capFm.descent) * 0.5f, capTextPaint)
            x += capW + innerGap
            canvas.drawText(item.actionLabel, x, cy - (lblFm.ascent + lblFm.descent) * 0.5f, labelTextPaint)
            x += lblW + itemGap
        }
    }
}

/**
 * Lifecycle-safe manager for [InGameHintHudView]:
 * - Accessibility Engine uses `TYPE_ACCESSIBILITY_OVERLAY` (no extra overlay permission needed).
 * - Wireless ADB / Shizuku Engine uses `TYPE_APPLICATION_OVERLAY` (checks `canDrawOverlays`).
 * - Strictly non-focusable & non-touchable (`FLAG_NOT_FOCUSABLE | FLAG_NOT_TOUCHABLE`).
 */
class InGameHintsOverlayManager(
    private val context: Context,
    private val useAccessibilityOverlay: Boolean,
) {
    private val mainHandler = Handler(Looper.getMainLooper())
    private val windowManager: WindowManager? by lazy {
        context.getSystemService(WindowManager::class.java)
    }

    private var hudView: InGameHintHudView? = null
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
        val topMarginPx = (10f * context.resources.displayMetrics.density).toInt()
        return WindowManager.LayoutParams(
            WindowManager.LayoutParams.WRAP_CONTENT,
            WindowManager.LayoutParams.WRAP_CONTENT,
            windowType,
            flags,
            PixelFormat.TRANSLUCENT,
        ).apply {
            gravity = Gravity.TOP or Gravity.CENTER_HORIZONTAL
            y = topMarginPx
            layoutInDisplayCutoutMode = WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_SHORT_EDGES
            title = "PetitPlanetInGameHints"
        }
    }

    fun update(model: InGameHintModel) {
        if (Looper.myLooper() == Looper.getMainLooper()) {
            updateOnMain(model)
        } else {
            mainHandler.post { updateOnMain(model) }
        }
    }

    fun hide() {
        update(InGameHintModel(false, "", 0xFF7BE3BC.toInt(), emptyList()))
    }

    fun destroy() {
        if (Looper.myLooper() == Looper.getMainLooper()) {
            destroyOnMain()
        } else {
            mainHandler.post { destroyOnMain() }
        }
    }

    private fun updateOnMain(model: InGameHintModel) {
        if (!model.visible || model.hints.isEmpty()) {
            hudView?.let { v ->
                v.setHintModel(model)
                v.visibility = View.GONE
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
        view.setHintModel(model)
    }

    private fun ensureAttachedOnMain(): InGameHintHudView? {
        if (attached && hudView != null) return hudView
        val wm = windowManager ?: return null
        val view = hudView ?: InGameHintHudView(context).also { hudView = it }
        val ok = runCatching {
            wm.addView(view, buildLayoutParams())
            true
        }.getOrDefault(false)
        attached = ok
        return if (ok) view else null
    }

    private fun destroyOnMain() {
        val view = hudView
        hudView = null
        if (attached && view != null) {
            runCatching { windowManager?.removeViewImmediate(view) }
        }
        attached = false
    }
}
