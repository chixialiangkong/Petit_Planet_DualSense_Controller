package io.petitpad.poc.privilege

import android.content.Context
import android.content.pm.PackageManager
import android.hardware.input.InputManager
import android.os.Binder
import android.os.Bundle
import android.os.IBinder
import android.os.Process
import android.os.SystemClock
import android.util.Log
import android.view.InputDevice
import android.view.MotionEvent
import io.petitpad.poc.backend.DualSenseReader
import io.petitpad.poc.backend.EvdevNormalizedEvent
import io.petitpad.poc.backend.GamepadReader
import io.petitpad.poc.controller.ControllerMonitor
import io.petitpad.poc.controller.HapticsConfig
import io.petitpad.poc.controller.HapticsManager
import io.petitpad.poc.feedback.DefaultFeedbackEngine
import io.petitpad.poc.feedback.FeedbackEngine
import io.petitpad.poc.input.Frame
import io.petitpad.poc.input.InputBackend
import io.petitpad.poc.input.KeyEventBackend
import io.petitpad.poc.input.MotionEventBackend
import io.petitpad.poc.input.PadGesture
import io.petitpad.poc.input.Phase
import io.petitpad.poc.input.ReleaseStatus
import io.petitpad.poc.mapping.GameMappingRuntime
import io.petitpad.poc.mapping.GameRuntimeConfig
import io.petitpad.poc.profile.ContentRect
import io.petitpad.poc.profile.PadBindings
import io.petitpad.poc.profile.PadTouch
import java.util.concurrent.Executors
import java.util.concurrent.ScheduledExecutorService
import java.util.concurrent.TimeUnit
import kotlin.system.exitProcess

class ShizukuUserService(private val context: Context) : IInputSession.Stub() {
    init {
        Runtime.getRuntime().addShutdownHook(Thread({ releaseAll() }, "PetitPad-release"))
    }

    private val input by lazy { InputManagerBridge() }
    private val systemInputManager by lazy {
        runCatching { context.getSystemService(InputManager::class.java) }.getOrNull()
    }
    private val hapticsManager by lazy {
        HapticsManager(
            context = context,
            controllerDeviceProvider = ::resolveActiveControllerDevice,
        )
    }
    private val feedbackEngine: FeedbackEngine by lazy { DefaultFeedbackEngine(hapticsManager) }

    private fun resolveActiveControllerDevice(): InputDevice? {
        val mgr = systemInputManager ?: return null
        val targetSpec = runtimeConfig?.targetSpec
        val devices = runCatching {
            mgr.inputDeviceIds.asSequence().mapNotNull { mgr.getInputDevice(it) }.filter { ControllerMonitor.isController(it) }.toList()
        }.getOrDefault(emptyList())
        if (targetSpec != null && targetSpec.vendorId > 0 && targetSpec.productId > 0) {
            devices.firstOrNull {
                it.vendorId == targetSpec.vendorId && it.productId == targetSpec.productId
            }?.let { return it }
        }
        return devices.firstOrNull()
    }

    private val allowedAppUid: Int? by lazy {
        runCatching { context.packageManager.getPackageUid("io.petitpad.poc", 0) }.getOrNull()
    }

    private fun checkCallerAuthorized() {
        val callingUid = Binder.getCallingUid()
        val myUid = Process.myUid()
        if (callingUid == myUid || callingUid == 0) return
        val expected = allowedAppUid
        if (expected != null && callingUid != expected) {
            throw SecurityException("Unauthorized Binder caller uid=$callingUid")
        }
    }

    @Synchronized
    override fun inspect(): Bundle {
        checkCallerAuthorized()
        val identity = Binder.clearCallingIdentity()
        val result = Bundle()
        try {
            val uid = Process.myUid()
            result.putInt("uid", uid)
            result.putInt("pid", Process.myPid())
            val granted = context.checkPermission(
                "android.permission.INJECT_EVENTS",
                Process.myPid(), uid,
            ) == PackageManager.PERMISSION_GRANTED
            result.putBoolean("permission", granted)
            if (uid == 2000 && granted) {
                input.verify()
                result.putBoolean("input", true)
            }
        } catch (e: Exception) {
            result.putString("error", (e.cause ?: e).javaClass.simpleName)
        } finally {
            Binder.restoreCallingIdentity(identity)
        }
        return result
    }

    private var target = ""
    private var rejected = false

