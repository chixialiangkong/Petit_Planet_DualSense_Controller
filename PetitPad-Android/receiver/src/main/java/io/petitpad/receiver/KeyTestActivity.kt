package io.petitpad.receiver

import android.os.Bundle
import android.os.SystemClock
import android.util.Log
import android.view.KeyEvent
import android.widget.TextView

class KeyTestActivity : TargetActivity() {
    private val held = linkedMapOf<Int, Long>()
    private val history = ArrayDeque<String>()
    private lateinit var output: TextView
    private var modifiers = 0
    private val refresh = object : Runnable {
        override fun run() {
            val now = SystemClock.uptimeMillis()
            val active = held.entries.joinToString { "${label(it.key)} ${now-it.value}ms" }
            output.text = "键盘事件   ·   ${listOfNotNull(
                "Shift".takeIf { modifiers and KeyEvent.META_SHIFT_ON != 0 },
                "Ctrl".takeIf { modifiers and KeyEvent.META_CTRL_ON != 0 },
                "Alt".takeIf { modifiers and KeyEvent.META_ALT_ON != 0 }
            ).joinToString("+").ifEmpty { "无修饰键" }}\n" +
                "按住  ${active.ifEmpty { "无" }}\n\n" + history.joinToString("\n")
            output.postDelayed(this, 90)
        }
    }

    override fun onCreate(state: Bundle?) {
        super.onCreate(state)
        output = TextView(this).apply {
            setBackgroundColor(0xff10222d.toInt())
            setTextColor(0xffb9fadc.toInt())
            textSize = 15f
            setPadding(28, 32, 28, 24)
            keepScreenOn = true
        }
        setContentView(output)
        if (resources.configuration.orientation == android.content.res.Configuration.ORIENTATION_LANDSCAPE) {
            window.insetsController?.hide(android.view.WindowInsets.Type.systemBars())
        }
    }

    override fun dispatchTouchEvent(event: android.view.MotionEvent): Boolean {
        val points = (0 until event.pointerCount).joinToString(" ") {
            "#$it(" + event.getRawX(it).toInt() + "," + event.getRawY(it).toInt() + ")"
        }
        Log.i("PadMixed", android.view.MotionEvent.actionToString(event.action) + " " + points)
        return true
    }

    private fun label(code: Int) = KeyEvent.keyCodeToString(code).removePrefix("KEYCODE_")

    override fun dispatchKeyEvent(event: KeyEvent): Boolean {
        if (event.keyCode == KeyEvent.KEYCODE_BACK || !event.isFromSource(android.view.InputDevice.SOURCE_KEYBOARD))
            return super.dispatchKeyEvent(event)
        val down = event.action == KeyEvent.ACTION_DOWN
        if (down) held[event.keyCode] = event.downTime else held.remove(event.keyCode)
        modifiers = event.metaState
        val line = "${event.eventTime} ${if (down) "DOWN" else "UP"} ${label(event.keyCode)} " +
            "+${event.eventTime-event.downTime}ms ×${event.repeatCount} meta=$modifiers"
        Log.i("PadReceiver", "$line dt=${event.downTime} src=${event.source} dev=${event.deviceId} held=${held.keys}")
        history.addFirst(line)
        if (history.size > 28) history.removeLast()
        return true
    }

    override fun onResume() { super.onResume(); refresh.run() }
    override fun onPause() {
        output.removeCallbacks(refresh)
        held.clear()
        modifiers = 0
        super.onPause()
    }
}
