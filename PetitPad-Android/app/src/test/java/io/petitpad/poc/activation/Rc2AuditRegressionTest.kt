package io.petitpad.poc.activation

import io.petitpad.poc.controller.GamepadButton
import io.petitpad.poc.mapping.ActionMappingEngine
import io.petitpad.poc.mapping.ActionTriggerType
import io.petitpad.poc.mapping.ButtonBindingRule
import io.petitpad.poc.mapping.OutputTarget
import io.petitpad.poc.profile.AtomicTextWriter
import io.petitpad.poc.profile.DefaultAtomicTextWriter
import io.petitpad.poc.profile.GameProfile
import io.petitpad.poc.profile.ProfileCodec
import io.petitpad.poc.profile.ProfileFileStore
import io.petitpad.poc.profile.ProfileLoadResult
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.runTest
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import java.io.IOException

/**
 * Regression test suite converting all 5 reproduction cases from RcAuditTest.kt
 * into strict expected-behavior assertions, plus regression tests for Issues #7 and #8.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class Rc2AuditRegressionTest {

    @get:Rule
    val tempDir = TemporaryFolder()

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
        var selectedMode = ActivationBackendMode.BUILT_IN_ADB
        var pairingPort: Int? = 37123
        var connectPort: Int? = 42123
        var verifyCalls = 0
        var verifyHandler: suspend (Int) -> ServiceVerificationResult = { port ->
            ServiceVerificationResult.Verified(
                port = port,
                uid = 2000,
                permissionGranted = true,
                inputReady = true,
                touchReady = false,
                serviceConnected = true,
                keyOutputStatus = CapabilityState.VERIFIED,
                touchOutputStatus = CapabilityState.PENDING,
            )
        }
        var discoverConnectHandler: suspend (Int?) -> Int? = { connectPort }

        override fun loadSelectedBackend(): ActivationBackendMode = selectedMode
        override fun saveSelectedBackend(mode: ActivationBackendMode) { selectedMode = mode }
        override suspend fun inspectEnvironment(): EnvironmentStatus = env
        override suspend fun discoverPairingPort(timeoutMs: Long): Int? = pairingPort
        override suspend fun pair(port: Int, code: String): PairingResult {
            env = env.copy(hasCredentials = true)
            return PairingResult.Success(port)
        }
        override suspend fun discoverConnectionPort(exclude: Int?, timeoutMs: Long): Int? = discoverConnectHandler(exclude)
        override suspend fun startAndVerifyBuiltIn(port: Int): ServiceVerificationResult {
            verifyCalls++
            return verifyHandler(port)
        }
        override suspend fun verifyExternalShizuku(): ServiceVerificationResult =
            if (env.shizukuAuthorized && env.shizukuUid == 2000 && env.shizukuInjectEvents == true) {
                ServiceVerificationResult.Verified(
                    port = 0,
                    uid = 2000,
                    permissionGranted = true,
                    inputReady = false,
                    touchReady = false,
                    serviceConnected = false,
                    keyOutputStatus = CapabilityState.PENDING,
                    touchOutputStatus = CapabilityState.PENDING,
                )
            } else {
                ServiceVerificationResult.Failure("Shizuku 未授权", permissionDenied = true)
            }
        override suspend fun saveVerifiedPort(port: Int) { env = env.copy(hasCredentials = true, savedPort = port) }
        override suspend fun markPaired(paired: Boolean) { env = env.copy(hasCredentials = paired) }
        override suspend fun clearCredentials() { env = env.copy(hasCredentials = false, savedPort = null) }
        override fun requestPairingNotification() = Unit
        override fun clearPairingNotifications() = Unit
    }

    // Issue #2 (formerly RcAuditTest.externalKeepsLocalPort)
    @Test
    fun externalShizukuClearsLocalPortAndIgnoresWirelessDebuggingOff() = runTest {
        val d = StandardTestDispatcher(testScheduler)
        val b = FakeBackend().apply {
            env = env.copy(
                hasCredentials = true,
                savedPort = 40001,
                shizukuInstalled = true,
                shizukuRunning = true,
                shizukuAuthorized = true,
                shizukuUid = 2000,
                shizukuInjectEvents = true,
            )
        }
        val m = ActivationManager(b, TestScope(d), d)
        m.checkOrAutoRecoverOnLaunch()
        advanceUntilIdle()
        assertEquals(40001, m.state.value.connectionPort)

        // Switch to EXTERNAL_SHIZUKU and turn off wireless debugging
        m.selectBackend(ActivationBackendMode.EXTERNAL_SHIZUKU)
        b.env = b.env.copy(wirelessDebuggingEnabled = false, wifiConnected = false)
        m.checkStatus()
        advanceUntilIdle()

        val s = m.state.value
        assertEquals(ActivationBackendMode.EXTERNAL_SHIZUKU, s.backend)
        assertTrue(s.isReady)
        assertNull("Shizuku mode MUST clear built-in ADB port", s.connectionPort)
        // Saved pairing credentials on disk remain intact for switching back later
        assertTrue(s.hasCredentials)
    }

    // Issue #4 (formerly RcAuditTest.stalePortOnStartup)
    @Test
    fun staleCachedPortOnStartupAutoRediscoversAndSavesNewPort() = runTest {
        val d = StandardTestDispatcher(testScheduler)
        var discoveries = 0
        val b = FakeBackend().apply {
            env = env.copy(hasCredentials = true, savedPort = 40001)
            verifyHandler = { port ->
                if (port == 40001) ServiceVerificationResult.Failure("old", portChanged = true)
                else ServiceVerificationResult.Verified(port, 2000, true, true, false)
            }
            discoverConnectHandler = { excluded ->
                assertEquals(40001, excluded)
                discoveries++
                40002
            }
        }
        val m = ActivationManager(b, TestScope(d), d)
        m.checkOrAutoRecoverOnLaunch()
        advanceUntilIdle()

        assertEquals(1, discoveries)
        assertEquals(2, b.verifyCalls)
        assertEquals(ActivationState.ACTIVE, m.state.value.state)
        assertEquals(40002, m.state.value.connectionPort)
        assertEquals(40002, b.env.savedPort)
        assertTrue(m.state.value.isReady)
    }

    // Issue #6 (formerly RcAuditTest.staleNotificationAfterReset)
    @Test
    fun staleNotificationAfterResetCannotWriteBackPairedState() = runTest {
        val d = StandardTestDispatcher(testScheduler)
        val b = FakeBackend()
        val m = ActivationManager(b, TestScope(d), d)
        m.startPairingDiscovery()
        advanceUntilIdle()
        val oldSessionId = m.currentPairingSessionId()
        assertTrue(oldSessionId > 0L)

        m.resetCredentials()
        advanceUntilIdle()
        assertEquals(0L, m.currentPairingSessionId())

        // Both a callback carrying oldSessionId AND a legacy callback with null sessionId MUST be rejected
        assertFalse(m.onNotificationPairingResult(success = true, sessionId = oldSessionId))
        assertFalse(m.onNotificationPairingResult(success = true, sessionId = null))

        assertEquals(ActivationState.INACTIVE, m.state.value.state)
        assertFalse(m.state.value.hasCredentials)
        assertFalse(m.consumePendingPairingSuccess())
    }

    // Issue #9 (formerly RcAuditTest.chordKeepsModifierTimer)
    @Test
    fun chordCancelsConsumedModifierLongPressTimer() {
        val fired = mutableListOf<Int>()
        val lb = GamepadButton.LB
        val south = GamepadButton.SOUTH
        val engine = ActionMappingEngine(
            listOf(
                ButtonBindingRule(lb, triggerType = ActionTriggerType.LONG_PRESS, longPressMs = 350L, output = OutputTarget.KeyOutput(34)),
                ButtonBindingRule(south, modifier = lb, output = OutputTarget.KeyOutput(62)),
            ),
        ) {
            if (it.down) fired.add((it.target as OutputTarget.KeyOutput).keyCode)
            true
        }

        engine.onButton(lb, true, 0L)
        engine.onButton(south, true, 80L)
        engine.tick(400L)
        engine.onButton(south, false, 450L)
        engine.onButton(lb, false, 500L)

        assertEquals(listOf(62), fired)
        assertEquals(0, engine.activeOutputCount())
    }

    // Issue #10 (formerly RcAuditTest.sharedOutputReleasesEarly)
    @Test
    fun sharedOutputHoldsUntilLastPhysicalSourceReleases() {
        val fired = mutableListOf<Boolean>()
        val lb = GamepadButton.LB
        val rb = GamepadButton.RB
        val engine = ActionMappingEngine(
            listOf(lb, rb).map { ButtonBindingRule(it, output = OutputTarget.KeyOutput(34)) },
        ) {
            fired.add(it.down)
            true
        }

        engine.onButton(lb, true, 0L)
        engine.onButton(rb, true, 50L)
        engine.onButton(lb, false, 100L)
        // Must have emitted DOWN once, and MUST NOT emit UP while RB is still held
        assertEquals(listOf(true), fired)
        assertEquals(1, engine.activeOutputCount())

        engine.onButton(rb, false, 150L)
        assertEquals(listOf(true, false), fired)
        assertEquals(0, engine.activeOutputCount())
    }

    // Issue #7: Capability states honestly remain PENDING until verified
    @Test
    fun capabilitiesDistinguishServiceAuthFromUnverifiedTouchAndTargetWindow() = runTest {
        val d = StandardTestDispatcher(testScheduler)
        val b = FakeBackend().apply {
            env = env.copy(
                shizukuInstalled = true,
                shizukuRunning = true,
                shizukuAuthorized = true,
                shizukuUid = 2000,
                shizukuInjectEvents = true,
            )
        }
        val m = ActivationManager(b, TestScope(d), d)
        m.selectBackend(ActivationBackendMode.EXTERNAL_SHIZUKU)
        m.activateService()
        advanceUntilIdle()

        val s = m.state.value
        assertTrue(s.permissionVerified)
        assertEquals(CapabilityState.PENDING, s.serviceConnectionStatus)
        assertEquals(CapabilityState.PENDING, s.keyOutputStatus)
        assertEquals(CapabilityState.PENDING, s.touchOutputStatus)
        assertEquals(CapabilityState.PENDING, s.targetWindowStatus)
        assertFalse(s.mappingRunning)
    }

    // Issue #8: Backup failure protects original, migration/recovery write failures never fake success
    @Test
    fun profileStoreHandlesBackupMigrationAndRecoveryWriteFailuresSafely() {
        val dir = tempDir.newFolder("profiles")
        val pkg = GameProfile.PLANET_PACKAGE
        val v1Text = JSONObject(ProfileCodec.encode(GameProfile.planet())).apply {
            put("schema", 1)
            remove("tuning")
        }.toString(2)
        val profileFile = File(dir, "$pkg.json")
        profileFile.writeText(v1Text, Charsets.UTF_8)

        // 1. Failing backup write MUST protect original v1 file untouched and report warning
        val failBackupWriter = object : AtomicTextWriter {
            override fun writeAtomic(target: File, content: String) {
                if (target.name.endsWith(".bak.json")) throw IOException("No space left on device")
                DefaultAtomicTextWriter.writeAtomic(target, content)
            }
        }
        val storeFailBackup = ProfileFileStore(dir, writer = failBackupWriter)
        val r1 = storeFailBackup.readSafe(pkg) as ProfileLoadResult.Ok
        assertNull("Must NOT report migrated when backup failed", r1.migratedFromSchema)
        assertTrue(r1.warning.contains("备份失败"))
        assertEquals(1, JSONObject(profileFile.readText()).getInt("schema"))

        // 2. Normal store succeeds: creates v1 backup AND upgrades file to v2
        val normalStore = ProfileFileStore(dir)
        val r2 = normalStore.readSafe(pkg) as ProfileLoadResult.Ok
        assertEquals(1, r2.migratedFromSchema)
        assertEquals("", r2.warning)
        assertEquals(2, JSONObject(profileFile.readText()).getInt("schema"))
        assertTrue(File(File(dir, "backups"), "$pkg.v1.bak.json").exists())

        // 3. Corrupt main file + read-only disk -> recovers in memory but honestly sets persistedToDisk = false
        profileFile.writeText("{corrupted", Charsets.UTF_8)
        val failWriteAll = object : AtomicTextWriter {
            override fun writeAtomic(target: File, content: String) {
                throw IOException("Read-only file system")
            }
        }
        val roStore = ProfileFileStore(dir, writer = failWriteAll)
        val r3 = roStore.readSafe(pkg) as ProfileLoadResult.RecoveredFromBackup
        assertFalse(r3.persistedToDisk)
        assertTrue(r3.writeError.contains("Read-only"))
    }
}