    private fun send(event: android.view.InputEvent): Boolean {
        if (rejected) return false
        return try {
            input.send(event, uid)
        } catch (e: java.lang.reflect.InvocationTargetException) {
            if (e.cause !is IllegalArgumentException) throw e
            rejected = true
            padError = "目标窗口未接收输入，请关闭系统弹窗后重试"
            false
        }
    }

    private var backend: InputBackend? = null
    private var client: IBinder? = null
    private val death = IBinder.DeathRecipient { releaseAll() }

    @Synchronized
    override fun open(owner: IBinder, targetUid: Int, targetPackage: String, touchArea: FloatArray) {
        checkCallerAuthorized()
        check(releaseAll() == 0) { "上一会话未确认释放" }
        check(inspect().getBoolean("input") && targetUid >= 10000)
        owner.linkToDeath(death, 0)
        client = owner
        padError = ""
        rejected = false
        releaseStatus = 0
        target = targetPackage
        uid = targetUid
        input.resetTouchFallback()
        backend = if (touchArea.isEmpty()) KeyEventBackend { send(it) }
        else MotionEventBackend(touchArea) {
            if (touchArea.getOrNull(6) == 1f) input.liveTouch(it, targetUid, targetPackage)
            else send(it)
        }
    }

    @Synchronized
    override fun foreground() = execute { targetValid() }

    private fun targetValid(): Boolean {
        if (rejected) return false
        // Unified multi-brand runtime uses foreground package check directly so OEM game bars
        // or floating calibration overlays never cause false PadWindow geometry mismatches.
        if (runtime != null) return input.foreground(target)
        val previous = window ?: return input.foreground(target)
        return input.padWindow(target, previous.width, previous.height) == previous
    }

    private fun execute(action: (InputBackend) -> Boolean): Boolean {
        val current = backend ?: return false
        val identity = Binder.clearCallingIdentity()
        return try {
            action(current)
        } catch (e: Exception) {
            Log.e("PadInput", "System injection rejected", e)
            false
        } finally {
            Binder.restoreCallingIdentity(identity)
        }
    }

    @Synchronized
    override fun vector(x: Float, y: Float, active: Boolean) =
        execute { (it as? MotionEventBackend)?.vector(x, y, active) == true }
            .also { if (!it) releaseAll() }

    @Synchronized
    override fun key(code: Int, down: Boolean, repeating: Boolean): Boolean =
        execute { it.key(code, down, repeating) }.also { if (!it) releaseAll() }

    private var uid = -1
    private var touches: MotionEventBackend? = null
    private var gesture: PadGesture? = null
    private var ticker: ScheduledExecutorService? = null
    private var ticking = false

    // Legacy DualSense-only path (kept for backward compatibility with older scripts)
    private var pad: DualSenseReader? = null

    // Unified multi-brand + full mapping engine path (Issue #1 & Issue #3)
    private var genericReader: GamepadReader? = null
    private var runtimeConfig: GameRuntimeConfig? = null
    private var runtime: GameMappingRuntime? = null

    private var padError = ""
    private var startedAt = 0L
    private var window: PadWindow? = null
    private var active = false
    private var mixed = false
    private var releaseStatus = 0

    @Synchronized
    override fun prepareGamepad(bindings: IntArray) {
        checkCallerAuthorized()
        check(backend is KeyEventBackend && pad == null && genericReader == null)
        mixed = bindings.any(PadTouch::isTouch)
        startedAt = SystemClock.elapsedRealtime()
        val reader = DualSenseReader(PadBindings.fromWire(bindings), ::padKey, ::padFailed)
        pad = reader
        reader.start()
    }

    @Synchronized
    override fun configureGamepad(configJson: String) {
        checkCallerAuthorized()
        check(backend is KeyEventBackend && pad == null && genericReader == null)
        val cfg = GameRuntimeConfig.fromJson(configJson)
        runtimeConfig = cfg
        mixed = cfg.usesTouchOutput
        startedAt = SystemClock.elapsedRealtime()
        val reader = GamepadReader(
            target = cfg.targetSpec,
            clockMs = SystemClock::uptimeMillis,
            onEvent = ::onGenericGamepadEvent,
            onStopped = ::onGenericGamepadStopped,
            calibration = cfg.evdevCalibration,
            runBatch = ::runGenericGamepadBatch,
        )
        genericReader = reader
        reader.start()
    }

    @Synchronized
    override fun gamepadReady() = pad?.ready == true || genericReader?.ready == true

