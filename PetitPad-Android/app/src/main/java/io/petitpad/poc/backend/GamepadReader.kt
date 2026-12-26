package io.petitpad.poc.backend

import io.petitpad.poc.controller.ButtonLayoutFamily
import io.petitpad.poc.controller.GamepadButton
import io.petitpad.poc.input.ReportRate
import io.petitpad.poc.input.model.StandardButton
import io.petitpad.poc.input.normalize.AxisNormalizerEngine
import io.petitpad.poc.input.normalize.DpadArbitrator
import java.io.FileInputStream
import java.io.IOException
import java.io.InputStream
import kotlin.concurrent.thread

internal sealed interface EvdevNormalizedEvent {
    data class ButtonChange(val button: GamepadButton, val down: Boolean, val timestampMs: Long) : EvdevNormalizedEvent
    data class LeftStick(val x: Float, val y: Float, val timestampMs: Long) : EvdevNormalizedEvent
    data class RightStick(val x: Float, val y: Float, val timestampMs: Long) : EvdevNormalizedEvent
    data class TriggerChange(val left: Boolean, val value: Float, val timestampMs: Long) : EvdevNormalizedEvent
}

/**
 * Zero-allocation decoder for raw Linux `struct input_event` binary packets read directly from
 * `/dev/input/eventX`.
 * - 64-bit kernels (`arm64-v8a` / `x86_64`): 24 bytes (8B tv_sec, 8B tv_usec, 2B type, 2B code, 4B value)
 * - 32-bit kernels (`armeabi-v7a` / `x86`): 16 bytes (4B tv_sec, 4B tv_usec, 2B type, 2B code, 4B value)
 */
internal class EvdevBinaryPacketDecoder(
    val packetSize: Int = defaultNativePacketSize(),
) {
    init {
        require(packetSize == PACKET_SIZE_64 || packetSize == PACKET_SIZE_32) {
            "Unsupported Linux struct input_event packet size: $packetSize"
        }
    }

    private val typeOffset: Int = packetSize - 8

    /**
     * Decodes all complete packets inside `buffer[0 until length]` and invokes [onRawEvent]
     * with `(type, code, value)`. Returns `false` if [onRawEvent] requests stream termination.
     */
    fun decodeBuffer(
        buffer: ByteArray,
        length: Int,
        onRawEvent: (type: Int, code: Int, value: Int) -> Boolean,
    ): Boolean {
        var offset = 0
        while (offset + packetSize <= length) {
            val base = offset + typeOffset
            val type = (buffer[base].toInt() and 0xFF) or
                ((buffer[base + 1].toInt() and 0xFF) shl 8)
            val code = (buffer[base + 2].toInt() and 0xFF) or
                ((buffer[base + 3].toInt() and 0xFF) shl 8)
            val value = (buffer[base + 4].toInt() and 0xFF) or
                ((buffer[base + 5].toInt() and 0xFF) shl 8) or
                ((buffer[base + 6].toInt() and 0xFF) shl 16) or
                ((buffer[base + 7].toInt() and 0xFF) shl 24)
            if (!onRawEvent(type, code, value)) return false
            offset += packetSize
        }
        return true
    }

    companion object {
        const val PACKET_SIZE_64 = 24
        const val PACKET_SIZE_32 = 16

        fun defaultNativePacketSize(): Int {
            val arch = System.getProperty("os.arch").orEmpty().lowercase()
            return if ("64" in arch) PACKET_SIZE_64 else PACKET_SIZE_32
        }
    }
}

/**
 * Pure evdev event parser supporting BOTH:
 * 1) Zero-allocation native Linux binary `struct input_event` tuples via [parseRawEvent]
 * 2) `getevent -l` text fallback via [parse]
 *
 * Covers all 12+ controller brands (DualSense, DS4, Xbox, Switch Pro, 8BitDo, Flydigi, GameSir,
 * Betop, PXN, generic HID), per-device stick center & trigger travel calibration, dynamic unsigned
 * 0..65535 range adaptation, Xbox/PlayStation/Nintendo face button normalization, hat D-pads,
 * and `EV_SYN SYN_REPORT` diagonal batching.
 */
