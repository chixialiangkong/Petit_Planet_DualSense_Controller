package io.petitpad.poc.overlay

import android.content.Context
import android.graphics.PixelFormat
import android.graphics.drawable.GradientDrawable
import android.view.*
import android.view.WindowManager.LayoutParams
import android.widget.TextView
import io.petitpad.poc.input.InputRouter
import io.petitpad.poc.data.JsonSerializer
import io.petitpad.poc.profile.*
import android.graphics.drawable.BitmapDrawable
import kotlin.math.roundToInt

internal class KeyboardOverlay(context: Context,
    private val emit: (Int, Boolean, Boolean) -> Unit, private val stop: () -> Unit,
    private val touchMode: Boolean, private val live: Boolean, private val profile: GameProfile,
    private val vector: (Float,Float,Boolean)->Unit) {
    private val replay = TouchReplay(emit,stop)
    private val ui = context.createDisplayContext(context.getSystemService(android.hardware.display.DisplayManager::class.java)
        .getDisplay(Display.DEFAULT_DISPLAY)).createWindowContext(LayoutParams.TYPE_APPLICATION_OVERLAY, null)
    private val wm = ui.getSystemService(WindowManager::class.java)
    private val views = mutableListOf<View>()
    private var lock = false
    private val handler = android.os.Handler(android.os.Looper.getMainLooper())
    private val repeats = mutableMapOf<Int, Runnable>()
    private val active = io.petitpad.poc.input.SharedKeys { code, down ->
        if (touchMode && !live) replay.button(code,down) else emit(code,down,false)
        if (!down) {
            repeats.remove(code)?.let { handler.removeCallbacks(it) }
        } else if ((!touchMode && code !in listOf(59,113,57)) || (live && code in listOf(51,29,47,32))) {
            val task = object : Runnable {
                override fun run() {
                    if (repeats[code] !== this) return
                    emit(code, true, true)
                    handler.postDelayed(this, 95)
                }
            }
            repeats[code] = task
            handler.postDelayed(task, if (live) 120L else 450L)
        }
    }

    private val keys = profile.layout.keys.filter { it.visible }.let { buttons ->
        val directions = buttons.filter { InputRouter.direction(it.code)!=null }
        if (!live || !profile.analog || directions.isEmpty()) buttons
        else {
            val anchor = directions.firstOrNull { InputRouter.direction(it.code)==47 } ?: directions.first()
            buttons.filterNot { it in directions } + anchor.copy(code=900,label="摇杆",
                size=(anchor.size*2.4f).coerceIn(.16f,.3f))
        }
    }
    fun area(): FloatArray {
        val metrics = wm.currentWindowMetrics
        val bounds = metrics.bounds
        val padding = metrics.windowInsets.getInsetsIgnoringVisibility(
            WindowInsets.Type.systemBars() or WindowInsets.Type.displayCutout())
        val area = floatArrayOf((bounds.left+padding.left).toFloat(),(bounds.top+padding.top).toFloat(),
            (bounds.width()-padding.left-padding.right).toFloat(),
            (bounds.height()-padding.top-padding.bottom).toFloat(),profile.deadZone,profile.sensitivity,if (live) 1f else 0f,
            profile.centerX,profile.centerY,profile.radius)
        if (!touchMode) return area
        val geometry = Geometry(area[2],area[3])
        val regions = (keys+KeyBinding("结束",-2,1f,1f)).map(geometry::region)
        fun verifyTarget(x: Float,y: Float,r: Float = 0f) {
            val px = x*area[2]
            val py = y*area[3]
            require(px-r>=1 && py-r>=1 && px+r<area[2]-1 && py+r<area[3]-1) { "触控目标超出屏幕" }
            require(regions.none { px+r>=it.left && px-r<it.left+it.size &&
                py+r>=it.top && py-r<it.top+it.size }) { "触控目标被按键遮挡，请调整布局" }
        }
        if (keys.any { it.code==900 || InputRouter.direction(it.code)!=null }) {
            verifyTarget(profile.centerX,profile.centerY,profile.radius*minOf(area[2],area[3]))
        }
        keys.filter { it.code!=900 && InputRouter.direction(it.code)==null }.forEach { verifyTarget(it.targetX,it.targetY) }
        return area + keys.flatMap { listOf(it.targetX,it.targetY) }.toFloatArray()
    }

    fun show() {
        val keys = this.keys.toMutableList()
        if (!touchMode) keys.add(KeyBinding("锁定",-1,0f,1f))
        if (touchMode && !live) keys.add(KeyBinding("双点",-3,0f,1f))
        keys.add(KeyBinding("结束",-2,1f,1f))
        val bounds = area()
        val geometry = Geometry(bounds[2],bounds[3])
        geometry.validate(keys)
        keys.forEachIndexed { index, key ->
            val label = key.label
            val code = InputRouter.output(touchMode,key.code,index)
            val region = geometry.region(key)
            val size = region.size
            val icon = JsonSerializer.bitmap(key.image)?.let { BitmapDrawable(ui.resources,it) }
            val view = TextView(ui).apply {
                text = label
                textSize = minOf(14f, size / ui.resources.displayMetrics.density / maxOf(2f,label.length*.68f))
                rotation = key.rotation
                alpha = key.alpha
                maxLines = 1
                gravity = Gravity.CENTER
                setTextColor(0xffffffff.toInt())
            }
            fun paint(on: Boolean, held: Boolean = false) {
                view.background = if (!on && icon != null) icon else GradientDrawable().apply {
                    cornerRadius = size * if (key.style==KeyStyle.ROUND) .5f else .22f
                    setColor(when { held -> 0xff90641c.toInt(); on -> 0xff03705d.toInt()
                        key.style==KeyStyle.CLEAR -> 0; else -> 0xff374859.toInt() })
                    setStroke(2, 0xff82cbbc.toInt())
                }
            }
            paint(false)
            var latched = false
            fun setPressed(down: Boolean) {
                if (active.change(index,code,down)) paint(down, down && latched)
            }
            view.setOnTouchListener { _, e ->
                when (e.actionMasked) {
                    MotionEvent.ACTION_DOWN -> when (code) {
                        -3 -> Unit
                        -2 -> stop()
                        -1 -> { lock = !lock; paint(lock) }
                        else -> {
                            val was = index in active
                            latched = lock && !was
                            setPressed(!was)
                        }
                    }
                    MotionEvent.ACTION_UP -> if (code == -3) replay.demo() else if (code >= 0 && !latched) setPressed(false)
                    MotionEvent.ACTION_CANCEL -> {
                        android.util.Log.i("PadInput","overlay CANCEL $label")
                        if (touchMode) stop() else if (code >= 0) setPressed(false)
                    }
                }
                true
            }
            val params = LayoutParams(size,size,LayoutParams.TYPE_APPLICATION_OVERLAY,
                LayoutParams.FLAG_NOT_FOCUSABLE or LayoutParams.FLAG_NOT_TOUCH_MODAL or
                    LayoutParams.FLAG_SPLIT_TOUCH, PixelFormat.TRANSLUCENT).apply {
                gravity = Gravity.TOP or Gravity.LEFT
                x = region.left
                y = region.top
                title = "PetitPad-$label"
            }
            val window = if (key.code == 900) JoystickOverlay(ui,profile.deadZone,vector)
                .apply { alpha=key.alpha } else view
            wm.addView(window,params)
            views.add(window)
        }
    }

    fun close() {
        replay.close()
        active.clear()
        handler.removeCallbacksAndMessages(null)
        repeats.clear()
        views.forEach { runCatching { wm.removeViewImmediate(it) } }
        views.clear()
    }
}
