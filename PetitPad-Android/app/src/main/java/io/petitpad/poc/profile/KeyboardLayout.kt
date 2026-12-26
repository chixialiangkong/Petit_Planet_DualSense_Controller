package io.petitpad.poc.profile

import android.view.KeyEvent

enum class KeyStyle(val title: String) { ROUND("圆形"), TILE("圆角"), CLEAR("透明"), IMAGE("图片") }

data class KeyBinding(
    val label: String, val code: Int, val x: Float, val y: Float,
    val size: Float = .125f, val rotation: Float = 0f, val alpha: Float = .88f,
    val visible: Boolean = true, val style: KeyStyle = KeyStyle.TILE, val image: String = "",
    val targetX: Float = .75f, val targetY: Float = .32f
)

data class KeyboardLayout(val name: String, val keys: List<KeyBinding>, val locked: Boolean = false)

object Presets {
    val names = listOf("WASD","星布谷地","QWERTY","方向键","动作","自定义")
    private val special = mapOf("Space" to 62,"Alt" to 57,"Ctrl" to 113,"Shift" to 59,"Esc" to 111,
        "Enter" to 66,"Tab" to 61,"↑" to 19,"↓" to 20,"←" to 21,"→" to 22,"⌫" to 67,
        "-" to 69,"=" to 70,"[" to 71,"]" to 72,"\\" to 73,";" to 74,"'" to 75,
        "," to 55,"." to 56,"/" to 76,"`" to 68)
    val codes = (('A'..'Z')+('0'..'9')).associate {
        it.toString() to if (it in 'A'..'Z') KeyEvent.KEYCODE_A + (it-'A')
        else KeyEvent.KEYCODE_0 + (it-'0')
    } + special

    fun create(name: String): KeyboardLayout {
        val rows = when (name) {
            "星布谷地" -> listOf("_ W _ _ M Esc","A S D _ F Space","Shift _ _ _ R Enter")
            "QWERTY" -> listOf("` 1 2 3 4 5 6 7 8 9 0 - = ⌫","Tab Q W E R T Y U I O P [ ] \\",
                "A S D F G H J K L ; ' Enter","Shift Z X C V B N M , . /","Esc Ctrl Alt Space ← ↑ ↓ →")
            "方向键" -> listOf("_ ↑ _","← ↓ →")
            "动作" -> listOf("_ W _ _ _ I O","A S D _ J K L","Shift Ctrl _ _ Space Enter Esc")
            "自定义" -> listOf("Space")
            else -> listOf("_ W _ Shift Space","A S D Ctrl Alt","Tab _ _ Enter Esc")
        }.map { it.split(" ") }
        val columns = rows.maxOf { it.size }.coerceAtLeast(5)
        val size = minOf(.125f, .91f/columns, .30f/rows.size)
        val keys = mutableListOf<KeyBinding>()
        for ((r,row) in rows.withIndex()) for ((c,label) in row.withIndex()) {
            if (label == "_") continue
            val x = (.5f+c+(columns-row.size)/2f)/columns
            val y = .56f + (.5f+r)*.42f/rows.size
            val slot = keys.size
            keys.add(KeyBinding(label,codes.getValue(label),x,y,size,
                targetX = if (label == "Space") .75f else .48f + slot%6*.085f,
                targetY = if (label == "Space") .32f else .12f + slot/6*.04f))
        }
        return KeyboardLayout(name,keys)
    }
}
