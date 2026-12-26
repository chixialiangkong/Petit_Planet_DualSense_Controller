package io.petitpad.poc.activation

import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

@OptIn(ExperimentalCoroutinesApi::class)
class ActivationManagerTest {

    private class FakeBackend : ActivationBackend {
        var env = EnvironmentStatus(
            developerOptionsEnabled = true,
            wirelessDebuggingEnabled = true,
            wifiConnected = true,
            notificationsEnabled = true,
            hasCredentials = false,
            savedPort = null,
            shizukuInstalled = false,
            shizukuRunning = false,
            shizukuAuthorized = false,
            shizukuUid = null,
            shizukuInjectEvents = null,
        )
        var pairingPort: Int? = 37123
        var connectPort: Int? = 42123
        var pairCalls = 0
        var lastPairedCode: String? = null
        var verifyCalls = 0
        var pairHandler: suspend (Int, String) -> PairingResult = { port, _ -> PairingResult.Success(port) }
        var verifyHandler: suspend (Int) -> ServiceVerificationResult = { port ->
            ServiceVerificationResult.Verified(port, uid = 2000, permissionGranted = true, inputReady = true, touchReady = true)
        }
        var discoverConnectHandler: suspend (Int?) -> Int? = { connectPort }
        var notificationsCleared = 0

        override suspend fun inspectEnvironment(): EnvironmentStatus = env
        override suspend fun discoverPairingPort(timeoutMs: Long): Int? = pairingPort
        override suspend fun pair(port: Int, code: String): PairingResult {
            pairCalls++
            lastPairedCode = code
            val res = pairHandler(port, code)
            if (res is PairingResult.Success) env = env.copy(hasCredentials = true)
            return res
        }

        override suspend fun discoverConnectionPort(exclude: Int?, timeoutMs: Long): Int? = discoverConnectHandler(exclude)
        override suspend fun startAndVerifyBuiltIn(port: Int): ServiceVerificationResult {
            verifyCalls++
            return verifyHandler(port)
        }

        override suspend fun verifyExternalShizuku(): ServiceVerificationResult =
            if (env.shizukuAuthorized && env.shizukuUid == 2000 && env.shizukuInjectEvents == true) {
                ServiceVerificationResult.Verified(0, 2000, true, true, true)
            } else {
                ServiceVerificationResult.Failure("Shizuku 未授权", permissionDenied = true)
            }

        override suspend fun saveVerifiedPort(port: Int) {
            env = env.copy(hasCredentials = true, savedPort = port)
        }

        override suspend fun markPaired(paired: Boolean) {
            env = env.copy(hasCredentials = paired)
        }

        override suspend fun clearCredentials() {
            env = env.copy(hasCredentials = false, savedPort = null)
        }

        override fun requestPairingNotification() = Unit
        override fun clearPairingNotifications() {
            notificationsCleared++
        }
    }

    @Test
    fun fullPairingAndActivationEmitsExactTwoSuccessEventsOnlyOnRealSuccess() = runTest {
        val dispatcher = StandardTestDispatcher(testScheduler)
        val backend = FakeBackend()
        val manager = ActivationManager(backend, TestScope(dispatcher), dispatcher)
        val events = mutableListOf<ActivationEvent>()
        val collectJob = launch(dispatcher) { manager.events.collect { events.add(it) } }
        advanceUntilIdle()

        // 1. Leading zero code preserved and real pairing succeeds
        assertTrue(manager.submitPairingCode("001234"))
        advanceUntilIdle()
        assertEquals("001234", backend.lastPairedCode)
        assertEquals(ActivationState.PAIRED, manager.state.value.state)
        assertEquals(1, backend.notificationsCleared)
        assertEquals(listOf(ActivationEvent.ShowPairingSuccess), events)

        // 2. Activate service -> verifies UID/permission/input/touch -> emits ActivationSuccess once
        assertTrue(manager.activateService())
        advanceUntilIdle()
        assertEquals(ActivationState.ACTIVE, manager.state.value.state)
        assertTrue(manager.state.value.isReady)
        assertEquals(listOf(ActivationEvent.ShowPairingSuccess, ActivationEvent.ShowActivationSuccess), events)

        collectJob.cancel()
    }

    @Test
    fun failedPairingAndInvalidCodeNeverEmitPairingSuccess() = runTest {
        val dispatcher = StandardTestDispatcher(testScheduler)
        val backend = FakeBackend().apply {
            pairHandler = { _, _ -> PairingResult.Failure("配对码已过期", codeInvalidOrExpired = true) }
        }
        val manager = ActivationManager(backend, TestScope(dispatcher), dispatcher)
        val events = mutableListOf<ActivationEvent>()
        val collectJob = launch(dispatcher) { manager.events.collect { events.add(it) } }
        advanceUntilIdle()

        manager.submitPairingCode("12345") // invalid length
        advanceUntilIdle()
        assertEquals(0, backend.pairCalls)
        assertTrue(events.none { it is ActivationEvent.ShowPairingSuccess })

        manager.submitPairingCode("009876") // real pair fails
        advanceUntilIdle()
        assertEquals(1, backend.pairCalls)
        assertEquals(ActivationState.WAITING_FOR_PAIRING, manager.state.value.state)
        assertTrue(events.none { it is ActivationEvent.ShowPairingSuccess })
        assertTrue(events.any { it is ActivationEvent.ErrorNotice })

        collectJob.cancel()
    }