    @Synchronized
    override fun startGamepad(width: Int, height: Int): Boolean {
        checkCallerAuthorized()
        if (genericReader != null) {
            return startConfiguredGamepad(0f, 0f, width.toFloat(), height.toFloat(), 1)
        }
        check(!active && gamepadReady() && backend is KeyEventBackend)
        if (mixed) {
            require(width in 1..16384 && height in 1..width)
            if (!execute {
                window = input.padWindow(target, width, height)
                window != null
            }) return false
            val area = floatArrayOf(0f, 0f, width.toFloat(), height.toFloat(), .15f, 1f, 0f, .5f, .5f, .1f)
            val touch = MotionEventBackend(area) { send(it) }
            touches = touch
            gesture = PadGesture(width, height, touch::contact)
            ticker = Executors.newSingleThreadScheduledExecutor { task ->
                Thread(task, "PetitPad-camera").apply { isDaemon = true }
            }
        } else if (!foreground()) return false
        active = true
        return true
    }

    @Synchronized
    override fun startConfiguredGamepad(
        left: Float,
        top: Float,
        width: Float,
        height: Float,
        rotation: Int,
    ): Boolean {
        checkCallerAuthorized()
        val cfg = runtimeConfig ?: error("尚未调用 configureGamepad")
        check(!active && genericReader?.ready == true && backend is KeyEventBackend)
        val fullW = (left + width).toInt().coerceAtLeast(1)
        val fullH = (top + height).toInt().coerceAtLeast(1)
        if (mixed) {
            require(width > 0f && height > 0f)
            // Verify target app is foreground; validate full-screen bounds if landscape full-screen matches.
            val windowOk = execute {
                val checked = input.padWindow(target, fullW, fullH)
                if (checked != null) {
                    window = checked
                    true
                } else {
                    input.foreground(target)
                }
            }
            if (!windowOk) return false
        } else if (!foreground()) {
            return false
        }
        val rect = ContentRect(
            left = left.coerceAtLeast(0f),
            top = top.coerceAtLeast(0f),
            width = width.coerceAtLeast(1f),
            height = height.coerceAtLeast(1f),
            rotation = rotation,
        )
        val ok = execute {
            val now = SystemClock.uptimeMillis()
            lastTargetOk = true
            lastTargetCheckAt = now
            true
        }
        if (!ok) return false
        feedbackEngine.updateConfig(
            HapticsConfig(
                enabled = cfg.tuning.hapticsEnabled,
                intensity = cfg.tuning.hapticsIntensity,
                minCooldownMs = HapticsManager.DEFAULT_DEBOUNCE_MS,
            ),
        )
        feedbackEngine.reset()
        runtime = buildGameMappingRuntime(cfg, rect)
        ticker = Executors.newSingleThreadScheduledExecutor { task ->
            Thread(task, "PetitPad-engine").apply { isDaemon = true }
        }
        wasTargetForeground = true
        gamepadPaused = false
        lastInputSummary = "就绪"
        active = true
        return true
    }

    private fun buildGameMappingRuntime(cfg: GameRuntimeConfig, rect: ContentRect): GameMappingRuntime =
        GameMappingRuntime(
            config = cfg,
            initialRect = rect,
            clockMs = SystemClock::uptimeMillis,
            emitKey = { code, down ->
                val kb = backend as? KeyEventBackend ?: return@GameMappingRuntime false
                kb.key(code, down)
            },
            emitTouchFrame = ::sendTouchFrame,
            supportsKeyEmission = true,
            feedbackEngine = feedbackEngine,
            minTapDwellMs = 40L,
            adaptiveHudPoints = true,
            onSystemBack = {
                val kb = backend as? KeyEventBackend ?: return@GameMappingRuntime false
                kb.key(android.view.KeyEvent.KEYCODE_BACK, true) &&
                    kb.key(android.view.KeyEvent.KEYCODE_BACK, false)
            },
            recenterGapMs = 8L,
            stickEngageRampMs = 8L,
        )

    @Synchronized
    override fun updateGamepadRect(left: Float, top: Float, width: Float, height: Float, rotation: Int): Boolean {
        checkCallerAuthorized()
        val rt = runtime ?: return false
        if (width <= 0f || height <= 0f) return false
        val next = ContentRect(
            left = left.coerceAtLeast(0f),
            top = top.coerceAtLeast(0f),
            width = width.coerceAtLeast(1f),
            height = height.coerceAtLeast(1f),
            rotation = rotation,
        )
        window = null
        return execute { rt.updateContentRect(next) }
    }

