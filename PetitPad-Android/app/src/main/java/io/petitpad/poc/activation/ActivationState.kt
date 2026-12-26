package io.petitpad.poc.activation

enum class ActivationState {
    INACTIVE,
    CHECKING,
    DEVELOPER_OPTIONS_REQUIRED,
    WIRELESS_DEBUGGING_REQUIRED,
    DISCOVERING_PAIRING_SERVICE,
    WAITING_FOR_PAIRING,
    PAIRING,
    PAIRED,
    DISCOVERING_CONNECTION_SERVICE,
    CONNECTING,
    CONNECTED,
    PERMISSION_REQUIRED,
    STARTING_SERVICE,
    VERIFYING_PERMISSION,
    ACTIVE,
    DISCONNECTED,
    PERMISSION_REVOKED,
    RECOVERING,
    FAILED,
}

enum class ActivationBackendMode(val title: String) {
    BUILT_IN_ADB("内置无线调试"),
    EXTERNAL_SHIZUKU("外部 Shizuku"),
}

enum class CapabilityState(val label: String) {
    VERIFIED("已验证"),
    PENDING("待验证"),
    UNAVAILABLE("不可用"),
}

data class ActivationSnapshot(
    val state: ActivationState = ActivationState.INACTIVE,
    val backend: ActivationBackendMode = ActivationBackendMode.BUILT_IN_ADB,
    val developerOptionsEnabled: Boolean? = null,
    val wirelessDebuggingEnabled: Boolean? = null,
    val wifiConnected: Boolean = false,
    val notificationsEnabled: Boolean = true,
    val hasCredentials: Boolean = false,
    val pairingPort: Int? = null,
    val connectionPort: Int? = null,
    val serviceUid: Int? = null,
    val permissionVerified: Boolean = false,
    val inputVerified: Boolean = false,
    val touchVerified: Boolean = false,
    val serviceConnectionStatus: CapabilityState = CapabilityState.PENDING,
    val keyOutputStatus: CapabilityState = CapabilityState.PENDING,
    val touchOutputStatus: CapabilityState = CapabilityState.PENDING,
    val targetWindowStatus: CapabilityState = CapabilityState.PENDING,
    val mappingRunning: Boolean = false,
    val shizukuInstalled: Boolean = false,
    val shizukuRunning: Boolean = false,
    val shizukuAuthorized: Boolean = false,
    val detail: String = "",
    val lastError: String = "",
    val recoveryAttempt: Int = 0,
    val maxRecoveryAttempts: Int = 3,
    val isBusy: Boolean = false,
) {
    val isReady: Boolean
        get() = when (backend) {
            ActivationBackendMode.BUILT_IN_ADB ->
                state == ActivationState.ACTIVE &&
                    permissionVerified &&
                    keyOutputStatus == CapabilityState.VERIFIED &&
                    connectionPort != null
            ActivationBackendMode.EXTERNAL_SHIZUKU ->
                state == ActivationState.ACTIVE &&
                    permissionVerified &&
                    shizukuRunning &&
                    shizukuAuthorized
        }

    val currentWizardStep: Int
        get() = when {
            isReady -> 5
            backend == ActivationBackendMode.BUILT_IN_ADB &&
                (developerOptionsEnabled == false || state == ActivationState.DEVELOPER_OPTIONS_REQUIRED) -> 1
            backend == ActivationBackendMode.BUILT_IN_ADB &&
                (!wifiConnected || wirelessDebuggingEnabled == false || state == ActivationState.WIRELESS_DEBUGGING_REQUIRED) -> 2
            backend == ActivationBackendMode.BUILT_IN_ADB && !hasCredentials &&
                state !in setOf(
                    ActivationState.PAIRED,
                    ActivationState.DISCOVERING_CONNECTION_SERVICE,
                    ActivationState.CONNECTING,
                    ActivationState.CONNECTED,
                    ActivationState.STARTING_SERVICE,
                    ActivationState.VERIFYING_PERMISSION,
                ) -> 3
            backend == ActivationBackendMode.EXTERNAL_SHIZUKU && (!shizukuRunning || !shizukuAuthorized) -> 3
            else -> 4
        }
}

sealed interface ActivationEvent {
    data object ShowPairingSuccess : ActivationEvent
    data object ShowActivationSuccess : ActivationEvent
    data class ErrorNotice(val message: String) : ActivationEvent
}
