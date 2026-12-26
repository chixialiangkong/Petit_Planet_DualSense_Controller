package io.petitpad.poc.touch

import kotlin.math.abs

enum class TouchCase(val title: String) {
    TAP("单击"), SWIPE("滑动"), HOLD("长按"), MULTI("双点"),
}

enum class Action { DOWN, MOVE, POINTER_DOWN, POINTER_UP, UP, CANCEL, OTHER }

data class Point(val x: Float, val y: Float)
data class Sample(val id: Int, val point: Point)
data class Stroke(val from: Point, val to: Point, val start: Long, val duration: Long)

fun strokesFor(case: TouchCase): List<Stroke> = when (case) {
    TouchCase.TAP -> listOf(Stroke(Point(.26f, .25f), Point(.26f, .25f), 0, 80))
    TouchCase.SWIPE -> listOf(Stroke(Point(.26f, .25f), Point(.70f, .43f), 0, 640))
    TouchCase.HOLD -> listOf(Stroke(Point(.26f, .25f), Point(.26f, .25f), 0, 850))
    TouchCase.MULTI -> listOf(
        Stroke(Point(.26f, .25f), Point(.70f, .43f), 0, 1180),
        Stroke(Point(.74f, .75f), Point(.30f, .57f), 230, 620),
    )
}

class TouchTrace {
    private val transitions = mutableListOf<Action>()
    private val overlapStart = mutableMapOf<Int, Point>()
    private val overlapMoves = mutableSetOf<Int>()
    private var firstId: Int? = null
    private var secondId: Int? = null
    private var survivingId: Int? = null
    private var survivorReleasePoint: Point? = null
    private var survivorMoved = false
    private var down: Point? = null
    private var up: Point? = null
    private var terminalId: Int? = null
    private var startTime = 0L
    private var duration = 0L
    private var maxPointers = 0

    fun record(action: Action, changedId: Int, samples: List<Sample>, time: Long) {
        if (action != Action.MOVE) transitions += action
        maxPointers = maxOf(maxPointers, samples.size)
        val changed = samples.firstOrNull { it.id == changedId }
        when (action) {
            Action.DOWN -> {
                startTime = time
                firstId = changedId
                down = changed?.point
            }
            Action.POINTER_DOWN -> {
                secondId = changedId
                samples.forEach { overlapStart[it.id] = it.point }
            }
            Action.MOVE -> {
                if (samples.size == 2 && survivingId == null) {
                    samples.forEach {
                        if (moved(overlapStart[it.id], it.point)) overlapMoves += it.id
                    }
                }
                if (samples.size == 1 && samples[0].id == survivingId &&
                    moved(survivorReleasePoint, samples[0].point)) survivorMoved = true
            }
            Action.POINTER_UP -> {
                samples.singleOrNull { it.id != changedId }?.let {
                    survivingId = it.id
                    survivorReleasePoint = it.point
                }
            }
            Action.UP -> {
                duration = time - startTime
                terminalId = changedId
                up = changed?.point
            }
            else -> Unit
        }
    }

    fun describe(): String = "序列 ${transitions.joinToString(" → ").ifEmpty { "无" }} / " +
        "最大触点 $maxPointers / 同时移动 ${overlapMoves.size} 点 / " +
        "抬起一指后另一指${if (survivorMoved) "继续移动" else "无移动记录"} / $duration ms"

    fun matches(case: TouchCase): Boolean {
        val start = down ?: return false
        val end = up ?: return false
        val expected = strokesFor(case).first()
        if (firstId != terminalId || !near(start, expected.from) || !near(end, expected.to)) return false
        if (case == TouchCase.MULTI) {
            return transitions == listOf(Action.DOWN, Action.POINTER_DOWN, Action.POINTER_UP, Action.UP) &&
                maxPointers == 2 && firstId != secondId && secondId != null &&
                survivingId == firstId && overlapMoves.containsAll(listOfNotNull(firstId, secondId)) && survivorMoved
        }
        if (transitions != listOf(Action.DOWN, Action.UP) || maxPointers != 1) return false
        return when (case) {
            TouchCase.TAP -> duration in 1..350
            TouchCase.HOLD -> duration >= 650
            TouchCase.SWIPE -> duration >= 400 && moved(start, end)
            TouchCase.MULTI -> false
        }
    }

    private fun near(a: Point, b: Point) = abs(a.x - b.x) < .07f && abs(a.y - b.y) < .07f
    private fun moved(start: Point?, end: Point) =
        start != null && (abs(start.x - end.x) > .045f || abs(start.y - end.y) > .045f)
}
