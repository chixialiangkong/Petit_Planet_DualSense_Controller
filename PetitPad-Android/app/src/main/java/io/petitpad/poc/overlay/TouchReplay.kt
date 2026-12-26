package io.petitpad.poc.overlay

import android.os.Handler
import android.os.Looper
import android.os.SystemClock

/**
 * Diagnostic mode for dispatchers with a single active touch stream. Record only
 * button transitions in our windows and play one complete gesture after release.
 */
internal class TouchReplay(private val emit: (Int, Boolean, Boolean) -> Unit, private val stop: () -> Unit) {
    private data class Change(val time: Long, val key: Int, val down: Boolean)
    private val handler = Handler(Looper.getMainLooper())
    private val changes = mutableListOf<Change>()
    private val pressed = mutableSetOf<Int>()
    private var playing = false

    fun button(code: Int, down: Boolean) {
        if (playing || changes.size >= 128) return stop()
        if (down) {
            if (!pressed.add(code)) return
            if (pressed.size == 1) handler.postDelayed({ stop() }, 10000)
        } else if (!pressed.remove(code)) return
        changes += Change(SystemClock.uptimeMillis(), code, down)
        if (pressed.isEmpty()) {
            handler.removeCallbacksAndMessages(null)
            play()
        }
    }

    fun demo() {
        if (playing || pressed.isNotEmpty()) return
        changes += listOf(Change(0,51,true), Change(160,62,true), Change(320,29,true),
            Change(870,29,false), Change(890,51,false), Change(1040,62,false))
        play()
    }

    private fun play() {
        playing = true
        val start = changes.first().time
        val origin = SystemClock.uptimeMillis() + 60
        val end = changes.last().time
        var index = 0
        val active = mutableSetOf<Int>()
        val tick = object : Runnable {
            override fun run() {
                val position = start + SystemClock.uptimeMillis() - origin
                while (index < changes.size && changes[index].time <= position) {
                    val change = changes[index++]
                    if (change.down) active.add(change.key) else active.remove(change.key)
                    emit(change.key, change.down, false)
                }
                if (index >= changes.size) {
                    playing = false
                    changes.clear()
                } else {
                    active.firstOrNull { it in listOf(51,29,47,32) }?.let { emit(it,true,true) }
                    handler.postDelayed(this, (end-position).coerceIn(8,32))
                }
            }
        }
        handler.postAtTime(tick,origin)
    }

    fun close() {
        handler.removeCallbacksAndMessages(null)
        changes.clear()
        pressed.clear()
        playing = false
    }
}
