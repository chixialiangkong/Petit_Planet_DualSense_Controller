package io.petitpad.poc.backend

import android.util.Log
import io.petitpad.poc.touch.LeftStickMapping
import java.io.IOException
import java.util.concurrent.TimeUnit
import kotlin.math.roundToInt

/** The remote contact owns one system touchscreen stream. */
class ShellLeftStickContact {
    data class Position(val x: Int, val y: Int)

    private var pressed: Position? = null
    private var closed = false

    @Synchronized
    fun update(target: Position?): Boolean {
        if (closed || target == pressed) return true
        if (target == null) return release()
        if (pressed == null) {
            val center = LeftStickMapping.center()
            val start = Position(center.x.roundToInt(), center.y.roundToInt())
            pressed = start
            if (!send("DOWN", start)) {
                release()
                return false
            }
            Log.i("PetitPad", "Shell left stick DOWN")
        }
        if (!send("MOVE", target)) {
            release()
            return false
        }
        pressed = target
        return true
    }

    @Synchronized
    fun close() {
        closed = true
        release()
    }

    private fun release(): Boolean {
        val point = pressed ?: return true
        pressed = null
        if (send("UP", point)) {
            Log.i("PetitPad", "Shell left stick UP")
            return true
        }
        val cancelled = send("CANCEL", point)
        Log.w("PetitPad", "Shell left stick UP failed, CANCEL=$cancelled")
        return false
    }

    private fun send(action: String, point: Position): Boolean = try {
        val child = ProcessBuilder("/system/bin/cmd", "input", "motionevent",
            action, point.x.toString(), point.y.toString()).redirectErrorStream(true).start()
        if (child.waitFor(350, TimeUnit.MILLISECONDS)) {
            if (child.exitValue() == 0) true else {
                Log.w("PetitPad", "cmd input $action failed with exit ${child.exitValue()}")
                false
            }
        } else {
            child.destroyForcibly()
            Log.w("PetitPad", "cmd input $action timed out")
            false
        }
    } catch (error: IOException) {
        Log.w("PetitPad", "Could not start cmd input $action", error)
        false
    } catch (error: InterruptedException) {
        Thread.currentThread().interrupt()
        Log.w("PetitPad", "cmd input $action interrupted", error)
        false
    }
}
