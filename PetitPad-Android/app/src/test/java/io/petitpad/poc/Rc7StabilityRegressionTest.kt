package io.petitpad.poc

import android.view.KeyEvent
import io.petitpad.poc.backend.EngineCapabilityNotifier
import io.petitpad.poc.backend.EvdevNormalizedEvent
import io.petitpad.poc.backend.ForegroundGameMonitor
import io.petitpad.poc.backend.GamepadTargetSpec
import io.petitpad.poc.backend.PadProbeService
import io.petitpad.poc.backend.UsageStatsHelper
import io.petitpad.poc.controller.BindingStatus
import io.petitpad.poc.controller.ControllerBindingManager
import io.petitpad.poc.controller.GamepadButton
import io.petitpad.poc.controller.HapticsConfig
import io.petitpad.poc.controller.HapticsEventKind
import io.petitpad.poc.controller.HapticsManager
import io.petitpad.poc.controller.HapticsOutcome
import io.petitpad.poc.controller.HapticsVibratorBackend
import io.petitpad.poc.input.Frame
import io.petitpad.poc.mapping.GameMappingRuntime
import io.petitpad.poc.mapping.GameRuntimeConfig
import io.petitpad.poc.profile.ContentRect
import io.petitpad.poc.profile.PadBindings
import io.petitpad.poc.profile.PadButton
import io.petitpad.poc.touch.AccessibilityGestureScheduler
import io.petitpad.poc.touch.GestureStrokeBridge
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class Rc7StabilityRegressionTest {

    private data class FakeStroke(
        val id: Int,
        val startX: Float,
        val startY: Float,
        val endX: Float,
        val endY: Float,
        val durationMs: Long,
        val willContinue: Boolean,
        val parentId: Int?,
    )

    private class FakeGestureBridge : GestureStrokeBridge<FakeStroke> {
        private var nextId = 1
        val dispatchedBatches = mutableListOf<List<FakeStroke>>()
        var pendingCallback: ((Boolean) -> Unit)? = null
        var concurrentDispatchDetected = false

        override fun createStroke(
            startX: Float,
            startY: Float,
            endX: Float,
            endY: Float,
            durationMs: Long,
            willContinue: Boolean,
        ): FakeStroke = FakeStroke(nextId++, startX, startY, endX, endY, durationMs, willContinue, parentId = null)

        override fun continueStroke(
            prev: FakeStroke,
            startX: Float,
            startY: Float,
            endX: Float,
            endY: Float,
            durationMs: Long,
            willContinue: Boolean,
        ): FakeStroke {
            assertEquals("Continuation startX must match previous endX", prev.endX, startX, 0.001f)
            assertEquals("Continuation startY must match previous endY", prev.endY, startY, 0.001f)
            return FakeStroke(nextId++, startX, startY, endX, endY, durationMs, willContinue, parentId = prev.id)
        }

        override fun dispatch(strokes: List<FakeStroke>, onResult: (Boolean) -> Unit): Boolean {
            if (pendingCallback != null) concurrentDispatchDetected = true
            dispatchedBatches.add(strokes)
            pendingCallback = onResult
            return true
        }

        fun completeCurrent(completed: Boolean = true) {
            val cb = pendingCallback ?: return
            pendingCallback = null
            cb(completed)
        }
    }

    // ---- Test 1: DOWN -> UP -> DOWN rapid re-press dispatched strictly in order without merging ----

    @Test
    fun accessibilityGestureSchedulerPreservesRapidDownUpDownWithoutMergingAcrossBoundaries() {
        val bridge = FakeGestureBridge()
        val scheduler = AccessibilityGestureScheduler(bridge, segmentMs = 24L)

        // Initial DOWN -> Batch 1 in flight (fresh stroke, parentId == null, willContinue == true)
        scheduler.setContact(slotId = 5, x = 500f, y = 600f, pressed = true)
        assertEquals(1, bridge.dispatchedBatches.size)
        val batch1 = bridge.dispatchedBatches[0].single()
        assertNull("First DOWN must be a brand-new stroke", batch1.parentId)
        assertTrue(batch1.willContinue)

        // Rapid UP -> DOWN while Batch 1 is still in flight
        scheduler.setContact(slotId = 5, x = 500f, y = 600f, pressed = false)
        scheduler.setContact(slotId = 5, x = 520f, y = 620f, pressed = true)
        // Multiple consecutive MOVEs after second DOWN may coalesce to latest coordinate
        scheduler.setContact(slotId = 5, x = 530f, y = 630f, pressed = true)
        scheduler.setContact(slotId = 5, x = 540f, y = 640f, pressed = true)
        assertFalse(bridge.concurrentDispatchDetected)

        // Complete Batch 1 -> Batch 2 MUST be an explicit UP finishing Batch 1 (willContinue == false)
        bridge.completeCurrent(true)
        assertEquals(2, bridge.dispatchedBatches.size)
        val batch2 = bridge.dispatchedBatches[1].single()
        assertEquals("UP must continue Batch 1 stroke", batch1.id, batch2.parentId)
        assertFalse("UP must close the stroke with willContinue=false", batch2.willContinue)

        // Complete Batch 2 -> Batch 3 MUST be a brand-new DOWN (parentId == null, NOT a MOVE!)
        bridge.completeCurrent(true)
        assertEquals(3, bridge.dispatchedBatches.size)
        val batch3 = bridge.dispatchedBatches[2].single()
        assertNull("Second DOWN must NOT become a MOVE continuing old stroke", batch3.parentId)
        assertTrue("Second DOWN must open a continuing stroke", batch3.willContinue)
        assertEquals(520f, batch3.startX, 0.01f)
        assertEquals(620f, batch3.startY, 0.01f)

        // Complete Batch 3 -> Batch 4 carries the coalesced latest MOVE (540, 640)
        bridge.completeCurrent(true)
        assertEquals(4, bridge.dispatchedBatches.size)
        val batch4 = bridge.dispatchedBatches[3].single()
        assertEquals(batch3.id, batch4.parentId)
        assertTrue(batch4.willContinue)
        assertEquals(540f, batch4.endX, 0.01f)
        assertEquals(640f, batch4.endY, 0.01f)
    }

    // ---- Test 2: onCancelled() clears activeSystemPointers and immediately re-dispatches DOWN for desiredPointers ----

    @Test
    fun accessibilityGestureSchedulerRecoversImmediatelyAfterOnCancelled() {
        val bridge = FakeGestureBridge()
        val scheduler = AccessibilityGestureScheduler(bridge, segmentMs = 24L)

        // Hold two pointers (left stick + camera)
        scheduler.setContact(slotId = 0, x = 300f, y = 800f, pressed = true)
        scheduler.setContact(slotId = 1, x = 1500f, y = 500f, pressed = true)
        bridge.completeCurrent(true) // finishes Batch 1 (slot 0) -> starts Batch 2 (slot 0 + slot 1)
        bridge.completeCurrent(true) // finishes Batch 2 -> both pointers are now open on system
        assertEquals(2, scheduler.desiredPointerCount)
        assertEquals(2, scheduler.activeSystemPointerCount)
        val batchesBeforeCancel = bridge.dispatchedBatches.size

        // Simulate Android system invoking onCancelled()
        bridge.completeCurrent(false)

        // activeSystemPointers must be cleared immediately, and recovery DOWN batch dispatched immediately
        assertEquals(0, scheduler.activeSystemPointerCount)
        assertEquals(2, scheduler.desiredPointerCount)
        assertEquals(batchesBeforeCancel + 1, bridge.dispatchedBatches.size)
        val recoveryBatch = bridge.dispatchedBatches.last()
        assertEquals(2, recoveryBatch.size)
        assertTrue("All recovery strokes must be brand-new DOWN strokes", recoveryBatch.all { it.parentId == null })
        assertTrue("All recovery strokes must stay open", recoveryBatch.all { it.willContinue })

        // Once recovery batch completes, system pointers are restored to 2
        bridge.completeCurrent(true)
        assertEquals(2, scheduler.activeSystemPointerCount)

        // releaseAll() explicitly dispatches UP (willContinue = false) for all pointers
        scheduler.releaseAll()
        assertEquals(0, scheduler.desiredPointerCount)
        bridge.completeCurrent(true) // finishes currently in-flight batch -> triggers queued UP batch
        val releaseBatch = bridge.dispatchedBatches.last()
        assertEquals(2, releaseBatch.size)
        assertTrue("releaseAll() must explicitly close every stroke with willContinue=false", releaseBatch.all { !it.willContinue })
        bridge.completeCurrent(true)
        assertEquals(0, scheduler.activeSystemPointerCount)
        assertFalse(scheduler.isInFlight)
    }

    // ---- Test 3: Accessibility engine emitKey returns false and triggers debounced EngineCapabilityNotifier ----

    @Test
    fun accessibilityKeyEmissionReturnsFalseAndDebouncesCapabilityHint() {
        var nowMs = 10_000L
        val notifications = mutableListOf<Pair<Int, String>>()
        val notifier = EngineCapabilityNotifier(
            cooldownMs = 3_200L,
            clockMs = { nowMs },
            onNotify = { code, msg -> notifications.add(code to msg) },
        )

        val cfg = GameRuntimeConfig(
            bindings = PadBindings().assign(PadButton.CROSS, KeyEvent.KEYCODE_SPACE),
            targetSpec = GamepadTargetSpec(),
        )
        val frames = mutableListOf<Frame>()
        val runtime = GameMappingRuntime(
            config = cfg,
            initialRect = ContentRect(0f, 0f, 2400f, 1080f),
            clockMs = { nowMs },
            emitKey = { code, down ->
                notifier.onUnsupportedKeyAttempt(code, down)
                false
            },
            emitTouchFrame = { frames.add(it); true },
            supportsKeyEmission = false,
        )
        assertFalse(runtime.supportsKeyEmission)

        // First press (isDown == true) -> emitKey returns false, triggers 1 notification
        assertFalse(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(GamepadButton.SOUTH, true, nowMs)))
        assertEquals(1, notifications.size)
        assertEquals(KeyEvent.KEYCODE_SPACE, notifications.first().first)
        assertEquals(0, runtime.activeKeyCount)

        // Release (isDown == false) -> never triggers notification
        nowMs += 50L
        runtime.onEvent(EvdevNormalizedEvent.ButtonChange(GamepadButton.SOUTH, false, nowMs))
        assertEquals(1, notifications.size)

        // Second press within 3200ms cooldown -> still returns false, debounced (no second notification)
        nowMs += 1_500L
        assertFalse(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(GamepadButton.SOUTH, true, nowMs)))
        assertEquals(1, notifications.size)
        runtime.onEvent(EvdevNormalizedEvent.ButtonChange(GamepadButton.SOUTH, false, nowMs + 20L))

        // Press after cooldown elapsed (>= 3200ms since first notification) -> triggers second notification
        nowMs += 2_000L
        assertFalse(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(GamepadButton.SOUTH, true, nowMs)))
        assertEquals(2, notifications.size)
        assertNotNull(notifications[1].second)
    }

    // ---- Test 4: ForegroundGameMonitor handles launcher exit + releaseAll and ignores transient system packages ----

    @Test
    fun foregroundGameMonitorTriggersReleaseOnLauncherAndIgnoresTransientSystemPackages() {
        val bridge = FakeGestureBridge()
        val scheduler = AccessibilityGestureScheduler(bridge, segmentMs = 24L)
        var usageForegroundPkg: String? = "com.miHoYo.Planet"
        val transitions = mutableListOf<Pair<Boolean, String?>>()

        val monitor = ForegroundGameMonitor(
            initialTargetPackage = "com.miHoYo.Planet",
            pollIntervalMs = 1_000L,
            queryUsageStatsForegroundPackage = { usageForegroundPkg },
            onTargetStateChanged = { isTarget, pkg ->
                transitions.add(isTarget to pkg)
                if (!isTarget) {
                    scheduler.releaseAll()
                }
            },
        )
        monitor.configure("com.miHoYo.Planet", initiallyActive = true)
        assertTrue(monitor.isGameActive())

        // Start a touch gesture while in target game
        scheduler.setContact(slotId = 0, x = 350f, y = 800f, pressed = true)
        bridge.completeCurrent(true)
        assertEquals(1, scheduler.desiredPointerCount)
        assertEquals(1, scheduler.activeSystemPointerCount)

        // Volume bar / notification shade (`com.android.systemui`) and IME MUST NOT trigger focus loss
        assertTrue(monitor.onAccessibilityWindowChanged("com.android.systemui"))
        assertTrue(monitor.onAccessibilityWindowChanged("com.google.android.inputmethod.latin"))
        assertTrue(monitor.onAccessibilityWindowChanged("com.sohu.inputmethod.sogou"))
        assertTrue(monitor.isGameActive())
        assertTrue("No false focus-loss transitions expected", transitions.isEmpty())
        assertEquals(1, scheduler.desiredPointerCount)

        // User swipes home to launcher -> immediate callback isTargetGame=false + scheduler.releaseAll()!
        assertFalse(monitor.onAccessibilityWindowChanged("com.android.launcher3"))
        assertFalse(monitor.isGameActive())
        assertEquals(listOf(false to "com.android.launcher3"), transitions)
        assertEquals(0, scheduler.desiredPointerCount)
        bridge.completeCurrent(true) // finishes in-flight batch -> dispatches explicit UP
        val upBatch = bridge.dispatchedBatches.last()
        assertFalse("releaseAll() must dispatch UP on leaving game", upBatch.single().willContinue)

        // GameMappingRuntime touch gate blocks active touch dispatch while game is not foreground
        val frames = mutableListOf<Frame>()
        val runtime = GameMappingRuntime(
            config = GameRuntimeConfig(
                bindings = PadBindings(),
                analogLeftStick = true,
            ),
            initialRect = ContentRect(0f, 0f, 2400f, 1080f),
            clockMs = { 100L },
            emitKey = { _, _ -> false },
            emitTouchFrame = { frames.add(it); true },
            supportsKeyEmission = false,
            isForegroundGameActive = { monitor.isGameActive() },
        )
        assertFalse(runtime.onEvent(EvdevNormalizedEvent.LeftStick(0.9f, 0f, 100L)))
        assertTrue("No touch frames may be emitted when game is not foreground", frames.isEmpty())

        // Fallback UsageStats polling detects return to game, and then detects switching to another app
        usageForegroundPkg = "com.miHoYo.Planet"
        assertTrue(monitor.pollFallback())
        assertTrue(monitor.isGameActive())
        usageForegroundPkg = "com.miui.home"
        assertFalse(monitor.pollFallback())
        assertFalse(monitor.isGameActive())

        // Verify dumpsys window focused-package parser helper
        val sampleDumpsys = "  mCurrentFocus=Window{a1b2c3 u0 com.miHoYo.Planet/com.miHoYo.PlanetActivity}"
        assertEquals("com.miHoYo.Planet", UsageStatsHelper.parseDumpsysFocusedPackage(sampleDumpsys))
    }

    // ---- Bonus Step 4 test: Menu mode isolates analog triggers (LT/RT) and notifies cursor overlay ----

    @Test
    fun menuModeIsolatesAnalogTriggersAndUpdatesVirtualCursorOverlay() {
        var now = 200L
        val frames = mutableListOf<Frame>()
        val cursorUpdates = mutableListOf<Triple<Boolean, Float, Float>>()
        val runtime = GameMappingRuntime(
            config = GameRuntimeConfig.fromProfile(io.petitpad.poc.profile.GameProfile.planet(), GamepadTargetSpec()),
            initialRect = ContentRect(0f, 0f, 2400f, 1080f),
            clockMs = { now },
            emitKey = { _, _ -> true },
            emitTouchFrame = { frames.add(it); true },
            onMenuCursorChanged = { visible, x, y -> cursorUpdates.add(Triple(visible, x, y)) },
        )

        // Enter menu mode via R3 -> cursor becomes visible
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(GamepadButton.R3, true, now)))
        assertTrue(runtime.isMenuMode)
        assertTrue(cursorUpdates.last().first)

        // Pull RT and LT analog triggers in menu mode -> MUST be completely intercepted (zero gameplay tool touch!)
        frames.clear()
        now += 20L
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.TriggerChange(left = false, value = 1.0f, timestampMs = now)))
        assertTrue(runtime.onEvent(EvdevNormalizedEvent.TriggerChange(left = true, value = 1.0f, timestampMs = now + 10L)))
        assertTrue("Analog triggers must be intercepted in menu mode", frames.isEmpty())

        // Exit menu mode via exitMenuMode() -> hides cursor cleanly
        assertTrue(runtime.exitMenuMode())
        assertFalse(runtime.isMenuMode)
        assertFalse(cursorUpdates.last().first)
    }

    // ---- Step 5 test: Shared HapticsManager config, intensity scaling, 45ms debounce & JSON round-trip ----

    @Test
    fun hapticsManagerRespectsConfigIntensityAnd45msDebounceAndJsonRoundTrip() {
        var elapsed = 1_000L
        val pulses = mutableListOf<Pair<Long, Int>>()
        val backend = object : HapticsVibratorBackend {
            override fun isAvailable(): Boolean = true
            override fun hasAmplitudeControl(): Boolean = true
            override fun vibrateOneShot(durationMs: Long, amplitude: Int): Boolean {
                pulses.add(durationMs to amplitude)
                return true
            }
        }
        val manager = HapticsManager(
            initialConfig = HapticsConfig(enabled = true, intensity = 0.5f, minCooldownMs = 45L),
            debounceMs = 45L,
            clockMs = { elapsed },
            backend = backend,
        )

        // First trigger fires
        assertEquals(HapticsOutcome.TRIGGERED_CONTROLLER, manager.trigger(HapticsEventKind.TOOL))
        assertEquals(1, pulses.size)
        assertEquals(HapticsManager.computeScaledAmplitude(0.5f), pulses.last().second)

        // Within 45ms debounce -> throttled
        elapsed += 30L
        assertEquals(HapticsOutcome.THROTTLED, manager.trigger(HapticsEventKind.BUTTON))
        assertEquals(1, pulses.size)

        // After 45ms -> triggers with updated intensity
        elapsed += 20L
        manager.updateConfig(HapticsConfig(enabled = true, intensity = 1.0f))
        assertEquals(HapticsOutcome.TRIGGERED_CONTROLLER, manager.trigger(HapticsEventKind.CONFIRM))
        assertEquals(2, pulses.size)
        assertEquals(255, pulses.last().second)

        // Disabled config -> never vibrates
        elapsed += 100L
        manager.updateConfig(HapticsConfig(enabled = false, intensity = 1.0f))
        assertEquals(HapticsOutcome.DISABLED, manager.trigger(HapticsEventKind.MENU))
        assertEquals(2, pulses.size)

        // Verify GameRuntimeConfig wire JSON preserves haptics settings for Wireless ADB/Shizuku engine
        val base = GameRuntimeConfig.fromProfile(
            io.petitpad.poc.profile.GameProfile.planet().copy(
                tuning = io.petitpad.poc.profile.GameProfile.planet().tuning.copy(
                    hapticsEnabled = false,
                    hapticsIntensity = 0.35f,
                ),
            ),
            GamepadTargetSpec(),
        )
        val roundTripped = GameRuntimeConfig.fromJson(base.toJson())
        assertFalse(roundTripped.tuning.hapticsEnabled)
        assertEquals(0.35f, roundTripped.tuning.hapticsIntensity, 0.001f)
    }

    // ---- Test 5: ControllerBindingManager prevents same-model hijack & restores slot across deviceId change ----

    @Test
    fun controllerBindingManagerPreventsSameModelHijackAndRestoresOriginalSlotOnReconnect() {
        var releaseAllCalls = 0
        val manager = ControllerBindingManager(
            maxSlots = 1,
            onControllerDisconnected = { releaseAllCalls++ },
        )

        // Controller A binds to slot 0 (Sony DualSense VID=0x054C, PID=0x0CE6)
        val slotA = manager.bind(
            descriptor = "bt:AA:BB:CC:DD:EE:01",
            deviceId = 10,
            vendorId = 0x054C,
            productId = 0x0CE6,
            name = "DualSense Wireless Controller",
        )
        assertNotNull(slotA)
        assertEquals(0, slotA!!.slotIndex)
        assertEquals(BindingStatus.CONNECTED, slotA.status)
        assertTrue(manager.isDeviceAllowed(10))
        assertEquals(0, manager.resolveSlot(10))

        // Same-model Controller B (identical VID/PID, different descriptor) attempts to connect -> REJECTED!
        val hijackWhileConnected = manager.onDeviceAdded(
            descriptor = "bt:AA:BB:CC:DD:EE:02",
            deviceId = 11,
            vendorId = 0x054C,
            productId = 0x0CE6,
            name = "DualSense Wireless Controller",
        )
        assertNull("Same-model second controller must NOT hijack occupied slot", hijackWhileConnected)
        assertFalse("Unbound controller B must be rejected at O(1) deviceId gate", manager.isDeviceAllowed(11))
        assertTrue("Original controller A remains active", manager.isDeviceAllowed(10))

        // Controller A disconnects -> slot preserved as DISCONNECTED & triggers releaseAll callback
        val disconnected = manager.onDeviceRemoved(10)
        assertNotNull(disconnected)
        assertEquals(BindingStatus.DISCONNECTED, disconnected!!.status)
        assertNull(disconnected.deviceId)
        assertEquals(1, releaseAllCalls)
        assertFalse(manager.isDeviceAllowed(10))

        // Same-model Controller B tries to steal disconnected slot 0 -> STILL REJECTED!
        val hijackWhileDisconnected = manager.onDeviceAdded(
            descriptor = "bt:AA:BB:CC:DD:EE:02",
            deviceId = 12,
            vendorId = 0x054C,
            productId = 0x0CE6,
            name = "DualSense Wireless Controller",
        )
        assertNull("Same-model second controller must NOT steal persistently bound disconnected slot", hijackWhileDisconnected)
        assertFalse(manager.isDeviceAllowed(12))

        // Controller A reconnects with a BRAND-NEW Android deviceId (25) -> restores original slot 0!
        val restored = manager.onDeviceAdded(
            descriptor = "bt:AA:BB:CC:DD:EE:01",
            deviceId = 25,
            vendorId = 0x054C,
            productId = 0x0CE6,
            name = "DualSense Wireless Controller",
        )
        assertNotNull(restored)
        assertEquals(0, restored!!.slotIndex)
        assertEquals(25, restored.deviceId)
        assertEquals(BindingStatus.CONNECTED, restored.status)
        assertTrue(manager.isDeviceAllowed(25))
        assertFalse("Old deviceId 10 must no longer be routed", manager.isDeviceAllowed(10))
    }

    // ---- Test 6: Key repeat filter order passes through unmapped keys and consumes mapped key repeats ----

    @Test
    fun keyRepeatFilteringPassesUnmappedKeysAndConsumesMappedKeyRepeats() {
        val bindingManager = ControllerBindingManager(maxSlots = 1)
        bindingManager.bind(
            descriptor = "bt:11:22:33:44:55:66",
            deviceId = 42,
            vendorId = 0x045E,
            productId = 0x0B13,
            name = "Xbox Wireless Controller",
        )

        val emittedKeys = mutableListOf<Pair<Int, Boolean>>()
        val cfg = GameRuntimeConfig(
            // Map ONLY CROSS -> SPACE; leave other keys/buttons unmapped
            bindings = PadBindings().assign(PadButton.CROSS, KeyEvent.KEYCODE_SPACE),
            targetSpec = GamepadTargetSpec(),
        )
        val runtime = GameMappingRuntime(
            config = cfg,
            initialRect = ContentRect(0f, 0f, 2400f, 1080f),
            clockMs = { 500L },
            emitKey = { code, down -> emittedKeys.add(code to down); true },
            emitTouchFrame = { true },
            supportsKeyEmission = true,
        )

        // 1) Non-gamepad system key (e.g., Volume Up) with repeatCount > 0 -> MUST return false (pass through)
        assertFalse(
            PadProbeService.filterAndDispatchKeyEvent(
                deviceId = 42,
                keyCode = KeyEvent.KEYCODE_VOLUME_UP,
                action = KeyEvent.ACTION_DOWN,
                repeatCount = 4,
                swapNintendo = false,
                nowMs = 500L,
                bindingManager = bindingManager,
                runtime = runtime,
                isForegroundActive = true,
                isPaused = false,
            ),
        )

        // 2) Unmapped gamepad button (KEYCODE_BUTTON_MODE / GUIDE) with repeatCount > 0 -> MUST return false (pass through)
        assertFalse(
            PadProbeService.filterAndDispatchKeyEvent(
                deviceId = 42,
                keyCode = KeyEvent.KEYCODE_BUTTON_MODE,
                action = KeyEvent.ACTION_DOWN,
                repeatCount = 3,
                swapNintendo = false,
                nowMs = 510L,
                bindingManager = bindingManager,
                runtime = runtime,
                isForegroundActive = true,
                isPaused = false,
            ),
        )

        // 3) Mapped button from an UNBOUND controller (deviceId = 99) with repeatCount > 0 -> MUST return false
        assertFalse(
            PadProbeService.filterAndDispatchKeyEvent(
                deviceId = 99,
                keyCode = KeyEvent.KEYCODE_BUTTON_A,
                action = KeyEvent.ACTION_DOWN,
                repeatCount = 2,
                swapNintendo = false,
                nowMs = 520L,
                bindingManager = bindingManager,
                runtime = runtime,
                isForegroundActive = true,
                isPaused = false,
            ),
        )
        assertTrue(emittedKeys.isEmpty())

        // 4) Mapped button from BOUND controller: initial ACTION_DOWN (repeatCount == 0) dispatches & returns true
        assertTrue(
            PadProbeService.filterAndDispatchKeyEvent(
                deviceId = 42,
                keyCode = KeyEvent.KEYCODE_BUTTON_A,
                action = KeyEvent.ACTION_DOWN,
                repeatCount = 0,
                swapNintendo = false,
                nowMs = 530L,
                bindingManager = bindingManager,
                runtime = runtime,
                isForegroundActive = true,
                isPaused = false,
            ),
        )
        assertEquals(listOf(KeyEvent.KEYCODE_SPACE to true), emittedKeys)

        // 5) Mapped button auto-repeat (ACTION_DOWN, repeatCount > 0) -> returns true (consumed) WITHOUT re-emitting!
        assertTrue(
            PadProbeService.filterAndDispatchKeyEvent(
                deviceId = 42,
                keyCode = KeyEvent.KEYCODE_BUTTON_A,
                action = KeyEvent.ACTION_DOWN,
                repeatCount = 5,
                swapNintendo = false,
                nowMs = 540L,
                bindingManager = bindingManager,
                runtime = runtime,
                isForegroundActive = true,
                isPaused = false,
            ),
        )
        assertEquals("Repeat event must be consumed without duplicate key emission", 1, emittedKeys.size)

        // 6) Mapped button ACTION_UP releases cleanly & returns true
        assertTrue(
            PadProbeService.filterAndDispatchKeyEvent(
                deviceId = 42,
                keyCode = KeyEvent.KEYCODE_BUTTON_A,
                action = KeyEvent.ACTION_UP,
                repeatCount = 0,
                swapNintendo = false,
                nowMs = 550L,
                bindingManager = bindingManager,
                runtime = runtime,
                isForegroundActive = true,
                isPaused = false,
            ),
        )
        assertEquals(listOf(KeyEvent.KEYCODE_SPACE to true, KeyEvent.KEYCODE_SPACE to false), emittedKeys)
    }
}
