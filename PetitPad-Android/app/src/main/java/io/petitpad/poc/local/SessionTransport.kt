package io.petitpad.poc.local

import java.io.Closeable
import java.io.IOException
import java.util.concurrent.*
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.concurrent.thread

/** One ordered stream. A timeout invalidates the entire stream, including late replies. */
internal class SessionTransport(private val abort: () -> Unit) : Closeable {
    private val closed = AtomicBoolean()
    private val io = Executors.newSingleThreadExecutor { r ->
        Thread(r, "PetitPad-session").apply { isDaemon = true }
    }

    fun request(timeoutMs: Long, exchange: () -> String): String {
        check(!closed.get()) { "本机会话已关闭" }
        val call = io.submit(Callable { exchange() })
        return try {
            call.get(timeoutMs, TimeUnit.MILLISECONDS)
        } catch (failure: Exception) {
            call.cancel(true)
            close()
            if (failure.cause is UnsupportedOperationException) throw failure.cause!!
            throw IOException(if (failure is TimeoutException) "本机输入服务超时" else "本机连接中断", failure)
        }
    }

    override fun close() {
        if (!closed.compareAndSet(false, true)) return
        io.shutdownNow().forEach { (it as? Future<*>)?.cancel(false) }
        thread(isDaemon = true, name = "PetitPad-disconnect") { runCatching { abort() } }
    }
}