internal class EvdevLineParser(
    private val descriptor: EvdevDeviceDescriptor,
    private val syncOnSynReport: Boolean = false,
    private val calibration: EvdevCalibrationConfig = EvdevCalibrationConfig(),
    private val reportRate: ReportRate? = null,
    private val runBatch: ((() -> Boolean) -> Boolean) = { it() },
    private val clockMs: () -> Long,
) {
    private var lx = 0f
    private var ly = 0f
    private var rx = 0f
    private var ry = 0f
    private var ltVal = 0f
    private var rtVal = 0f
    private var hatX = 0
    private var hatY = 0
    private val dpadArbitrator = DpadArbitrator()
    private var leftStickDirty = false
    private var rightStickDirty = false
    private var leftTriggerDirty = false
    private var rightTriggerDirty = false
    private val rightXAxis: String
    private val rightYAxis: String
    private val leftTriggerAxis: String?
    private val rightTriggerAxis: String?
    private val dynamicStickRanges = hashMapOf<String, EvdevAxisRange>()
    private val fallbackRaw = hashMapOf<String, Int>()
    private val swapNintendoFace: Boolean =
        calibration.swapNintendoFace ?: descriptor.profile.layout.swapFaceNintendo
    private val isPlayStationLayout: Boolean =
        descriptor.profile.layout == ButtonLayoutFamily.PLAYSTATION

    private val ranges = descriptor.absRanges.filterValues { it.max > it.min }
    private val leftFlatSquared: Float
    private val rightFlatSquared: Float

    init {
        val profile = descriptor.profile
        fun signed(axis: String) = ranges[axis]?.let { it.min < 0 && it.max > 0 }
        fun limits(axis: String) = ranges[axis]?.let { it.min.toFloat() to it.max.toFloat() }
        val preferRx = AxisNormalizerEngine.preferRxRy(
            limits("ABS_X"), limits("ABS_Y"), limits("ABS_RX"), limits("ABS_RY"), limits("ABS_Z"), limits("ABS_RZ"),
        )
        val hasZ = "ABS_Z" in ranges && "ABS_RZ" in ranges
        val hasRx = "ABS_RX" in ranges && "ABS_RY" in ranges
        val useRx = when {
            preferRx != null -> preferRx
            hasRx != hasZ -> hasRx
            hasZ && ("ABS_BRAKE" in ranges || "ABS_GAS" in ranges) -> false
            else -> profile.evdevRightStickX.firstOrNull { it in ranges }
                ?.let { it == "ABS_RX" } ?: (profile.evdevRightStickX.first() == "ABS_RX")
        }
        rightXAxis = if (useRx) "ABS_RX" else "ABS_Z"
        rightYAxis = if (useRx) "ABS_RY" else "ABS_RZ"
        fun trigger(dedicated: String, other: String, defaults: List<String>): String? = when {
            profile.digitalTriggersOnly -> null
            dedicated in ranges -> dedicated
            other in ranges && (signed(other) == false || other in defaults) -> other
            else -> defaults.firstOrNull { it != rightXAxis && it != rightYAxis && it !in ranges }
        }
        leftTriggerAxis = trigger("ABS_BRAKE", if (useRx) "ABS_Z" else "ABS_RX", profile.evdevLeftTrigger)
        rightTriggerAxis = trigger("ABS_GAS", if (useRx) "ABS_RZ" else "ABS_RY", profile.evdevRightTrigger)
        fun flat(axis: String) = ranges[axis]?.let {
            AxisNormalizerEngine.flatFraction(it.min.toFloat(), it.max.toFloat(), it.flat.toFloat())
        } ?: 0f
        leftFlatSquared = maxOf(flat("ABS_X"), flat("ABS_Y")).let { it * it }
        rightFlatSquared = maxOf(flat(rightXAxis), flat(rightYAxis)).let { it * it }
    }

    private fun stickRange(axis: String, observedRaw: Int): EvdevAxisRange {
        ranges[axis]?.let { return it }
        fallbackRaw[axis] = observedRaw
        val previous = dynamicStickRanges[axis]
        if (previous != null && observedRaw in previous.min..previous.max) return previous
        val peer = when (axis) {
            "ABS_X" -> "ABS_Y"
            "ABS_Y" -> "ABS_X"
            rightXAxis -> rightYAxis
            else -> rightXAxis
        }
        val sibling = ranges[peer] ?: dynamicStickRanges[peer]
        val inferred = when {
            sibling != null && observedRaw in sibling.min..sibling.max -> sibling
            observedRaw > 32767 -> EvdevAxisRange(0, 65535)
            observedRaw < 0 || observedRaw > 255 || descriptor.profile.preferredEvdevStickMax > 255 ->
                EvdevAxisRange(-32768, 32767)
            else -> EvdevAxisRange(0, 255)
        }
        dynamicStickRanges[axis] = inferred
        // If the second axis proves that the first range was too small, recompute the cached
        // component before SYN_REPORT, even if the device does not repeat that component.
        val peerRaw = fallbackRaw[peer]
        if (peerRaw != null && sibling != null && observedRaw !in sibling.min..sibling.max &&
            peerRaw in inferred.min..inferred.max && peer !in ranges
        ) {
            dynamicStickRanges[peer] = inferred
            updateStickComponent(peer, peerRaw, inferred)
        }
        return inferred
    }

    private fun updateStickComponent(code: String, raw: Int, range: EvdevAxisRange) {
        val offset = when (code) {
            "ABS_X" -> calibration.leftCenterX
            "ABS_Y" -> calibration.leftCenterY
            rightXAxis -> calibration.rightCenterX
            else -> calibration.rightCenterY
        }
        val invert = (code == "ABS_Y" && descriptor.profile.invertLeftY) ||
            (code == rightYAxis && descriptor.profile.invertRightY)
        val normalized = AxisNormalizerEngine.normalizeBidirectional(
            raw.toFloat(), range.min.toFloat(), range.max.toFloat(), invert = invert, centerOffset = offset,
        )
        when (code) {
            "ABS_X" -> lx = normalized
            "ABS_Y" -> ly = normalized
            rightXAxis -> rx = normalized
            rightYAxis -> ry = normalized
        }
    }

    private fun leftSample(now: Long) = if (lx * lx + ly * ly <= leftFlatSquared)
        EvdevNormalizedEvent.LeftStick(0f, 0f, now) else EvdevNormalizedEvent.LeftStick(lx, ly, now)

    private fun rightSample(now: Long) = if (rx * rx + ry * ry <= rightFlatSquared)
        EvdevNormalizedEvent.RightStick(0f, 0f, now) else EvdevNormalizedEvent.RightStick(rx, ry, now)

    private fun triggerRange(axis: String): EvdevAxisRange {
        ranges[axis]?.let { return it }
        return if (axis == "ABS_BRAKE" || axis == "ABS_GAS") EvdevAxisRange(0, 1023, 0)
        else EvdevAxisRange(0, 255, 0)
    }

    /**
     * Parses a single native Linux `struct input_event` tuple (`type`, `code`, `value`) with zero
     * intermediate String allocation.
     * Returns `false` on fatal stream errors (`SYN_DROPPED` or emit failure).
     */
    fun parseRawEvent(
        type: Int,
        code: Int,
        value: Int,
        emit: (EvdevNormalizedEvent) -> Boolean,
    ): Boolean {
        return when (type) {
            EV_SYN -> when (code) {
                SYN_DROPPED -> false
                SYN_REPORT -> if (syncOnSynReport) flushPendingAxes(clockMs(), emit) else true
                else -> true
            }
            EV_KEY -> {
                val down = when (value) {
                    1 -> true
                    0 -> false
                    else -> return true // Ignore REPEAT (2)
                }
                val button = mapEvdevKeyCode(code) ?: return true
                dispatchButton(button, down, clockMs(), emit)
            }
            EV_ABS -> {
                val axisName = mapEvdevAbsCode(code) ?: return true
                processAbsAxis(axisName, value, clockMs(), emit)
            }
            else -> true
        }
    }

    /**
     * Parses a single `getevent -l` line and invokes [emit] for any normalized gamepad events.
     * Returns false on fatal stream errors (e.g. SYN_DROPPED or emit failure).
     */
    fun parse(line: String, emit: (EvdevNormalizedEvent) -> Boolean): Boolean {
        if ("SYN_DROPPED" in line) return false
        val eventIdx = line.indexOf("EV_")
        if (eventIdx < 0) return true
        if (syncOnSynReport && line.startsWith("SYN", eventIdx + 3) && "SYN_REPORT" in line) {
            return flushPendingAxes(clockMs(), emit)
        }
        val isKey = line.startsWith("KEY", eventIdx + 3)
        if (!isKey && !line.startsWith("ABS", eventIdx + 3)) return true

        var start = eventIdx + 6
        while (start < line.length && line[start].isWhitespace()) start++
        var end = start
        while (end < line.length && !line[end].isWhitespace()) end++
        var offset = end
        while (offset < line.length && line[offset].isWhitespace()) offset++
        if (offset >= line.length) return true

        val code = line.substring(start, end)
        val now = clockMs()

        if (isKey) {
            val down = when {
                line.startsWith("DOWN", offset) || line.startsWith("00000001", offset) -> true
                line.startsWith("UP", offset) || line.startsWith("00000000", offset) -> false
                else -> return true // Ignore REPEAT (2)
            }
            val button = mapEvdevKeyName(code) ?: return true
            return dispatchButton(button, down, now, emit)
        }

        // Parse signed 32-bit hex value (handles 0xffffffff = -1 for hat axes & negative 16-bit axes)
        var raw = 0
        var digits = 0
        while (offset < line.length && !line[offset].isWhitespace()) {
            if (digits >= 8) return false
            val d = line[offset++].digitToIntOrNull(16) ?: return true
            raw = (raw shl 4) or d
            digits++
        }
        if (digits == 0) return true

        return processAbsAxis(code, raw, now, emit)
    }

    private fun dispatchButton(
        button: GamepadButton,
        down: Boolean,
        now: Long,
        emit: (EvdevNormalizedEvent) -> Boolean,
    ): Boolean {
        val stdBtn = StandardButton.fromGamepadButton(button)
        if (stdBtn in DpadArbitrator.DPAD_BUTTONS) {
            val transitions = dpadArbitrator.updateKey(stdBtn, down)
            for (t in transitions) {
                val gb = t.button.toGamepadButton() ?: continue
                if (!emit(EvdevNormalizedEvent.ButtonChange(gb, t.down, now))) return false
            }
            return true
        }
        return emit(EvdevNormalizedEvent.ButtonChange(button, down, now))
    }

    private fun processAbsAxis(
        code: String,
        raw: Int,
        now: Long,
        emit: (EvdevNormalizedEvent) -> Boolean,
    ): Boolean = when (code) {
        "ABS_X", "ABS_Y" -> {
            updateStickComponent(code, raw, stickRange(code, raw))
            if (syncOnSynReport) { leftStickDirty = true; true } else emit(leftSample(now))
        }
        rightXAxis, rightYAxis -> {
            updateStickComponent(code, raw, stickRange(code, raw))
            if (syncOnSynReport) { rightStickDirty = true; true } else emit(rightSample(now))
        }
        leftTriggerAxis -> {
            val r = triggerRange(code)
            val rawNorm = AxisNormalizerEngine.normalizeUnidirectional(raw.toFloat(), r.min.toFloat(), r.max.toFloat())
            ltVal = remapTriggerTravel(rawNorm, calibration.leftMinTravel, calibration.leftMaxTravel)
            if (syncOnSynReport) { leftTriggerDirty = true; true }
            else emit(EvdevNormalizedEvent.TriggerChange(left = true, value = ltVal, timestampMs = now))
        }
        rightTriggerAxis -> {
            val r = triggerRange(code)
            val rawNorm = AxisNormalizerEngine.normalizeUnidirectional(raw.toFloat(), r.min.toFloat(), r.max.toFloat())
            rtVal = remapTriggerTravel(rawNorm, calibration.rightMinTravel, calibration.rightMaxTravel)
            if (syncOnSynReport) { rightTriggerDirty = true; true }
            else emit(EvdevNormalizedEvent.TriggerChange(left = false, value = rtVal, timestampMs = now))
        }
        "ABS_HAT0X" -> handleHatX(raw, now, emit)
        "ABS_HAT0Y" -> handleHatY(raw, now, emit)
        else -> true
    }

    private fun remapTriggerTravel(rawNorm: Float, minTravel: Float, maxTravel: Float): Float {
        val span = (maxTravel - minTravel).coerceAtLeast(0.15f)
        return ((rawNorm - minTravel) / span).coerceIn(0f, 1f)
    }

    private fun flushPendingAxes(now: Long, emit: (EvdevNormalizedEvent) -> Boolean): Boolean {
        reportRate?.record(now)
        val dirtyCount = (if (leftStickDirty) 1 else 0) +
            (if (rightStickDirty) 1 else 0) +
            (if (leftTriggerDirty) 1 else 0) +
            (if (rightTriggerDirty) 1 else 0)
        if (dirtyCount == 0) return true
        fun emitDirty(): Boolean {
            if (leftStickDirty) {
                leftStickDirty = false
                if (!emit(leftSample(now))) return false
            }
            if (rightStickDirty) {
                rightStickDirty = false
                if (!emit(rightSample(now))) return false
            }
            if (leftTriggerDirty) {
                leftTriggerDirty = false
                if (!emit(EvdevNormalizedEvent.TriggerChange(left = true, value = ltVal, timestampMs = now))) return false
            }
            if (rightTriggerDirty) {
                rightTriggerDirty = false
                if (!emit(EvdevNormalizedEvent.TriggerChange(left = false, value = rtVal, timestampMs = now))) return false
            }
            return true
        }
        return if (dirtyCount > 1) runBatch(::emitDirty) else emitDirty()
    }

    private fun handleHatX(raw: Int, now: Long, emit: (EvdevNormalizedEvent) -> Boolean): Boolean {
        val next = raw.coerceIn(-1, 1)
        if (next == hatX) return true
        hatX = next
        val transitions = dpadArbitrator.updateHat(hatX, hatY)
        for (t in transitions) {
            val gb = t.button.toGamepadButton() ?: continue
            if (!emit(EvdevNormalizedEvent.ButtonChange(gb, t.down, now))) return false
        }
        return true
    }

    private fun handleHatY(raw: Int, now: Long, emit: (EvdevNormalizedEvent) -> Boolean): Boolean {
        val next = raw.coerceIn(-1, 1)
        if (next == hatY) return true
        hatY = next
        val transitions = dpadArbitrator.updateHat(hatX, hatY)
        for (t in transitions) {
            val gb = t.button.toGamepadButton() ?: continue
            if (!emit(EvdevNormalizedEvent.ButtonChange(gb, t.down, now))) return false
        }
        return true
    }

    private fun resolveFaceNorthOrX(): GamepadButton = when {
        isPlayStationLayout -> GamepadButton.NORTH
        swapNintendoFace -> GamepadButton.NORTH
        else -> GamepadButton.WEST // Linux 0x133 = BTN_X (Xbox physical X = left/WEST)
    }

    private fun resolveFaceWestOrY(): GamepadButton = when {
        isPlayStationLayout -> GamepadButton.WEST
        swapNintendoFace -> GamepadButton.WEST
        else -> GamepadButton.NORTH // Linux 0x134 = BTN_Y (Xbox physical Y = top/NORTH)
    }

    private fun mapEvdevKeyCode(code: Int): GamepadButton? = when (code) {
        0x130 -> if (swapNintendoFace) GamepadButton.EAST else GamepadButton.SOUTH
        0x131 -> if (swapNintendoFace) GamepadButton.SOUTH else GamepadButton.EAST
        0x133 -> resolveFaceNorthOrX()
        0x134 -> resolveFaceWestOrY()
        0x136 -> GamepadButton.LB
        0x137 -> GamepadButton.RB
        0x138 -> GamepadButton.LT
        0x139 -> GamepadButton.RT
        0x13A -> GamepadButton.SELECT
        0x13B -> GamepadButton.START
        0x13C -> GamepadButton.GUIDE
        0x13D -> GamepadButton.L3
        0x13E -> GamepadButton.R3
        0x220 -> GamepadButton.DPAD_UP
        0x221 -> GamepadButton.DPAD_DOWN
        0x222 -> GamepadButton.DPAD_LEFT
        0x223 -> GamepadButton.DPAD_RIGHT
        else -> null
    }

    private fun mapEvdevKeyName(code: String): GamepadButton? = when (code) {
        "BTN_GAMEPAD", "BTN_SOUTH", "BTN_A" -> if (swapNintendoFace) GamepadButton.EAST else GamepadButton.SOUTH
        "BTN_EAST", "BTN_B" -> if (swapNintendoFace) GamepadButton.SOUTH else GamepadButton.EAST
        "BTN_NORTH", "BTN_X" -> resolveFaceNorthOrX()
        "BTN_WEST", "BTN_Y" -> resolveFaceWestOrY()
        "BTN_TL" -> GamepadButton.LB
        "BTN_TR" -> GamepadButton.RB
        "BTN_TL2" -> GamepadButton.LT
        "BTN_TR2" -> GamepadButton.RT
        "BTN_THUMBL" -> GamepadButton.L3
        "BTN_THUMBR" -> GamepadButton.R3
        "BTN_START" -> GamepadButton.START
        "BTN_SELECT", "BTN_BACK" -> GamepadButton.SELECT
        "BTN_MODE" -> GamepadButton.GUIDE
        "BTN_DPAD_UP" -> GamepadButton.DPAD_UP
        "BTN_DPAD_DOWN" -> GamepadButton.DPAD_DOWN
        "BTN_DPAD_LEFT" -> GamepadButton.DPAD_LEFT
        "BTN_DPAD_RIGHT" -> GamepadButton.DPAD_RIGHT
        else -> null
    }

    private fun mapEvdevAbsCode(code: Int): String? = when (code) {
        0x00 -> "ABS_X"
        0x01 -> "ABS_Y"
        0x02 -> "ABS_Z"
        0x03 -> "ABS_RX"
        0x04 -> "ABS_RY"
        0x05 -> "ABS_RZ"
        0x09 -> "ABS_GAS"
        0x0A -> "ABS_BRAKE"
        0x10 -> "ABS_HAT0X"
        0x11 -> "ABS_HAT0Y"
        else -> null
    }

    companion object {
        const val EV_SYN = 0x00
        const val EV_KEY = 0x01
        const val EV_ABS = 0x03
        const val SYN_REPORT = 0x00
        const val SYN_DROPPED = 0x03
    }
}