    @Synchronized
    override fun updateGamepadConfig(configJson: String): Boolean {
        checkCallerAuthorized()
        val oldRt = runtime ?: return false
        val newCfg = GameRuntimeConfig.fromJson(configJson)
        val rect = oldRt.contentRect
        if (!execute { oldRt.releaseAll() }) return false
        runtimeConfig = newCfg
        mixed = newCfg.usesTouchOutput
        feedbackEngine.updateConfig(
            HapticsConfig(
                enabled = newCfg.tuning.hapticsEnabled,
                intensity = newCfg.tuning.hapticsIntensity,
                minCooldownMs = HapticsManager.DEFAULT_DEBOUNCE_MS,
            ),
        )
        runtime = buildGameMappingRuntime(newCfg, rect)
        lastInputSummary = "已热更新坐标"
        return true
    }

    @Synchronized
    override fun runtimeTelemetry(): String {
        checkCallerAuthorized()
        val rt = runtime ?: return ""
        val snap = rt.metricsSnapshot()
        val modeTag = if (rt.config.tuning.mvpDirectMode) "MVP" else "全方案"
        val suffix = if (gamepadPaused) "校准暂停中" else lastInputSummary
        return "$modeTag · 接收${genericReader?.receivedHz() ?: 0}Hz · 触点:${rt.activeTouchCount} · 成功:${snap.injectSuccessCount} 失败:${snap.injectFailureCount} · $suffix"
    }

    @Synchronized
    override fun setGamepadPaused(paused: Boolean): Boolean {
        checkCallerAuthorized()
        val rt = runtime ?: return false
        gamepadPaused = paused
        if (paused) {
            if (!execute { rt.releaseAll() }) return false
            lastInputSummary = "校准暂停中"
        } else {
            lastInputSummary = "就绪"
        }
        return true
    }

    // Reusable pointer arrays to eliminate per-frame heap allocations on 60/90/120Hz touch paths
    private val pointerPropsPool = Array(16) { MotionEvent.PointerProperties() }
    private val pointerCoordsPool = Array(16) { MotionEvent.PointerCoords() }

    private fun sendTouchFrame(frame: Frame): Boolean {
        val count = frame.contacts.size.coerceAtMost(pointerPropsPool.size)
        if (count <= 0) return false
        val pointerIndex = frame.index.coerceIn(0, count - 1)
        val action = when (frame.phase) {
            Phase.DOWN -> MotionEvent.ACTION_DOWN
            Phase.MOVE -> MotionEvent.ACTION_MOVE
            Phase.UP -> MotionEvent.ACTION_UP
            Phase.CANCEL -> MotionEvent.ACTION_CANCEL
            Phase.JOIN -> MotionEvent.ACTION_POINTER_DOWN or (pointerIndex shl MotionEvent.ACTION_POINTER_INDEX_SHIFT)
            Phase.LEAVE -> MotionEvent.ACTION_POINTER_UP or (pointerIndex shl MotionEvent.ACTION_POINTER_INDEX_SHIFT)
        }
        for (i in 0 until count) {
            val contact = frame.contacts[i]
            val prop = pointerPropsPool[i]
            prop.clear()
            prop.id = contact.id
            prop.toolType = MotionEvent.TOOL_TYPE_FINGER
            val coord = pointerCoordsPool[i]
            coord.clear()
            coord.x = contact.position.x
            coord.y = contact.position.y
            coord.pressure = if (frame.phase == Phase.UP ||
                frame.phase == Phase.CANCEL ||
                (frame.phase == Phase.LEAVE && i == pointerIndex)
            ) 0f else 1f
            coord.size = 0.05f
        }
        val event = MotionEvent.obtain(
            frame.start, frame.time, action, count, pointerPropsPool, pointerCoordsPool,
            0, 0, 1f, 1f, 0, 0, InputDevice.SOURCE_TOUCHSCREEN, 0,
        )
        return try {
            if (rejected) false
            else input.sendTouch(event, uid, target, displayId = 0, foregroundVerified = lastTargetOk)
        } catch (e: Exception) {
            Log.e("PadInput", "Touch injection failed", e)
            false
        } finally {
            event.recycle()
        }
    }

