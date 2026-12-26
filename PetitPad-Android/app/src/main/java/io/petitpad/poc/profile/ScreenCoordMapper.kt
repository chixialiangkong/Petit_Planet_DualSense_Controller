package io.petitpad.poc.profile

import kotlin.math.abs
import kotlin.math.roundToInt

enum class UiAnchor {
    TOP_LEFT,
    TOP_CENTER,
    TOP_RIGHT,
    CENTER_LEFT,
    CENTER,
    CENTER_RIGHT,
    BOTTOM_LEFT,
    BOTTOM_CENTER,
    BOTTOM_RIGHT,
}

enum class ScaleStrategy {
    HEIGHT_DRIVEN,
    SHORT_EDGE,
    UNIFORM_FIT,
    NORMALIZED_STRETCH,
}

enum class ScreenLayoutProfile(val title: String) {
    STANDARD_PHONE("标准手机"),
    FULLSCREEN_PHONE("全面屏手机"),
    ULTRAWIDE_PHONE("超长屏手机"),
    TABLET("平板 / 折叠屏"),
    CUSTOM("自定义布局"),
}

data class AnchoredPoint(
    val anchor: UiAnchor,
    val offsetX: Float,
    val offsetY: Float,
    val strategy: ScaleStrategy = ScaleStrategy.HEIGHT_DRIVEN,
    val calibrationDx: Float = 0f,
    val calibrationDy: Float = 0f,
)

data class ContentRect(
    val left: Float,
    val top: Float,
    val width: Float,
    val height: Float,
    val rotation: Int = 0,
) {
    init {
        require(width > 0f && height > 0f) { "ContentRect width and height must be positive" }
    }

    val right: Float get() = left + width
    val bottom: Float get() = top + height
    val aspectRatio: Float get() = width / height
}

data class NormalizedPoint(val u: Float, val v: Float)
data class ScreenPoint(val x: Float, val y: Float)

/**
 * Multi-strategy coordinate adapter combining:
 * 1) Normalized game-content-region mapping: u = (x - left) / width, v = (y - top) / height
 * 2) UI Anchor + Height-driven / Short-edge / Uniform-fit scaling (reference 2400x1080 landscape)
 * 3) Phone (16:9..21:9) & Tablet (16:10, 4:3, 3:2) automatic layout classification
 * 4) Safe-area clamping so touch trajectories never escape the valid game region
 */
object ScreenCoordMapper {
    const val DEFAULT_REF_WIDTH = 2400f
    const val DEFAULT_REF_HEIGHT = 1080f

    fun toNormalized(x: Float, y: Float, rect: ContentRect): NormalizedPoint {
        val u = ((x - rect.left) / rect.width).coerceIn(0f, 1f)
        val v = ((y - rect.top) / rect.height).coerceIn(0f, 1f)
        return NormalizedPoint(u, v)
    }

    fun toScreen(u: Float, v: Float, rect: ContentRect): ScreenPoint {
        val cu = u.coerceIn(0f, 1f)
        val cv = v.coerceIn(0f, 1f)
        return ScreenPoint(
            x = rect.left + cu * rect.width,
            y = rect.top + cv * rect.height,
        )
    }

    fun detectLayoutProfile(rect: ContentRect): ScreenLayoutProfile {
        val ratio = maxOf(rect.width, rect.height) / minOf(rect.width, rect.height).coerceAtLeast(1f)
        return when {
            ratio <= 1.66f -> ScreenLayoutProfile.TABLET // 4:3 (1.33), 3:2 (1.50), 16:10 (1.60)
            ratio <= 1.85f -> ScreenLayoutProfile.STANDARD_PHONE // 16:9 (1.78)
            ratio <= 2.25f -> ScreenLayoutProfile.FULLSCREEN_PHONE // 18:9 .. 20:9
            else -> ScreenLayoutProfile.ULTRAWIDE_PHONE // 20.5:9, 21:9+
        }
    }

