package io.petitpad.poc.local

import android.app.*
import android.content.*
import android.os.SystemClock
import io.petitpad.poc.R
import io.petitpad.poc.activation.ActivationRuntime
import io.petitpad.poc.activation.ActivationWizardActivity
import java.util.Arrays
import java.util.concurrent.atomic.AtomicLong
import kotlinx.coroutines.*

class PairingReply : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action != ACTION || SystemClock.elapsedRealtime() !in 1..expires) return
        val sessionId = intent.getLongExtra(EXTRA_SESSION_ID, 0L)
        if (sessionId == 0L || sessionId != activeSessionId.get()) return
        expires = 0
        val rawChars = RemoteInput.getResultsFromIntent(intent)?.getCharSequence("reply")
        val buffer = CharArray(rawChars?.length ?: 0) { idx -> rawChars!![idx] }
        val result = goAsync()
        val job = CoroutineScope(Dispatchers.IO).launch {
            try {
                val input = String(buffer)
                Arrays.fill(buffer, '\u0000')
                val outcome = pairWithDetail(context, input, expectedSessionId = sessionId)
                // Re-check session validity after async pairing before updating UI/notifications (Issue #6).
                if (activeSessionId.get() != sessionId) return@launch
                if (outcome.success) {
                    activeSessionId.compareAndSet(sessionId, 0L)
                    cancelInputNotification(context)
                    ActivationRuntime.notifyExternalPairingSuccess(context.applicationContext, sessionId)
                    notifyPairingSucceeded(context)
                } else {
                    ActivationRuntime.notifyExternalPairingFailure(outcome.reason, sessionId)
                    if (activeSessionId.get() == sessionId) {
                        expires = SystemClock.elapsedRealtime() + TIMEOUT_MS
                        notifyInputPrompt(
                            context,
                            outcome.reason.ifEmpty { "配对码错误或已过期，请核对弹窗后重新输入六位配对码（发现失败时可输入 端口 空格 配对码）。" },
                            sessionId,
                        )
                    }
                }
            } finally {
                Arrays.fill(buffer, '\u0000')
                result.finish()
            }
        }
        synchronized(jobLock) {
            inFlightJob?.cancel()
            inFlightJob = job
        }
    }

    internal data class PairOutcome(val success: Boolean, val port: Int? = null, val reason: String = "")

    companion object {
        private const val ACTION = "io.petitpad.poc.PAIR"
        private const val EXTRA_SESSION_ID = "pairing_session_id"
        private const val CHANNEL = "pairing"
        private const val INPUT_NOTIFICATION_ID = 71
        private const val SUCCESS_NOTIFICATION_ID = 73
        private const val TIMEOUT_MS = 180_000L
        @Volatile private var expires = 0L
        private val activeSessionId = AtomicLong(0L)
        private val jobLock = Any()
        private var inFlightJob: Job? = null

        const val TITLE_PAIRING = "PetitPad 无线调试配对"
        const val BODY_PAIRING = "请输入系统显示的六位配对码，即可完成设备配对。"
        const val LABEL_INPUT = "输入六位配对码"
        const val LABEL_CONFIRM = "确认配对"

        suspend fun pair(context: Context, text: String): Boolean = pairWithDetail(context, text).success

        internal suspend fun pairWithDetail(
            context: Context,
            text: String,
            expectedSessionId: Long? = null,
        ): PairOutcome {
            val trimmed = text.trim()
            val sixDigit = LocalPorts.pairingCode(trimmed)
            val resolved: Pair<Int, String> = if (sixDigit != null) {
                val found = discoverPort(context, pairing = true)
                    ?: return PairOutcome(false, null, "未自动发现本机配对端口，请输入“配对端口 空格 六位配对码”或在应用内手动输入。")
                found to sixDigit
            } else {
                LocalPorts.reply(trimmed)
                    ?: return PairOutcome(false, null, "请输入六位数字配对码（保留前导零），或输入“端口 空格 六位配对码”。")
            }
            val (port, code) = resolved
            val success = runCatching {
                withContext(Dispatchers.IO) { LocalAdb.create().pair(LocalAdb.HOST, port, code) }
            }.onFailure {
                android.util.Log.w("PadLocal", "Pairing failed: ${it.javaClass.simpleName}")
            }.getOrDefault(false)
            if (expectedSessionId != null && activeSessionId.get() != expectedSessionId) {
                return PairOutcome(false, port, "本次配对请求已过期或已重置。")
            }
            if (success) {
                LocalAdb.prefs(context).edit().putBoolean("paired", true).apply()
                return PairOutcome(true, port)
            }
            return PairOutcome(false, port, "配对未通过，配对码可能错误或已过期，请重新打开系统配对弹窗并重试。")
        }

        fun request(context: Context, sessionId: Long = SystemClock.elapsedRealtime().coerceAtLeast(1L)) {
            activeSessionId.set(sessionId)
            expires = SystemClock.elapsedRealtime() + TIMEOUT_MS
            notifyInputPrompt(context, BODY_PAIRING, sessionId)
        }

        fun invalidateSessions(context: Context) {
            activeSessionId.set(0L)
            expires = 0L
            synchronized(jobLock) {
                inFlightJob?.cancel()
                inFlightJob = null
            }
            cancelAllNotifications(context)
        }

        fun cancelInputNotification(context: Context) {
            expires = 0L
            context.getSystemService(NotificationManager::class.java)?.cancel(INPUT_NOTIFICATION_ID)
        }

        fun cancelAllNotifications(context: Context) {
            expires = 0L
            val manager = context.getSystemService(NotificationManager::class.java) ?: return
            manager.cancel(INPUT_NOTIFICATION_ID)
            manager.cancel(SUCCESS_NOTIFICATION_ID)
        }

        @android.annotation.SuppressLint("MissingPermission")
        private fun notifyInputPrompt(context: Context, body: String, sessionId: Long) {
            val manager = context.getSystemService(NotificationManager::class.java) ?: return
            if (!manager.areNotificationsEnabled()) return
            ensureChannel(manager)
            val open = PendingIntent.getActivity(
                context, 72,
                Intent(context, ActivationWizardActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_SINGLE_TOP),
                PendingIntent.FLAG_IMMUTABLE,
            )
            val pending = PendingIntent.getBroadcast(
                context, INPUT_NOTIFICATION_ID,
                Intent(context, PairingReply::class.java).setAction(ACTION).putExtra(EXTRA_SESSION_ID, sessionId),
                PendingIntent.FLAG_MUTABLE or PendingIntent.FLAG_ONE_SHOT or PendingIntent.FLAG_CANCEL_CURRENT,
            )
            val notification = Notification.Builder(context, CHANNEL)
                .setSmallIcon(R.drawable.ic_petitpad)
                .setContentTitle(TITLE_PAIRING)
                .setContentText(body)
                .setStyle(Notification.BigTextStyle().bigText(body))
                .setContentIntent(open)
                .setVisibility(Notification.VISIBILITY_SECRET)
                .setTimeoutAfter(TIMEOUT_MS)
                .setAutoCancel(true)
                .addAction(
                    Notification.Action.Builder(null, LABEL_CONFIRM, pending)
                        .addRemoteInput(RemoteInput.Builder("reply").setLabel(LABEL_INPUT).build())
                        .setAuthenticationRequired(true)
                        .build(),
                )
                .build()
            manager.notify(INPUT_NOTIFICATION_ID, notification)
        }

        @android.annotation.SuppressLint("MissingPermission")
        private fun notifyPairingSucceeded(context: Context) {
            val manager = context.getSystemService(NotificationManager::class.java) ?: return
            if (!manager.areNotificationsEnabled()) return
            ensureChannel(manager)
            val open = PendingIntent.getActivity(
                context, SUCCESS_NOTIFICATION_ID,
                Intent(context, ActivationWizardActivity::class.java)
                    .putExtra("from_pairing_success", true)
                    .addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_SINGLE_TOP),
                PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
            )
            val body = "PetitPad 已完成无线调试配对，点按返回应用启动手柄映射服务。"
            val notification = Notification.Builder(context, CHANNEL)
                .setSmallIcon(R.drawable.ic_petitpad)
                .setContentTitle("配对成功")
                .setContentText(body)
                .setStyle(Notification.BigTextStyle().bigText(body))
                .setContentIntent(open)
                .setAutoCancel(true)
                .build()
            manager.notify(SUCCESS_NOTIFICATION_ID, notification)
        }

        private fun ensureChannel(manager: NotificationManager) {
            manager.createNotificationChannel(
                NotificationChannel(CHANNEL, "无线调试配对", NotificationManager.IMPORTANCE_HIGH),
            )
        }
    }
}