    @Synchronized
    private fun runGenericGamepadBatch(reader: GamepadReader, block: () -> Boolean): Boolean {
        if (reader !== genericReader) return false
        if (!active || gamepadPaused) return true
        val engine = runtime ?: return true
        execute {
            engine.runTouchBatchStatus(block)
            if (engine.needsTick && !ticking) scheduleEngineTick(reader)
            true
        }
        return true
    }

    @Synchronized
    private fun onGenericGamepadEvent(reader: GamepadReader, event: EvdevNormalizedEvent): Boolean {
        if (reader !== genericReader) return false
        if (!active || gamepadPaused) return true
        val engine = runtime ?: return true
        execute {
            // Analog stick / trigger samples arrive at several hundred Hz. Re-querying the task list over Binder for
            // every sample adds latency, so those reuse a <=80ms-old foreground check. Button edges always re-check.
            val now = SystemClock.uptimeMillis()
            val cheap = event !is EvdevNormalizedEvent.ButtonChange
            val valid = if (cheap && now - lastTargetCheckAt <= TARGET_CACHE_MS) lastTargetOk
            else targetValid().also { lastTargetOk = it; lastTargetCheckAt = now }
            if (!valid) {
                // Transiently left foreground (e.g. notification shade / game bar / calibration edit):
                // cleanly release active touches ONCE, but NEVER kill the GamepadReader thread!
                if (wasTargetForeground) {
                    wasTargetForeground = false
                    engine.releaseAll()
                    lastInputSummary = "等待游戏前台"
                }
                return@execute true
            }
            wasTargetForeground = true
            // Formatting a floating-point label for every axis sample stalls the reader at high report rates.
            if (!cheap || now - lastSummaryAt >= 100L) {
                lastInputSummary = formatTelemetryEvent(event)
                lastSummaryAt = now
            }
            val ok = engine.onEvent(event)
            if (!ok) {
                Log.w("PadInput", "Single gamepad event dispatch returned false ($lastInputSummary); keeping session alive")
            }
            if (engine.needsTick && !ticking) scheduleEngineTick(reader)
            true
        }
        // Always return true while reader is active so a transient injection/focus glitch NEVER kills the reader!
        return true
    }

    private fun formatTelemetryEvent(event: EvdevNormalizedEvent): String = when (event) {
        is EvdevNormalizedEvent.LeftStick -> String.format(java.util.Locale.ROOT, "LS(%+.1f,%+.1f)", event.x, event.y)
        is EvdevNormalizedEvent.RightStick -> String.format(java.util.Locale.ROOT, "RS(%+.1f,%+.1f)", event.x, event.y)
        is EvdevNormalizedEvent.TriggerChange -> String.format(java.util.Locale.ROOT, "%s:%.1f", if (event.left) "LT" else "RT", event.value)
        is EvdevNormalizedEvent.ButtonChange -> "${event.button.name}${if (event.down) "↓" else "↑"}"
    }

    private var lastSummaryAt = 0L
    private var lastTargetCheckAt = 0L
    private var lastTargetOk = false
    private var wasTargetForeground = false
    private var gamepadPaused = false
    private var lastInputSummary = ""

    private fun scheduleEngineTick(reader: GamepadReader) {
        val defaultInterval = runtimeConfig?.tickIntervalMs ?: 16L
        val now = SystemClock.uptimeMillis()
        val delayMs = runtime?.nextWorkDelayMs(now, defaultInterval) ?: defaultInterval
        ticking = true
        ticker?.schedule({ tickEngine(reader) }, delayMs, TimeUnit.MILLISECONDS)
    }

    @Synchronized
    private fun tickEngine(reader: GamepadReader) {
        if (reader !== genericReader) return
        ticking = false
        val engine = runtime ?: return
        if (!active || gamepadPaused || !engine.needsTick) return
        val now = SystemClock.uptimeMillis()
        if (!engine.hasWorkDue(now)) {
            scheduleEngineTick(reader)
            return
        }
        val keepRunning = execute {
            val valid = if (now - lastTargetCheckAt <= TARGET_CACHE_MS) lastTargetOk
            else targetValid().also { lastTargetOk = it; lastTargetCheckAt = now }
            if (!valid) {
                if (wasTargetForeground) {
                    wasTargetForeground = false
                    engine.releaseAll()
                    lastInputSummary = "等待游戏前台"
                }
                return@execute false
            }
            wasTargetForeground = true
            if (!engine.tick(now)) {
                Log.w("PadInput", "Single camera/tap tick returned false; keeping session alive")
            }
            true
        }
        if (keepRunning && engine.needsTick) scheduleEngineTick(reader)
    }