/**
 * Multi-brand Bluetooth & USB gamepad evdev reader running inside the UID 2000 input service.
 * Discovers the user-selected controller by VID/PID/bus/name, streams zero-allocation binary
 * Linux `struct input_event` directly from `/dev/input/eventX` when readable, and automatically
 * falls back to `getevent -v15 -l` if direct open is rejected.
 */
internal class GamepadReader(
    private val target: GamepadTargetSpec,
    private val clockMs: () -> Long,
    private val onEvent: (GamepadReader, EvdevNormalizedEvent) -> Boolean,
    private val onStopped: (GamepadReader, String) -> Unit,
    private val calibration: EvdevCalibrationConfig = EvdevCalibrationConfig(),
    private val runBatch: (GamepadReader, () -> Boolean) -> Boolean = { _, block -> block() },
) {
    private val reportRate = ReportRate()
    fun receivedHz(): Int = reportRate.current(clockMs())

    private var process: Process? = null
    private var activeInputStream: InputStream? = null
    private var stopped = false
    @Volatile var ready = false
        private set
    @Volatile var descriptor: EvdevDeviceDescriptor? = null
        private set

    @Synchronized
    private fun launch(vararg args: String): Process? {
        if (stopped) return null
        return ProcessBuilder("/system/bin/getevent", *args).redirectErrorStream(true)
            .start().also { process = it }
    }

    @Synchronized
    private fun openBinaryNode(nodeFile: java.io.File): FileInputStream? {
        if (stopped) return null
        return FileInputStream(nodeFile).also { activeInputStream = it }
    }

    @Synchronized
    fun close() {
        stopped = true
        runCatching { activeInputStream?.close() }
        activeInputStream = null
        process?.destroy()
        process = null
    }

    fun start() {
        thread(name = "PetitPad-gamepad", isDaemon = true) {
            val reason = try {
                read()
            } catch (_: Exception) {
                "手柄读取异常，请重新连接"
            }
            onStopped(this, reason)
        }
    }

    private fun read(): String {
        for (attempt in 0..4) {
            val found = findDescriptor()
            if (found != null) return stream(found)
            if (synchronized(this) { stopped }) return "已停止"
            if (attempt < 4) Thread.sleep(100L shl attempt)
        }
        val label = target.deviceName.ifBlank { "手柄" }
        return "未找到 $label 的系统输入节点，请确认已通过蓝牙或 USB 连接"
    }

    private fun findDescriptor(): EvdevDeviceDescriptor? {
        val discovery = launch("-i", "-p", "-l") ?: return null
        return try {
            discovery.inputStream.bufferedReader().use { GamepadEvdevIdentity.discoverForTarget(it, target) }
        } finally {
            discovery.destroy()
        }
    }

    private fun stream(expected: EvdevDeviceDescriptor): String {
        val nodeFile = java.io.File(expected.node)
        if (!nodeFile.exists()) return "手柄设备节点不存在（${expected.node}），请重新连接手柄"
        if (!nodeFile.canRead()) return "系统限制了当前进程读取 ${expected.node}（权限/SELinux 拒绝），请检查权限服务身份"

        val parser = EvdevLineParser(
            descriptor = expected,
            syncOnSynReport = true,
            reportRate = reportRate,
            calibration = calibration,
            runBatch = { block -> runBatch(this, block) },
            clockMs = clockMs,
        )

        // Primary zero-allocation path: direct binary `/dev/input/eventX` streaming (<0.2ms, zero GC)
        val binaryResult = tryStreamBinary(nodeFile, expected, parser)
        if (binaryResult != null) return binaryResult

        // Fallback path: `getevent -v15 -l` text stream
        val stream = launch("-v15", "-l", expected.node) ?: return "已停止"
        val verify = GamepadEvdevIdentity()
        stream.inputStream.bufferedReader().useLines { lines ->
            for (line in lines) {
                if (!ready) {
                    verify.put(line)
                    if (verify.matchesExpectedHeader(expected)) {
                        descriptor = expected
                        ready = true
                    } else if (line.startsWith("EV_")) {
                        // Some getevent builds omit full metadata header on single-node open; accept verified expected node.
                        descriptor = expected
                        ready = true
                        if (!parser.parse(line) { ev -> onEvent(this, ev) }) return "输入中断，已停止映射"
                    }
                } else if (!parser.parse(line) { ev -> onEvent(this, ev) }) {
                    return "输入中断，已停止映射"
                }
            }
        }
        return "手柄连接已断开"
    }

    private fun tryStreamBinary(
        nodeFile: java.io.File,
        expected: EvdevDeviceDescriptor,
        parser: EvdevLineParser,
    ): String? {
        val input = try {
            openBinaryNode(nodeFile) ?: return "已停止"
        } catch (_: IOException) {
            return null
        } catch (_: SecurityException) {
            return null
        }

        val decoder = EvdevBinaryPacketDecoder(
            packetSize = runCatching {
                if (android.os.Process.is64Bit()) EvdevBinaryPacketDecoder.PACKET_SIZE_64
                else EvdevBinaryPacketDecoder.PACKET_SIZE_32
            }.getOrElse { EvdevBinaryPacketDecoder.defaultNativePacketSize() },
        )
        val pktSize = decoder.packetSize
        val buffer = ByteArray(pktSize * 32)
        var carry = 0
        var validPacketsSeen = 0L
        descriptor = expected
        ready = true

        return try {
            input.use { stream ->
                while (!synchronized(this) { stopped }) {
                    val readCount = stream.read(buffer, carry, buffer.size - carry)
                    if (readCount <= 0) break
                    val total = carry + readCount
                    val completeBytes = (total / pktSize) * pktSize
                    if (completeBytes > 0) {
                        var structMismatch = false
                        val ok = decoder.decodeBuffer(buffer, completeBytes) { type, code, value ->
                            if (validPacketsSeen == 0L && type !in 0..0x1F) {
                                structMismatch = true
                                return@decodeBuffer false
                            }
                            validPacketsSeen++
                            parser.parseRawEvent(type, code, value) { ev -> onEvent(this, ev) }
                        }
                        if (structMismatch) {
                            ready = false
                            return null // Fall back cleanly to `getevent -v15 -l`
                        }
                        if (!ok) return "输入中断，已停止映射"
                    }
                    carry = total - completeBytes
                    if (carry > 0) {
                        System.arraycopy(buffer, completeBytes, buffer, 0, carry)
                    }
                }
            }
            if (synchronized(this) { stopped }) "已停止" else "手柄连接已断开"
        } catch (_: IOException) {
            if (synchronized(this) { stopped }) "已停止"
            else if (validPacketsSeen == 0L) {
                ready = false
                null // Initial read rejected -> fall back to `getevent -v15 -l`
            } else "手柄连接已断开"
        } finally {
            synchronized(this) {
                activeInputStream = null
            }
        }
    }
}