    fun formatAspectRatio(width: Int, height: Int): String {
        val longSide = maxOf(width, height).coerceAtLeast(1)
        val shortSide = minOf(width, height).coerceAtLeast(1)
        val r = longSide.toFloat() / shortSide.toFloat()
        return when {
            abs(r - 4f / 3f) < 0.04f -> "4:3"
            abs(r - 3f / 2f) < 0.04f -> "3:2"
            abs(r - 16f / 10f) < 0.04f -> "16:10"
            abs(r - 16f / 9f) < 0.04f -> "16:9"
            abs(r - 18f / 9f) < 0.04f -> "18:9"
            abs(r - 18.5f / 9f) < 0.04f -> "18.5:9"
            abs(r - 19f / 9f) < 0.04f -> "19:9"
            abs(r - 19.5f / 9f) < 0.04f -> "19.5:9"
            abs(r - 20f / 9f) < 0.04f -> "20:9"
            abs(r - 20.5f / 9f) < 0.04f -> "20.5:9"
            abs(r - 21f / 9f) < 0.05f -> "21:9"
            else -> "${(r * 9f * 10f).roundToInt() / 10f}:9"
        }
    }

    /**
     * Resolves an anchor-relative UI coordinate into actual screen pixels inside [rect].
     * Offsets are expressed in reference-resolution pixels (default 2400x1080 landscape):
     * - LEFT anchors: positive offsetX moves right from gameLeft
     * - RIGHT anchors: positive offsetX moves left from gameRight
     * - TOP anchors: positive offsetY moves down from gameTop
     * - BOTTOM anchors: positive offsetY moves up from gameBottom
     * - CENTER anchors: signed offset from center
     */
    fun resolveAnchored(
        point: AnchoredPoint,
        rect: ContentRect,
        refWidth: Float = DEFAULT_REF_WIDTH,
        refHeight: Float = DEFAULT_REF_HEIGHT,
        safeMarginPx: Float = 4f,
    ): ScreenPoint {
        val scale = when (point.strategy) {
            ScaleStrategy.HEIGHT_DRIVEN -> rect.height / refHeight
            ScaleStrategy.SHORT_EDGE -> minOf(rect.width, rect.height) / minOf(refWidth, refHeight)
            ScaleStrategy.UNIFORM_FIT -> minOf(rect.width / refWidth, rect.height / refHeight)
            ScaleStrategy.NORMALIZED_STRETCH -> 1f
        }
        val rawX = if (point.strategy == ScaleStrategy.NORMALIZED_STRETCH) {
            rect.left + point.offsetX * rect.width
        } else {
            when (point.anchor) {
                UiAnchor.TOP_LEFT, UiAnchor.CENTER_LEFT, UiAnchor.BOTTOM_LEFT ->
                    rect.left + point.offsetX * scale
                UiAnchor.TOP_RIGHT, UiAnchor.CENTER_RIGHT, UiAnchor.BOTTOM_RIGHT ->
                    rect.right - point.offsetX * scale
                UiAnchor.TOP_CENTER, UiAnchor.CENTER, UiAnchor.BOTTOM_CENTER ->
                    rect.left + rect.width * 0.5f + point.offsetX * scale
            }
        }
        val rawY = if (point.strategy == ScaleStrategy.NORMALIZED_STRETCH) {
            rect.top + point.offsetY * rect.height
        } else {
            when (point.anchor) {
                UiAnchor.TOP_LEFT, UiAnchor.TOP_CENTER, UiAnchor.TOP_RIGHT ->
                    rect.top + point.offsetY * scale
                UiAnchor.BOTTOM_LEFT, UiAnchor.BOTTOM_CENTER, UiAnchor.BOTTOM_RIGHT ->
                    rect.bottom - point.offsetY * scale
                UiAnchor.CENTER_LEFT, UiAnchor.CENTER, UiAnchor.CENTER_RIGHT ->
                    rect.top + rect.height * 0.5f + point.offsetY * scale
            }
        }
        val marginX = safeMarginPx.coerceAtMost(rect.width * 0.1f)
        val marginY = safeMarginPx.coerceAtMost(rect.height * 0.1f)
        return ScreenPoint(
            x = (rawX + point.calibrationDx * scale).coerceIn(rect.left + marginX, rect.right - marginX),
            y = (rawY + point.calibrationDy * scale).coerceIn(rect.top + marginY, rect.bottom - marginY),
        )
    }

