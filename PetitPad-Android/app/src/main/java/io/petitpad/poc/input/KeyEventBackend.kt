package io.petitpad.poc.input

import android.os.SystemClock
import android.view.InputDevice
import android.view.KeyCharacterMap
import android.view.KeyEvent

internal interface InputBackend {
    fun key(code: Int, down: Boolean, repeat: Boolean = false): Boolean
    fun release(): Boolean
}

internal class KeyEventBackend(inject: (KeyEvent) -> Boolean) : InputBackend {
    private val keys = KeyStateManager(SystemClock::uptimeMillis) { s ->
        var meta = 0
        if (KeyEvent.KEYCODE_SHIFT_LEFT in s.active) meta = meta or KeyEvent.META_SHIFT_LEFT_ON
        if (KeyEvent.KEYCODE_CTRL_LEFT in s.active) meta = meta or KeyEvent.META_CTRL_LEFT_ON
        if (KeyEvent.KEYCODE_ALT_LEFT in s.active) meta = meta or KeyEvent.META_ALT_LEFT_ON
        inject(KeyEvent(s.start, s.time, if (s.down) KeyEvent.ACTION_DOWN else KeyEvent.ACTION_UP,
            s.code, s.repeat, KeyEvent.normalizeMetaState(meta), KeyCharacterMap.VIRTUAL_KEYBOARD,
            0, 0, InputDevice.SOURCE_KEYBOARD))
    }

    override fun key(code: Int, down: Boolean, repeat: Boolean) = keys.change(code, down, repeat)
    override fun release() = keys.release()
    fun releaseWhile(focused: () -> Boolean) = keys.release(focused)
}
