package io.petitpad.poc.controller

enum class BindingStatus {
    CONNECTED,
    DISCONNECTED,
}

data class BoundControllerSlot(
    val slotIndex: Int,
    val descriptor: String,
    val deviceId: Int?,
    val vendorId: Int,
    val productId: Int,
    val name: String,
    val status: BindingStatus,
)

/**
 * Prevents same-model Bluetooth controllers (identical vendorId/productId, distinct descriptor)
 * from hijacking an active or temporarily disconnected player slot:
 * - Uses `InputDevice.descriptor` as the persistent slot binding key (retained as [BindingStatus.DISCONNECTED]
 *   on disconnect so reconnection with a new Android `deviceId` restores the exact same slot).
 * - Uses `deviceId` as an O(1) runtime routing key checked at the front of `onKeyEvent` / `onMotionEvent`.
 * - Rejects unbound controllers or hijack attempts when slots are full.
 * - Triggers [onControllerDisconnected] on disconnect so callers immediately invoke `releaseAll()`.
 */
class ControllerBindingManager(
    val maxSlots: Int = 1,
    private val onControllerDisconnected: (BoundControllerSlot) -> Unit = {},
) {
    init {
        require(maxSlots >= 1) { "maxSlots must be >= 1" }
    }

    private val slotsByDescriptor = linkedMapOf<String, BoundControllerSlot>()
    private val deviceIdToSlot = HashMap<Int, Int>()
    private val deviceIdToDescriptor = HashMap<Int, String>()

    @Synchronized
    fun bind(
        descriptor: String,
        deviceId: Int,
        vendorId: Int = 0,
        productId: Int = 0,
        name: String = "",
    ): BoundControllerSlot? {
        if (descriptor.isBlank() || deviceId < 0) return null

        val existing = slotsByDescriptor[descriptor]
        if (existing != null) {
            existing.deviceId?.let { oldId ->
                deviceIdToSlot.remove(oldId)
                deviceIdToDescriptor.remove(oldId)
            }
            val reconnected = existing.copy(
                deviceId = deviceId,
                vendorId = if (vendorId > 0) vendorId else existing.vendorId,
                productId = if (productId > 0) productId else existing.productId,
                name = name.ifBlank { existing.name },
                status = BindingStatus.CONNECTED,
            )
            slotsByDescriptor[descriptor] = reconnected
            deviceIdToSlot[deviceId] = reconnected.slotIndex
            deviceIdToDescriptor[deviceId] = descriptor
            return reconnected
        }

        // Slots full (including persistently reserved DISCONNECTED slots) -> reject hijack!
        if (slotsByDescriptor.size >= maxSlots) {
            return null
        }

        val usedIndices = slotsByDescriptor.values.map { it.slotIndex }.toSet()
        val nextIndex = (0 until maxSlots).firstOrNull { it !in usedIndices } ?: return null
        val created = BoundControllerSlot(
            slotIndex = nextIndex,
            descriptor = descriptor,
            deviceId = deviceId,
            vendorId = vendorId,
            productId = productId,
            name = name,
            status = BindingStatus.CONNECTED,
        )
        slotsByDescriptor[descriptor] = created
        deviceIdToSlot[deviceId] = nextIndex
        deviceIdToDescriptor[deviceId] = descriptor
        return created
    }

    /**
     * Handles `InputDeviceListener.onInputDeviceAdded`.
     * Restores the original slot when a previously bound `descriptor` reconnects (even with a new `deviceId`),
     * or binds a new controller ONLY if a free slot is available. Never steals an occupied or reserved slot.
     */
    @Synchronized
    fun onDeviceAdded(
        descriptor: String,
        deviceId: Int,
        vendorId: Int = 0,
        productId: Int = 0,
        name: String = "",
    ): BoundControllerSlot? = bind(descriptor, deviceId, vendorId, productId, name)

    /**
     * Handles `InputDeviceListener.onInputDeviceRemoved`.
     * Retains the persistent `descriptor` binding as [BindingStatus.DISCONNECTED], removes the runtime
     * `deviceId` route, and fires [onControllerDisconnected] so active touches/keys are released via `releaseAll()`.
     */
    fun onDeviceRemoved(deviceId: Int): BoundControllerSlot? {
        val disconnected: BoundControllerSlot?
        synchronized(this) {
            val descriptor = deviceIdToDescriptor.remove(deviceId) ?: return null
            deviceIdToSlot.remove(deviceId)
            val existing = slotsByDescriptor[descriptor] ?: return null
            disconnected = existing.copy(
                deviceId = null,
                status = BindingStatus.DISCONNECTED,
            )
            slotsByDescriptor[descriptor] = disconnected
        }
        if (disconnected != null) {
            onControllerDisconnected(disconnected)
        }
        return disconnected
    }

    /**
     * O(1) runtime slot resolution by `deviceId` for hot input paths (`onKeyEvent` / `onGenericMotionEvent`).
     */
    @Synchronized
    fun resolveSlot(deviceId: Int): Int? = deviceIdToSlot[deviceId]

    /**
     * O(1) ownership check for `onKeyEvent` / `onGenericMotionEvent`.
     */
    @Synchronized
    fun isDeviceAllowed(deviceId: Int): Boolean = deviceIdToSlot.containsKey(deviceId)

    @Synchronized
    fun slotForDescriptor(descriptor: String): BoundControllerSlot? = slotsByDescriptor[descriptor]

    @Synchronized
    fun slotForDeviceId(deviceId: Int): BoundControllerSlot? {
        val desc = deviceIdToDescriptor[deviceId] ?: return null
        return slotsByDescriptor[desc]
    }

    @Synchronized
    fun primaryConnectedDeviceId(): Int? =
        slotsByDescriptor.values.firstOrNull { it.status == BindingStatus.CONNECTED }?.deviceId

    @Synchronized
    fun allSlots(): List<BoundControllerSlot> = slotsByDescriptor.values.toList()

    @Synchronized
    fun unbindDescriptor(descriptor: String): Boolean {
        val removed = slotsByDescriptor.remove(descriptor) ?: return false
        removed.deviceId?.let { id ->
            deviceIdToSlot.remove(id)
            deviceIdToDescriptor.remove(id)
        }
        return true
    }

    @Synchronized
    fun clear() {
        slotsByDescriptor.clear()
        deviceIdToSlot.clear()
        deviceIdToDescriptor.clear()
    }
}
