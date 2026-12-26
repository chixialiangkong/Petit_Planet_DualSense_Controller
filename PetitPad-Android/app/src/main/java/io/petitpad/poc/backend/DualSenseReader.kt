package io.petitpad.poc.backend

import io.petitpad.poc.input.DualSenseKeys
import kotlin.concurrent.thread

/** A single game session. Recheck the opened node before processing any events. */
internal class DualSenseReader(
    private val bindings: io.petitpad.poc.profile.PadBindings,
    private val send: (DualSenseReader, Int, Boolean) -> Boolean,
    private val failed: (DualSenseReader, String) -> Unit
) {
    private var process: Process? = null
    private var stopped = false
    @Volatile var ready = false
        private set

    @Synchronized
    private fun launch(vararg args: String): Process? {
        if (stopped) return null
        return ProcessBuilder("/system/bin/getevent", *args).redirectErrorStream(true)
            .start().also { process = it }
    }

    @Synchronized
    fun close() {
        stopped = true
        process?.destroy()
        process = null
    }

    fun start() {
        thread(name = "PetitPad-gamepad", isDaemon = true) {
            val reason = try {
                read()
            } catch (_: Exception) {
                "手柄读取失败，请重新连接"
            }
            failed(this, reason)
        }
    }

    private fun read(): String {
        // On Bluetooth reconnect InputManager can publish the device before evdev is ready.
        for (attempt in 0..4) {
            val node = findNode()
            if (node != null) return stream(node)
            if (synchronized(this) { stopped }) return "已停止"
            if (attempt < 4) Thread.sleep(100L shl attempt)
        }
        return "未找到蓝牙 DualSense，请确认系统蓝牙已连接"
    }

    private fun findNode(): String? {
        val discovery = launch("-i") ?: return null
        return try {
            discovery.inputStream.bufferedReader().use(DualSenseIdentity::discover)
        } finally {
            discovery.destroy()
        }
    }

    private fun stream(node: String): String {
        val stream = launch("-v15", "-l", node) ?: return "已停止"
        val identity = DualSenseIdentity()
        val keys = DualSenseKeys(bindings) { code, down -> send(this, code, down) }
        stream.inputStream.bufferedReader().useLines { lines ->
            for (line in lines) {
                if (!ready) {
                    identity.put(line)
                    if (identity.matches() && identity.node == node) ready = true
                    else if (line.startsWith("EV_") || line.trimStart().startsWith("name:"))
                        return "无法确认手柄身份"
                } else if (!keys.accept(line)) return "输入中断，已停止映射"
            }
        }
        return "手柄连接已断开"
    }
}
