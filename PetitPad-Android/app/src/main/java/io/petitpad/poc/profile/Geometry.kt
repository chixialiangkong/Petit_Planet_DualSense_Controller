package io.petitpad.poc.profile

import kotlin.math.roundToInt

internal data class Region(val left: Int, val top: Int, val size: Int) {
    fun contains(x: Int,y: Int) = x in left until left+size && y in top until top+size
}

internal class Geometry(val width: Float, val height: Float) {
    private val small = minOf(width,height)
    private val tools = (small*.112f).roundToInt()
    fun region(k: KeyBinding): Region {
        val size = if (k.code < 0) tools else (k.size*small).roundToInt()
        return Region(((width-size)*k.x).roundToInt(),
            if (k.code<0) (height-size).roundToInt() else ((height-tools-size)*k.y).roundToInt(),size)
    }

    fun validate(keys: List<KeyBinding>) {
        val visible = keys.filter { it.visible }
        require(visible.isNotEmpty()) { "请至少显示一个按键" }
        val areas = visible.map(::region)
        for ((i,r) in areas.withIndex()) {
            for (j in i+1 until areas.size) {
                require(!areas[j].contains(r.left+r.size/2,r.top+r.size/2)) {
                    "按键 ${visible[i].label} 中心被 ${visible[j].label} 遮挡，请调整位置"
                }
            }
        }
    }
}
