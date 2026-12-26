package io.petitpad.poc.overlay

import android.content.Context
import android.graphics.Canvas
import android.graphics.Paint
import android.view.MotionEvent
import android.view.View
import kotlin.math.hypot

/** Isolated joystick window. No global touch listener or screen-sized touch surface. */
internal class JoystickOverlay(context: Context, private val deadZone: Float,
                               private val emit: (Float,Float,Boolean)->Unit) : View(context) {
    private val paint = Paint(Paint.ANTI_ALIAS_FLAG)
    private var xAxis=0f
    private var yAxis=0f
    private var active=false
    private val update=object : Runnable {
        override fun run() {
            if (active && isAttachedToWindow) {
                emit(xAxis,yAxis,true)
                postDelayed(this,48)
            }
        }
    }

    override fun onTouchEvent(event: MotionEvent): Boolean {
        when (event.actionMasked) {
            MotionEvent.ACTION_DOWN, MotionEvent.ACTION_MOVE -> {
                val radius=width*.36f
                val x=(event.x-width*.5f)/radius
                val y=(event.y-height*.5f)/radius
                val scale=hypot(x,y).coerceAtLeast(1f)
                xAxis=x/scale
                yAxis=y/scale
                active=true
                removeCallbacks(update)
                update.run()
            }
            MotionEvent.ACTION_UP, MotionEvent.ACTION_CANCEL -> {
                active=false
                xAxis=0f
                yAxis=0f
                removeCallbacks(update)
                emit(0f,0f,false)
            }
        }
        invalidate()
        return true
    }

    override fun onDetachedFromWindow() {
        removeCallbacks(update)
        super.onDetachedFromWindow()
    }

    override fun onDraw(canvas: Canvas) {
        val r = width*.5f
        paint.color=0xbf243c4d.toInt()
        canvas.drawCircle(r,r,r,paint)
        paint.style=Paint.Style.STROKE
        paint.strokeWidth=3f
        paint.color=0xff82cbbc.toInt()
        canvas.drawCircle(r,r,r-2,paint)
        canvas.drawCircle(r,r,deadZone*.72f*r,paint)
        paint.style=Paint.Style.FILL
        paint.color=if (active) 0xff98efd1.toInt() else 0xff7ba2b8.toInt()
        canvas.drawCircle(r+xAxis*r*.72f,r+yAxis*r*.72f,r*.27f,paint)
    }
}
