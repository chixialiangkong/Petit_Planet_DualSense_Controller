package io.petitpad.receiver

import android.os.Bundle
import android.util.Log
import android.view.MotionEvent
import android.widget.TextView

class TouchTestActivity : TargetActivity() {
    private val live get() = intent.getBooleanExtra("live",false)
    private lateinit var output: TextView
    private val history = ArrayDeque<String>()

    override fun onCreate(state: Bundle?) {
        super.onCreate(state)
        output = TextView(this).apply {
            setBackgroundColor(0xff10222d.toInt())
            setTextColor(0xffb9fadc.toInt())
            textSize = 15f
            setPadding(24, 36, 24, 24)
            keepScreenOn = true
            text = if (live) "实时触控   ·   等待按键" else "触控靶场   ·   松开全部按键后回放\n按「双点」查看示例，回放期间请勿触屏。"
        }
        setContentView(output)
    }

    override fun dispatchTouchEvent(e: MotionEvent): Boolean {
        val points = (0 until e.pointerCount).joinToString(" ") {
            "#${e.getPointerId(it)}(${e.getRawX(it).toInt()},${e.getRawY(it).toInt()})"
        }
        val active = when (e.actionMasked) {
            MotionEvent.ACTION_CANCEL, MotionEvent.ACTION_UP -> 0
            MotionEvent.ACTION_POINTER_UP -> e.pointerCount-1
            else -> e.pointerCount
        }
        val line = "${MotionEvent.actionToString(e.action)} n=${e.pointerCount} $points"
        Log.i("PadTouch", "$line active=$active dt=${e.downTime} t=${e.eventTime}")
        history.addFirst(line)
        if (history.size > 25) history.removeLast()
        output.text = "${if (live) "实时触控" else "松手后回放"}   ·   当前 $active 点\n\n" + history.joinToString("\n")
        return true
    }
}
