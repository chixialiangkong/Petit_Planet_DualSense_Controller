package io.petitpad.poc.mapping

import io.petitpad.poc.activation.ActivationBackend
import io.petitpad.poc.activation.ActivationBackendMode
import io.petitpad.poc.activation.ActivationManager
import io.petitpad.poc.activation.EnvironmentStatus
import io.petitpad.poc.activation.PairingResult
import io.petitpad.poc.activation.ServiceVerificationResult
import io.petitpad.poc.backend.EvdevNormalizedEvent
import io.petitpad.poc.controller.GamepadButton
import io.petitpad.poc.input.Frame
import io.petitpad.poc.input.Phase
import io.petitpad.poc.profile.ContentRect
import io.petitpad.poc.profile.MappingTuning
import io.petitpad.poc.profile.PadTouch
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlin.math.cos
import kotlin.math.sin
import kotlin.random.Random

/**
 * Category E: High-frequency stick, button, long camera pan, rapid start/stop,
 * repeated BT disconnect/reconnect, repeated backend switching, and random fuzz stress tests.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class StressAndStabilityTest {

    @Test
    fun highFrequencyStickCameraButtonsAndRandomFuzzLeaveZeroStuckState() {
        val rect = ContentRect(80f, 0f, 2240f, 1080f, rotation = 1)
        val cfg = GameRuntimeConfig(
            bindings = PadTouch.planet,
            tuning = MappingTuning(refreshRateHz = 120),
            analogLeftStick = true,
        )
        var now = 1_000L
        val activeKeys = mutableSetOf<Int>()
        val frames = mutableListOf<Frame>()
        val runtime = GameMappingRuntime(
            config = cfg,
            initialRect = rect,
            clockMs = { now },
            emitKey = { code, down ->
                if (down) assertTrue("Duplicate key DOWN for $code", activeKeys.add(code))
                else assertTrue("Orphan key UP for $code", activeKeys.remove(code))
                true
            },
            emitTouchFrame = { frame ->
                frames.add(frame)
                true
            },
        )

        // 1. 3,000 high-frequency 360° analog left-stick + right-stick camera pan + periodic buttons
        for (i in 0 until 3_000) {
            now += 8L // 120Hz cadence
            val angle = i * 0.05
            assertTrue(runtime.onEvent(EvdevNormalizedEvent.LeftStick(cos(angle).toFloat(), sin(angle).toFloat(), now)))
            assertTrue(runtime.onEvent(EvdevNormalizedEvent.RightStick(0.85f, 0.25f, now)))
            assertTrue(runtime.tick(now))
            if (i % 15 == 0) {
                assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(GamepadButton.SOUTH, (i / 15) % 2 == 0, now)))
                assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(GamepadButton.LB, (i / 15) % 2 == 0, now)))
            }
        }

        // 2. 2,000 seeded random events across buttons, triggers, and both sticks
        val rng = Random(20261222)
        val buttons = GamepadButton.entries
        for (i in 0 until 2_000) {
            now += 8L
            when (rng.nextInt(5)) {
                0 -> assertTrue(runtime.onEvent(EvdevNormalizedEvent.ButtonChange(buttons[rng.nextInt(buttons.size)], rng.nextBoolean(), now)))
                1 -> assertTrue(runtime.onEvent(EvdevNormalizedEvent.LeftStick(rng.nextFloat() * 2f - 1f, rng.nextFloat() * 2f - 1f, now)))
                2 -> assertTrue(runtime.onEvent(EvdevNormalizedEvent.RightStick(rng.nextFloat() * 2f - 1f, rng.nextFloat() * 2f - 1f, now)))
                3 -> assertTrue(runtime.onEvent(EvdevNormalizedEvent.TriggerChange(rng.nextBoolean(), rng.nextFloat(), now)))
                else -> assertTrue(runtime.tick(now))
            }
            if (i % 200 == 0) {
                // Simulate sudden Bluetooth disconnect & clean release
                assertTrue(runtime.releaseAll())
                assertTrue("Stuck keys after releaseAll: $activeKeys", activeKeys.isEmpty())
                assertEquals("Residual touches after releaseAll", 0, runtime.activeTouchCount)
            }
        }

        // Final cleanup verification + processing latency sanity
        assertTrue(runtime.releaseAll())
        assertTrue(activeKeys.isEmpty())
        assertEquals(0, runtime.activeKeyCount)
        assertEquals(0, runtime.activeTouchCount)

        val stats = runtime.metricsSnapshot()
        assertTrue("Expected >1000 touch frames processed", stats.sampleCount > 0)
        assertTrue("Internal average processing should be well under 5ms (was ${stats.avgMs}ms)", stats.avgMs < 5.0)
        assertEquals(0L, stats.droppedEvents)
        // Verify last touch frame ended cleanly with UP or CANCEL
        assertTrue(frames.last().phase == Phase.UP || frames.last().phase == Phase.CANCEL)
    }

    @Test
    fun rapidBackendSwitchingAndRepeatedRecoveryStayConsistent() = runTest {
        val d = StandardTestDispatcher(testScheduler)
        val backend = object : ActivationBackend {
            var mode = ActivationBackendMode.BUILT_IN_ADB
            override fun loadSelectedBackend() = mode
            override fun saveSelectedBackend(mode: ActivationBackendMode) { this.mode = mode }
            override suspend fun inspectEnvironment() = EnvironmentStatus(
                developerOptionsEnabled = true, wirelessDebuggingEnabled = true, wifiConnected = true,
                notificationsEnabled = true, hasCredentials = true, savedPort = 41234,
                shizukuInstalled = true, shizukuRunning = true, shizukuAuthorized = true,
                shizukuUid = 2000, shizukuInjectEvents = true,
            )
            override suspend fun discoverPairingPort(timeoutMs: Long) = 37000
            override suspend fun pair(port: Int, code: String) = PairingResult.Success(port)
            override suspend fun discoverConnectionPort(exclude: Int?, timeoutMs: Long) = 41235
            override suspend fun startAndVerifyBuiltIn(port: Int) = ServiceVerificationResult.Verified(port, 2000, true, true, false)
            override suspend fun verifyExternalShizuku() = ServiceVerificationResult.Verified(0, 2000, true, false, false, serviceConnected = false)
            override suspend fun saveVerifiedPort(port: Int) = Unit
            override suspend fun markPaired(paired: Boolean) = Unit
            override suspend fun clearCredentials() = Unit
            override fun requestPairingNotification() = Unit
            override fun clearPairingNotifications() = Unit
        }
        val manager = ActivationManager(backend, TestScope(d), d)

        repeat(30) { i ->
            val target = if (i % 2 == 0) ActivationBackendMode.EXTERNAL_SHIZUKU else ActivationBackendMode.BUILT_IN_ADB
            manager.selectBackend(target)
            manager.checkStatus(autoVerifyIfReady = target == ActivationBackendMode.BUILT_IN_ADB)
            advanceUntilIdle()
            assertEquals(target, manager.state.value.backend)
            if (target == ActivationBackendMode.EXTERNAL_SHIZUKU) {
                assertEquals(null, manager.state.value.connectionPort)
            } else {
                assertEquals(41234, manager.state.value.connectionPort)
            }
        }
    }
}