    @Test
    fun credentialReuseSkipsRepairingAndRecoveryDoesNotReplaySuccessModal() = runTest {
        val dispatcher = StandardTestDispatcher(testScheduler)
        var attempts = 0
        val backend = FakeBackend().apply {
            env = env.copy(hasCredentials = true, savedPort = 40001)
            discoverConnectHandler = { excluded -> if (excluded == 40001) 40002 else 40001 }
            verifyHandler = { port ->
                attempts++
                if (port == 40001) ServiceVerificationResult.Failure("端口已变化", portChanged = true)
                else ServiceVerificationResult.Verified(port, 2000, true, true, true)
            }
        }
        val manager = ActivationManager(
            backend,
            TestScope(dispatcher),
            dispatcher,
            RecoveryPolicy(maxAttempts = 3, baseDelayMs = 10L, maxDelayMs = 50L),
        )
        val events = mutableListOf<ActivationEvent>()
        val collectJob = launch(dispatcher) { manager.events.collect { events.add(it) } }
        advanceUntilIdle()

        // Existing credentials: checkStatus goes directly to PAIRED without re-pairing
        manager.checkStatus()
        advanceUntilIdle()
        assertEquals(ActivationState.PAIRED, manager.state.value.state)
        assertEquals(0, backend.pairCalls)

        // Recovery retries with port change and succeeds silently without first-time success dialog
        manager.recover()
        advanceUntilIdle()
        assertEquals(ActivationState.ACTIVE, manager.state.value.state)
        assertEquals(40002, manager.state.value.connectionPort)
        assertEquals(2, attempts)
        assertTrue(events.none { it is ActivationEvent.ShowActivationSuccess })

        collectJob.cancel()
    }

    @Test
    fun duplicateClicksIgnoredAndDisconnectExitsActiveImmediately() = runTest {
        val dispatcher = StandardTestDispatcher(testScheduler)
        val gate = CompletableDeferred<ServiceVerificationResult>()
        val backend = FakeBackend().apply {
            env = env.copy(hasCredentials = true, savedPort = 41000)
            verifyHandler = { gate.await() }
        }
        val manager = ActivationManager(backend, TestScope(dispatcher), dispatcher)

        assertTrue(manager.activateService())
        assertFalse(manager.activateService()) // duplicate click ignored while busy
        gate.complete(ServiceVerificationResult.Verified(41000, 2000, true, true, true))
        advanceUntilIdle()
        assertEquals(1, backend.verifyCalls)
        assertEquals(ActivationState.ACTIVE, manager.state.value.state)

        // Disconnect exits ACTIVE immediately
        manager.onServiceDisconnected("连接断开")
        assertEquals(ActivationState.DISCONNECTED, manager.state.value.state)
        assertFalse(manager.state.value.isReady)

        // Permission revoked exits ACTIVE immediately
        manager.onPermissionRevoked("权限已撤销")
        assertEquals(ActivationState.PERMISSION_REVOKED, manager.state.value.state)
        assertFalse(manager.state.value.permissionVerified)
    }

    @Test
    fun staleAsyncCallbackIgnoredAfterSessionReset() = runTest {
        val dispatcher = StandardTestDispatcher(testScheduler)
        val staleGate = CompletableDeferred<PairingResult>()
        val backend = FakeBackend().apply {
            pairHandler = { _, _ -> staleGate.await() }
        }
        val manager = ActivationManager(backend, TestScope(dispatcher), dispatcher)

        assertTrue(manager.submitPairingCode("010203"))
        advanceUntilIdle()
        // User resets credentials mid-flight, bumping session generation
        manager.resetCredentials()
        advanceUntilIdle()
        assertEquals(ActivationState.INACTIVE, manager.state.value.state)

        // Stale pairing callback resolves later -> MUST NOT transition state to PAIRED
        staleGate.complete(PairingResult.Success(37123))
        advanceUntilIdle()
        assertEquals(ActivationState.INACTIVE, manager.state.value.state)
    }

    @Test
    fun environmentChecksRouteToDeveloperOptionsAndWifiRequired() = runTest {
        val dispatcher = StandardTestDispatcher(testScheduler)
        val backend = FakeBackend().apply {
            env = env.copy(developerOptionsEnabled = false)
        }
        val manager = ActivationManager(backend, TestScope(dispatcher), dispatcher)

        manager.checkStatus()
        advanceUntilIdle()
        assertEquals(ActivationState.DEVELOPER_OPTIONS_REQUIRED, manager.state.value.state)
        assertEquals(1, manager.state.value.currentWizardStep)

        backend.env = backend.env.copy(developerOptionsEnabled = true, wifiConnected = false)
        manager.checkStatus()
        advanceUntilIdle()
        assertEquals(ActivationState.WIRELESS_DEBUGGING_REQUIRED, manager.state.value.state)
        assertEquals(2, manager.state.value.currentWizardStep)
    }