    /**
     * Computes an adaptive edge clearance margin so simulated touch DOWN/MOVE strokes
     * stay clear of Android's left/right system edge-back gesture zones.
     */
    fun systemGestureEdgeMarginPx(rect: ContentRect): Float =
        (minOf(rect.width, rect.height) * 0.018f).coerceIn(12f, 32f)

    /**
     * Clamps a virtual joystick center so the ENTIRE circular radius stays safely inside [rect]
     * without hitting Android's left/bottom system gesture edge zones on any aspect ratio.
     */
    fun stickCenter(
        u: Float, v: Float, radiusFraction: Float, rect: ContentRect, anchor: AnchoredPoint?,
    ): ScreenPoint {
        val raw = anchor?.let { resolveAnchored(it, rect) } ?: toScreen(u, v, rect)
        return clampStickCenterForRadius(raw, circularStickRadiusPx(rect, radiusFraction), rect)
    }

    fun clampStickCenterForRadius(
        center: ScreenPoint,
        radiusPx: Float,
        rect: ContentRect,
        edgeMarginPx: Float = systemGestureEdgeMarginPx(rect),
    ): ScreenPoint {
        val maxMarginX = (rect.width * 0.45f).coerceAtLeast(1f)
        val maxMarginY = (rect.height * 0.45f).coerceAtLeast(1f)
        val padX = (radiusPx + edgeMarginPx).coerceAtMost(maxMarginX)
        val padY = (radiusPx + edgeMarginPx).coerceAtMost(maxMarginY)
        return ScreenPoint(
            x = center.x.coerceIn(rect.left + padX, rect.right - padX),
            y = center.y.coerceIn(rect.top + padY, rect.bottom - padY),
        )
    }

    /**
     * Aspect-ratio-aware HUD point resolver:
     * For screens close to the 20:9 reference aspect, matches normalized [toScreen] accurately;
     * for significantly wider (21:9+) or squarer (4:3 / 16:10 / foldable) displays, preserves
     * corner/edge pixel distances via height-driven scaling near left/right HUD clusters so
     * touch buttons stay aligned with game UI across phones and tablets.
     */
    fun resolveAdaptiveHudPoint(
        u: Float,
        v: Float,
        rect: ContentRect,
        refWidth: Float = DEFAULT_REF_WIDTH,
        refHeight: Float = DEFAULT_REF_HEIGHT,
    ): ScreenPoint {
        val cu = u.coerceIn(0f, 1f)
        val cv = v.coerceIn(0f, 1f)
        val refAspect = refWidth / refHeight
        val curAspect = rect.width / rect.height
        val margin = systemGestureEdgeMarginPx(rect)
        if (abs(curAspect - refAspect) < 0.08f) {
            val direct = toScreen(cu, cv, rect)
            return ScreenPoint(
                x = direct.x.coerceIn(rect.left + margin, rect.right - margin),
                y = direct.y.coerceIn(rect.top + margin, rect.bottom - margin),
            )
        }
        val scaleY = rect.height / refHeight
        val adaptiveX = when {
            cu <= 0.30f -> rect.left + (cu * refWidth) * scaleY
            cu >= 0.70f -> rect.right - ((1f - cu) * refWidth) * scaleY
            else -> rect.left + cu * rect.width
        }
        val adaptiveY = rect.top + cv * rect.height
        return ScreenPoint(
            x = adaptiveX.coerceIn(rect.left + margin, rect.right - margin),
            y = adaptiveY.coerceIn(rect.top + margin, rect.bottom - margin),
        )
    }

    /**
     * Computes circular joystick radius in pixels so the stick always stays circular
     * across 21:9 phones, 16:9 phones, 16:10 tablets, 4:3 tablets, and foldables.
     */
    fun circularStickRadiusPx(rect: ContentRect, radiusFraction: Float): Float =
        (minOf(rect.width, rect.height) * radiusFraction.coerceIn(0.04f, 0.30f)).coerceAtLeast(24f)