    @Synchronized
    private fun onGenericGamepadStopped(reader: GamepadReader, reason: String) {
        if (reader !== genericReader) return
        if (padError.isEmpty()) padError = reason
        releaseAll()
    }

    @Synchronized
    private fun padKey(reader: DualSenseReader, code: Int, down: Boolean): Boolean {
        if (reader !== pad) return false
        if (!active) return true
        return execute {
            if ((down || mixed) && !targetValid()) return@execute false
            if (!PadTouch.isTouch(code)) return@execute it.key(code, down)
            val drag = checkNotNull(gesture)
            if (!drag.change(code, down)) return@execute false
            if (drag.moving && !ticking) schedule(reader)
            true
        }
    }

    private fun schedule(reader: DualSenseReader) {
        ticking = true
        ticker!!.schedule({ tick(reader) }, 16, TimeUnit.MILLISECONDS)
    }

    @Synchronized
    private fun tick(reader: DualSenseReader) {
        if (reader !== pad) return
        ticking = false
        val drag = gesture ?: return
        if (!drag.moving) return
        if (execute { targetValid() && drag.step() }) schedule(reader)
        else padFailed(reader, "滑动中断，已停止映射")
    }

    @Synchronized
    private fun padFailed(reader: DualSenseReader, reason: String) {
        if (reader !== pad) return
        if (padError.isEmpty()) padError = reason
        releaseAll()
    }

    @Synchronized
    override fun menuCursorState(): FloatArray {
        checkCallerAuthorized()
        val rt = runtime ?: return floatArrayOf(0f, 0f, 0f)
        return if (rt.isMenuMode) floatArrayOf(1f, rt.menuCursorX, rt.menuCursorY)
        else floatArrayOf(0f, 0f, 0f)
    }

    @Synchronized
    override fun gamepadError(): String {
        val elapsed = SystemClock.elapsedRealtime() - startedAt
        val legacy = pad
        if (legacy != null && !legacy.ready && elapsed > 5000) {
            padFailed(legacy, "等待手柄超时，请重新连接蓝牙手柄")
        }
        val generic = genericReader
        if (generic != null && !generic.ready && elapsed > 5000) {
            onGenericGamepadStopped(generic, "等待手柄输入节点超时，请确认蓝牙或 USB 手柄已连接")
        }
        return padError
    }

    @Synchronized
    override fun releaseAll(): Int {
        active = false
        lastTargetOk = false
        lastTargetCheckAt = 0L
        wasTargetForeground = false
        gamepadPaused = false
        lastInputSummary = ""
        val reader = pad
        pad = null
        reader?.close()
        val gReader = genericReader
        genericReader = null
        gReader?.close()
        ticker?.shutdownNow()
        ticker = null
        ticking = false
        gesture = null
        fun focused() = execute { targetValid() }
        val activeRuntime = runtime
        runtime = null
        runtimeConfig = null
        if (activeRuntime != null) {
            val ok = execute { activeRuntime.releaseAll() }
            if (!ok) {
                releaseStatus = releaseStatus or ReleaseStatus.TOUCH
            }
        }
        fun releaseTouch(touch: MotionEventBackend) {
            var ok = execute { touch.release() }
            if (!ok && focused()) ok = execute { touch.release() }
            if (!ok) releaseStatus = releaseStatus or ReleaseStatus.TOUCH
        }
        touches?.let(::releaseTouch)
        touches = null
        when (val output = backend) {
            is MotionEventBackend -> releaseTouch(output)
            is KeyEventBackend -> if (!execute { output.releaseWhile(::focused) }) {
                releaseStatus = releaseStatus or ReleaseStatus.KEYS
            }
        }
        if (backend != null && releaseStatus != 0) {
            if (!focused()) releaseStatus = releaseStatus or ReleaseStatus.FOCUS_LOST
            Log.w("PadInput", ReleaseStatus.message(releaseStatus))
        }
        window = null
        backend = null
        runCatching { client?.unlinkToDeath(death, 0) }
        client = null
        return releaseStatus
    }

    override fun destroy() {
        releaseAll()
        exitProcess(0)
    }

    private companion object {
        const val TARGET_CACHE_MS = 80L
    }
}
