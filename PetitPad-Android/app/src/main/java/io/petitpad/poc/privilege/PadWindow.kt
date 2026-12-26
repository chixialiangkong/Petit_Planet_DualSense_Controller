package io.petitpad.poc.privilege

/** Only accept a full-size foreground task on the display used for calibration. */
internal data class PadWindow(val task: Int, val rotation: Int, val width: Int, val height: Int) {
    companion object {
        fun check(task: Int, display: Int, mode: Int, rotation: Int, letterboxed: Boolean,
                  left: Int, top: Int, right: Int, bottom: Int, width: Int, height: Int): PadWindow? {
            if (display != 0 || mode != 1 || letterboxed || width <= height || height <= 0 ||
                left != 0 || top != 0 || right != width || bottom != height) return null
            return PadWindow(task, rotation, width, height)
        }
    }
}
