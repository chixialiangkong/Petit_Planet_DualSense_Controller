package io.petitpad.poc.input

/** Bit mask returned over both transports. Zero is the only successful acknowledgement. */
internal object ReleaseStatus {
    const val KEYS = 1
    const val TOUCH = 2
    const val FOCUS_LOST = 4
    const val LINK_LOST = 8

    fun message(status: Int): String {
        val parts = buildList {
            if (status and KEYS != 0) add("键盘")
            if (status and TOUCH != 0) add("触控")
            if (status and FOCUS_LOST != 0) add("目标已失焦")
            if (status and LINK_LOST != 0) add("连接中断")
        }
        return "输入释放未确认 · " + parts.joinToString("、")
    }
}