    /**
     * Computes dynamic right-stick camera safe swipe box keeping strictly clear of HUD edges,
     * notches, bottom-left virtual joystick cluster, and bottom-right action button cluster
     * (`tool_wheel`, `stow_tool`, `sprint`, `interact`, `use_tool`) while keeping a wide
     * unobstructed viewport runway for smooth 360-degree camera turns.
     */
    fun cameraSafeBounds(rect: ContentRect): ContentRect {
        val layout = detectLayoutProfile(rect)
        val leftFrac = when (layout) {
            ScreenLayoutProfile.TABLET -> 0.38f
            ScreenLayoutProfile.ULTRAWIDE_PHONE -> 0.34f
            else -> 0.35f
        }
        val rightFrac = when (layout) {
            ScreenLayoutProfile.ULTRAWIDE_PHONE -> 0.71f
            ScreenLayoutProfile.TABLET -> 0.72f
            else -> 0.71f
        }
        val topFrac = 0.16f
        val bottomFrac = 0.51f
        val l = rect.left + rect.width * leftFrac
        val t = rect.top + rect.height * topFrac
        val w = (rect.width * (rightFrac - leftFrac)).coerceAtLeast(40f)
        val h = (rect.height * (bottomFrac - topFrac)).coerceAtLeast(40f)
        return ContentRect(l, t, w, h, rect.rotation)
    }

    /**
     * Ensures a newly anchored contact (such as right-stick camera start/recenter) does not land
     * directly on top of another active pointer (e.g., a user-calibrated action button inside the
     * viewport). Returns [candidate] unchanged whenever clearance is already satisfied.
     */
    fun avoidActiveContacts(
        candidate: ScreenPoint,
        bounds: ContentRect,
        activePoints: List<ScreenPoint>,
        minDistancePx: Float,
    ): ScreenPoint {
        if (activePoints.isEmpty() || minDistancePx <= 0f) return candidate
        val minDistSq = minDistancePx * minDistancePx
        fun minSqDistance(x: Float, y: Float): Float {
            var best = Float.MAX_VALUE
            for (pt in activePoints) {
                val dx = x - pt.x
                val dy = y - pt.y
                val dSq = dx * dx + dy * dy
                if (dSq < best) best = dSq
            }
            return best
        }
        if (minSqDistance(candidate.x, candidate.y) >= minDistSq) return candidate

        val marginX = (bounds.width * 0.08f).coerceAtLeast(8f).coerceAtMost(bounds.width * 0.35f)
        val marginY = (bounds.height * 0.08f).coerceAtLeast(8f).coerceAtMost(bounds.height * 0.35f)
        val minX = bounds.left + marginX
        val maxX = bounds.right - marginX
        val minY = bounds.top + marginY
        val maxY = bounds.bottom - marginY
        val step = minDistancePx * 1.15f
        val candidates = arrayOf(
            ScreenPoint(candidate.x, (candidate.y - step).coerceIn(minY, maxY)),
            ScreenPoint((candidate.x - step).coerceIn(minX, maxX), candidate.y),
            ScreenPoint(candidate.x, (candidate.y + step).coerceIn(minY, maxY)),
            ScreenPoint((candidate.x + step).coerceIn(minX, maxX), candidate.y),
            ScreenPoint((candidate.x - step).coerceIn(minX, maxX), (candidate.y - step).coerceIn(minY, maxY)),
            ScreenPoint((candidate.x + step).coerceIn(minX, maxX), (candidate.y - step).coerceIn(minY, maxY)),
            ScreenPoint((candidate.x - step).coerceIn(minX, maxX), (candidate.y + step).coerceIn(minY, maxY)),
            ScreenPoint((candidate.x + step).coerceIn(minX, maxX), (candidate.y + step).coerceIn(minY, maxY)),
            ScreenPoint(bounds.left + bounds.width * 0.5f, bounds.top + bounds.height * 0.5f),
            ScreenPoint(minX, minY),
            ScreenPoint(maxX, minY),
        )
        var best = candidate
        var bestDistSq = minSqDistance(candidate.x, candidate.y)
        for (option in candidates) {
            val dSq = minSqDistance(option.x, option.y)
            if (dSq > bestDistSq) {
                bestDistSq = dSq
                best = option
                if (dSq >= minDistSq) break
            }
        }
        return best
    }