    @Test
    fun notificationPairingSuccessSetsOneTimeConsumableAck() = runTest {
        val dispatcher = StandardTestDispatcher(testScheduler)
        val backend = FakeBackend()
        val manager = ActivationManager(backend, TestScope(dispatcher), dispatcher)

        manager.startPairingDiscovery()
        advanceUntilIdle()
        val sid = manager.currentPairingSessionId()
        assertTrue(manager.onNotificationPairingResult(success = true, sessionId = sid))
        assertEquals(ActivationState.PAIRED, manager.state.value.state)
        assertTrue(manager.consumePendingPairingSuccess())
        // Second call (e.g. after rotation) MUST return false so dialog never double-fires
        assertFalse(manager.consumePendingPairingSuccess())
    }

    @Test
    fun checkStatusPreservesWaitingForPairingWhenReturningFromSettings() = runTest {
        val dispatcher = StandardTestDispatcher(testScheduler)
        val backend = FakeBackend()
        val manager = ActivationManager(backend, TestScope(dispatcher), dispatcher)

        manager.startPairingDiscovery()
        advanceUntilIdle()
        assertEquals(ActivationState.WAITING_FOR_PAIRING, manager.state.value.state)
        assertEquals(37123, manager.state.value.pairingPort)

        // User returns from System Settings without having paired yet -> stays WAITING_FOR_PAIRING
        manager.checkStatus()
        advanceUntilIdle()
        assertEquals(ActivationState.WAITING_FOR_PAIRING, manager.state.value.state)
        assertEquals(37123, manager.state.value.pairingPort)
    }

    @Test
    fun coldLaunchAutoRecoversExistingCredentialsSilentlyWithoutModal() = runTest {
        val dispatcher = StandardTestDispatcher(testScheduler)
        val backend = FakeBackend().apply {
            env = env.copy(hasCredentials = true, savedPort = 42123)
        }
        val manager = ActivationManager(backend, TestScope(dispatcher), dispatcher)
        val events = mutableListOf<ActivationEvent>()
        val collectJob = launch(dispatcher) { manager.events.collect { events.add(it) } }
        advanceUntilIdle()

        assertTrue(manager.checkOrAutoRecoverOnLaunch())
        advanceUntilIdle()
        assertEquals(ActivationState.ACTIVE, manager.state.value.state)
        assertEquals(0, backend.pairCalls)
        assertEquals(1, backend.verifyCalls)
        assertTrue(events.none { it is ActivationEvent.ShowActivationSuccess || it is ActivationEvent.ShowPairingSuccess })

        collectJob.cancel()
    }

    @Test
    fun wifiDropAndReconnectHandlesPortChangeGracefully() = runTest {
        val dispatcher = StandardTestDispatcher(testScheduler)
        val backend = FakeBackend().apply {
            env = env.copy(hasCredentials = true, savedPort = 42123)
        }
        val manager = ActivationManager(
            backend,
            TestScope(dispatcher),
            dispatcher,
            RecoveryPolicy(maxAttempts = 2, baseDelayMs = 10L, maxDelayMs = 20L),
        )
        manager.activateService()
        advanceUntilIdle()
        assertEquals(ActivationState.ACTIVE, manager.state.value.state)

        // Wi-Fi drops
        backend.env = backend.env.copy(wifiConnected = false)
        manager.onWifiNetworkChanged(false)
        assertEquals(ActivationState.WIRELESS_DEBUGGING_REQUIRED, manager.state.value.state)
        assertFalse(manager.state.value.isReady)

        // Wi-Fi reconnects -> transitions back cleanly
        backend.env = backend.env.copy(wifiConnected = true)
        manager.onWifiNetworkChanged(true)
        advanceUntilIdle()
        assertEquals(ActivationState.PAIRED, manager.state.value.state)
    }

    @Test
    fun externalShizukuMissingOrStoppedReportsActionableState() = runTest {
        val dispatcher = StandardTestDispatcher(testScheduler)
        val backend = FakeBackend().apply {
            env = env.copy(shizukuInstalled = false, shizukuRunning = false, shizukuAuthorized = false)
        }
        val manager = ActivationManager(backend, TestScope(dispatcher), dispatcher)

        manager.selectBackend(ActivationBackendMode.EXTERNAL_SHIZUKU)
        manager.checkStatus()
        advanceUntilIdle()
        assertEquals(ActivationState.INACTIVE, manager.state.value.state)
        assertTrue("未检测到 Shizuku" in manager.state.value.detail)

        backend.env = backend.env.copy(shizukuInstalled = true, shizukuRunning = true, shizukuAuthorized = false)
        manager.checkStatus()
        advanceUntilIdle()
        assertEquals(ActivationState.PERMISSION_REQUIRED, manager.state.value.state)
    }
}
