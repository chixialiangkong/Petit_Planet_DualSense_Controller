package io.petitpad.poc.mapping

import io.petitpad.poc.profile.ContentRect
import kotlin.math.abs
import kotlin.math.hypot
import kotlin.math.min
import kotlin.math.pow

sealed interface MenuCursorAction {
    data object None : MenuCursorAction
    data class MoveCursor(val x: Float, val y: Float) : MenuCursorAction
    data class Tap(val x: Float, val y: Float) : MenuCursorAction
    data class Swipe(
        val fromX: Float,
        val fromY: Float,
        val toX: Float,
        val toY: Float,
        val waypoints: List<Point2F> = emptyList(),
    ) : MenuCursorAction
    data object ExitCursorMode : MenuCursorAction
}

/**
 * Pure Kotlin virtual cursor state machine for game menus (bag, map, game phone, dialogs):
 * - R3 toggles cursor mode on/off (caller releases gameplay stick/camera contacts on entry).
 * - Left stick uses a non-linear precision curve (`mag^1.65`) for pixel-accurate targeting of
 *   small menu icons at low deflection while maintaining fast traversal at full tilt.
 * - A/SOUTH clicks at current cursor position; B/EAST exits cursor mode cleanly.
 * - Right stick emits multi-point ease-out list swipes scaled by deflection magnitude so mobile
 *   ScrollRect / RecyclerView lists scroll accurately without uncontrollable fling overshoot.
 */
class MenuCursorController(
    private val deadZone: Float = 0.15f,
    private val speedPxPerSec: Float = 1220f,
    private val precisionCurve: Float = 1.65f,
    private val swipeCooldownMs: Long = 200L,
) {
    var active: Boolean = false
        private set
    var cursorX: Float = 0f
        private set
    var cursorY: Float = 0f
        private set

    private var lastTickMs: Long = -1L
    private var lastSwipeMs: Long = -1000L
    private var bounds: ContentRect = ContentRect(0f, 0f, 2400f, 1080f)

    fun updateBounds(rect: ContentRect) {
        bounds = rect
        if (!active) {
            cursorX = rect.left + rect.width * 0.5f
            cursorY = rect.top + rect.height * 0.5f
        } else {
            clampCursor()
        }
    }

    fun toggle(rect: ContentRect, nowMs: Long): Boolean {
        bounds = rect
        active = !active
        lastTickMs = nowMs
        if (active) {
            cursorX = rect.left + rect.width * 0.5f
            cursorY = rect.top + rect.height * 0.5f
        }
        return active
    }

    fun reset() {
        active = false
        lastTickMs = -1L
        lastSwipeMs = -1000L
    }

    fun stepLeftStick(rawX: Float, rawY: Float, nowMs: Long): MenuCursorAction {
        if (!active) return MenuCursorAction.None
        val x = if (rawX.isFinite()) rawX.coerceIn(-1f, 1f) else 0f
        val y = if (rawY.isFinite()) rawY.coerceIn(-1f, 1f) else 0f
        val r = hypot(x, y)
        if (r <= deadZone) {
            lastTickMs = nowMs
            return MenuCursorAction.None
        }
        val dtMs = if (lastTickMs < 0L) 16L else (nowMs - lastTickMs).coerceIn(1L, 33L)
        lastTickMs = nowMs
        val linearMag = min(1f, (r - deadZone) / (1f - deadZone))
        // Non-linear precision curve: fine pixel control near center, fast movement near edge
        val curvedMag = linearMag.pow(precisionCurve)
        val scale = bounds.height / 1080f
        val step = speedPxPerSec * scale * (dtMs / 1000f) * curvedMag
        cursorX += (x / r) * step
        cursorY += (y / r) * step
        clampCursor()
        return MenuCursorAction.MoveCursor(cursorX, cursorY)
    }

    fun stepRightStickSwipe(rawX: Float, rawY: Float, nowMs: Long): MenuCursorAction {
        if (!active) return MenuCursorAction.None
        if (nowMs - lastSwipeMs < swipeCooldownMs) return MenuCursorAction.None
        val x = if (rawX.isFinite()) rawX.coerceIn(-1f, 1f) else 0f
        val y = if (rawY.isFinite()) rawY.coerceIn(-1f, 1f) else 0f
        val mag = hypot(x, y).coerceIn(0f, 1f)
        if (mag < 0.45f) return MenuCursorAction.None

        lastSwipeMs = nowMs
        // Scale swipe travel proportionally to stick deflection (gentle push = fine scroll, full = larger scroll)
        val travelFraction = 0.10f + ((mag - 0.45f) / 0.55f).coerceIn(0f, 1f) * 0.12f
        val dist = minOf(bounds.width, bounds.height) * travelFraction
        val dx: Float
        val dy: Float
        if (abs(x) >= abs(y)) {
            dx = if (x > 0f) -dist else dist
            dy = 0f
        } else {
            dx = 0f
            dy = if (y > 0f) -dist else dist
        }

        val edgePad = (minOf(bounds.width, bounds.height) * 0.025f).coerceIn(16f, 36f)
        val startX = cursorX.coerceIn(bounds.left + edgePad, bounds.right - edgePad)
        val startY = cursorY.coerceIn(bounds.top + edgePad, bounds.bottom - edgePad)
        val endX = (startX + dx).coerceIn(bounds.left + edgePad, bounds.right - edgePad)
        val endY = (startY + dy).coerceIn(bounds.top + edgePad, bounds.bottom - edgePad)

        // Generate cubic ease-out waypoints (5 intermediate + settled final point) to avoid wild fling overshoot
        val steps = 5
        val waypoints = ArrayList<Point2F>(steps + 1)
        for (i in 1..steps) {
            val t = i.toFloat() / steps
            val eased = 1f - (1f - t).pow(3)
            waypoints.add(
                Point2F(
                    x = startX + (endX - startX) * eased,
                    y = startY + (endY - startY) * eased,
                ),
            )
        }
        // Stationary settle point at end reduces residual velocity so ScrollRect stops cleanly
        waypoints.add(Point2F(endX, endY))
        return MenuCursorAction.Swipe(startX, startY, endX, endY, waypoints)
    }

    fun onConfirmPressed(): MenuCursorAction {
        if (!active) return MenuCursorAction.None
        return MenuCursorAction.Tap(cursorX, cursorY)
    }

    fun onCancelPressed(): MenuCursorAction {
        if (!active) return MenuCursorAction.None
        active = false
        return MenuCursorAction.ExitCursorMode
    }

    private fun clampCursor() {
        val margin = (minOf(bounds.width, bounds.height) * 0.015f).coerceIn(10f, 24f)
        cursorX = cursorX.coerceIn(bounds.left + margin, bounds.right - margin)
        cursorY = cursorY.coerceIn(bounds.top + margin, bounds.bottom - margin)
    }
}