    /**
     * Computes actual game content rect given display dimensions, WindowInsets / cutout bars,
     * and an optional fixed letterbox aspect ratio (e.g. 16f/9f if the game draws black bars).
     */
    fun computeContentRect(
        displayWidth: Int,
        displayHeight: Int,
        insetLeft: Int = 0,
        insetTop: Int = 0,
        insetRight: Int = 0,
        insetBottom: Int = 0,
        rotation: Int = 0,
        letterboxAspectRatio: Float? = null,
    ): ContentRect {
        val safeLeft = insetLeft.coerceAtLeast(0).toFloat()
        val safeTop = insetTop.coerceAtLeast(0).toFloat()
        val safeWidth = (displayWidth - insetLeft - insetRight).coerceAtLeast(1).toFloat()
        val safeHeight = (displayHeight - insetTop - insetBottom).coerceAtLeast(1).toFloat()

        if (letterboxAspectRatio == null || letterboxAspectRatio <= 0f) {
            return ContentRect(safeLeft, safeTop, safeWidth, safeHeight, rotation)
        }

        val currentAspect = safeWidth / safeHeight
        if (abs(currentAspect - letterboxAspectRatio) < 0.01f) {
            return ContentRect(safeLeft, safeTop, safeWidth, safeHeight, rotation)
        }

        return if (currentAspect > letterboxAspectRatio) {
            val targetW = safeHeight * letterboxAspectRatio
            val barX = (safeWidth - targetW) / 2f
            ContentRect(safeLeft + barX, safeTop, targetW, safeHeight, rotation)
        } else {
            val targetH = safeWidth / letterboxAspectRatio
            val barY = (safeHeight - targetH) / 2f
            ContentRect(safeLeft, safeTop + barY, safeWidth, targetH, rotation)
        }
    }
}

/**
 * Anchor-driven default layout points for Petit Planet (2400x1080 landscape reference).
 * Ensures left-bottom joystick stays anchored to bottom-left, action buttons to bottom-right,
 * bag/menu/map to top corners across phones (16:9..21:9) and tablets (16:10, 4:3, 3:2).
 */
object PlanetAnchorLayout {
    val LEFT_STICK = AnchoredPoint(UiAnchor.BOTTOM_LEFT, offsetX = 360f, offsetY = 270f)
    val USE_TOOL = AnchoredPoint(UiAnchor.BOTTOM_RIGHT, offsetX = 275f, offsetY = 300f)
    val INTERACT = AnchoredPoint(UiAnchor.BOTTOM_RIGHT, offsetX = 370f, offsetY = 470f)
    val SPRINT = AnchoredPoint(UiAnchor.BOTTOM_RIGHT, offsetX = 508f, offsetY = 196f)
    val TOOL_WHEEL = AnchoredPoint(UiAnchor.BOTTOM_RIGHT, offsetX = 588f, offsetY = 360f)
    val BAG = AnchoredPoint(UiAnchor.TOP_RIGHT, offsetX = 120f, offsetY = 78f)
    val MAP = AnchoredPoint(UiAnchor.TOP_RIGHT, offsetX = 216f, offsetY = 178f)
    val CAMERA_BTN = AnchoredPoint(UiAnchor.TOP_RIGHT, offsetX = 348f, offsetY = 78f)
    val TASK_BUILD = AnchoredPoint(UiAnchor.TOP_LEFT, offsetX = 165f, offsetY = 204f)
    val TOP_LEFT_MENU = AnchoredPoint(UiAnchor.TOP_LEFT, offsetX = 127f, offsetY = 69f)
}
