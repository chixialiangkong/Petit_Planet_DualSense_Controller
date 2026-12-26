package io.petitpad.poc.presentation

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import io.petitpad.poc.controller.ButtonLayoutFamily
import io.petitpad.poc.controller.ControllerReading
import io.petitpad.poc.controller.ControllerState
import io.petitpad.poc.controller.GamepadButton
import io.petitpad.poc.input.model.NormalizedGamepadState
import io.petitpad.poc.mapping.PcChord
import io.petitpad.poc.profile.PadButton
import java.util.Locale
import kotlin.math.roundToInt

/**
 * Pure-Kotlin brand-aware button glyph formatter.
 * Renders authentic button legends for PlayStation (× ○ □ △ / L1 R1 / L2 R2),
 * Xbox (A B X Y / LB RB / LT RT), Nintendo (B A Y X / L R / ZL ZR), and Generic HID.
 */
object GamepadButtonGlyphs {

    fun label(button: GamepadButton, layout: ButtonLayoutFamily): String = when (button) {
        GamepadButton.SOUTH -> layout.southLabel
        GamepadButton.EAST -> layout.eastLabel
        GamepadButton.WEST -> layout.westLabel
        GamepadButton.NORTH -> layout.northLabel
        GamepadButton.LB -> when (layout) {
            ButtonLayoutFamily.PLAYSTATION -> "L1"
            ButtonLayoutFamily.NINTENDO -> "L"
            else -> "LB"
        }
        GamepadButton.RB -> when (layout) {
            ButtonLayoutFamily.PLAYSTATION -> "R1"
            ButtonLayoutFamily.NINTENDO -> "R"
            else -> "RB"
        }
        GamepadButton.LT -> when (layout) {
            ButtonLayoutFamily.PLAYSTATION -> "L2"
            ButtonLayoutFamily.NINTENDO -> "ZL"
            else -> "LT"
        }
        GamepadButton.RT -> when (layout) {
            ButtonLayoutFamily.PLAYSTATION -> "R2"
            ButtonLayoutFamily.NINTENDO -> "ZR"
            else -> "RT"
        }
        GamepadButton.L3 -> "L3"
        GamepadButton.R3 -> "R3"
        GamepadButton.START -> when (layout) {
            ButtonLayoutFamily.PLAYSTATION -> "Options"
            ButtonLayoutFamily.NINTENDO -> "+"
            else -> "Menu"
        }
        GamepadButton.SELECT -> when (layout) {
            ButtonLayoutFamily.PLAYSTATION -> "Create"
            ButtonLayoutFamily.NINTENDO -> "-"
            else -> "View"
        }
        GamepadButton.GUIDE -> when (layout) {
            ButtonLayoutFamily.PLAYSTATION -> "PS"
            ButtonLayoutFamily.NINTENDO -> "Home"
            else -> "Guide"
        }
        GamepadButton.DPAD_UP -> "↑"
        GamepadButton.DPAD_DOWN -> "↓"
        GamepadButton.DPAD_LEFT -> "←"
        GamepadButton.DPAD_RIGHT -> "→"
    }

    fun labelForPadButton(button: PadButton, layout: ButtonLayoutFamily): String = when (button) {
        PadButton.CROSS -> label(GamepadButton.SOUTH, layout)
        PadButton.CIRCLE -> label(GamepadButton.EAST, layout)
        PadButton.SQUARE -> label(GamepadButton.WEST, layout)
        PadButton.TRIANGLE -> label(GamepadButton.NORTH, layout)
        PadButton.L1 -> label(GamepadButton.LB, layout)
        PadButton.R1 -> label(GamepadButton.RB, layout)
        PadButton.L2 -> label(GamepadButton.LT, layout)
        PadButton.R2 -> label(GamepadButton.RT, layout)
        PadButton.UP -> "十字键 ↑"
        PadButton.DOWN -> "十字键 ↓"
        PadButton.LEFT -> "十字键 ←"
        PadButton.RIGHT -> "十字键 →"
        PadButton.OPTIONS -> label(GamepadButton.START, layout)
        PadButton.CREATE -> label(GamepadButton.SELECT, layout)
        PadButton.L3 -> "L3"
        PadButton.R3 -> "R3"
        else -> button.label
    }

    fun toPadButton(button: GamepadButton): PadButton? = when (button) {
        GamepadButton.SOUTH -> PadButton.CROSS
        GamepadButton.EAST -> PadButton.CIRCLE
        GamepadButton.WEST -> PadButton.SQUARE
        GamepadButton.NORTH -> PadButton.TRIANGLE
        GamepadButton.LB -> PadButton.L1
        GamepadButton.RB -> PadButton.R1
        GamepadButton.LT -> PadButton.L2
        GamepadButton.RT -> PadButton.R2
        GamepadButton.DPAD_UP -> PadButton.UP
        GamepadButton.DPAD_DOWN -> PadButton.DOWN
        GamepadButton.DPAD_LEFT -> PadButton.LEFT
        GamepadButton.DPAD_RIGHT -> PadButton.RIGHT
        GamepadButton.START -> PadButton.OPTIONS
        GamepadButton.SELECT -> PadButton.CREATE
        GamepadButton.L3 -> PadButton.L3
        GamepadButton.R3 -> PadButton.R3
        GamepadButton.GUIDE -> null
    }

    fun formatChord(chord: PcChord, layout: ButtonLayoutFamily): String =
        if (chord.modifier != null) "${label(chord.modifier, layout)} + ${label(chord.key, layout)}"
        else label(chord.key, layout)

    fun accentColor(button: GamepadButton, layout: ButtonLayoutFamily): Color? = when (layout) {
        ButtonLayoutFamily.PLAYSTATION -> when (button) {
            GamepadButton.SOUTH -> PetitPadColors.PsCrossBlue
            GamepadButton.EAST -> PetitPadColors.PsCircleCoral
            GamepadButton.WEST -> PetitPadColors.PsSquarePink
            GamepadButton.NORTH -> PetitPadColors.PsTriangleMint
            else -> null
        }
        ButtonLayoutFamily.XBOX, ButtonLayoutFamily.GENERIC -> when (button) {
            GamepadButton.SOUTH -> PetitPadColors.XboxAGreen
            GamepadButton.EAST -> PetitPadColors.XboxBRed
            GamepadButton.WEST -> PetitPadColors.XboxXBlue
            GamepadButton.NORTH -> PetitPadColors.XboxYAmber
            else -> null
        }
        ButtonLayoutFamily.NINTENDO -> when (button) {
            GamepadButton.SOUTH -> PetitPadColors.XboxYAmber
            GamepadButton.EAST -> PetitPadColors.XboxBRed
            GamepadButton.WEST -> PetitPadColors.XboxAGreen
            GamepadButton.NORTH -> PetitPadColors.XboxXBlue
            else -> null
        }
    }

    fun pressedButtonsFrom(state: ControllerState): Set<GamepadButton> = buildSet {
        if (state.buttonSouth) add(GamepadButton.SOUTH)
        if (state.buttonEast) add(GamepadButton.EAST)
        if (state.buttonWest) add(GamepadButton.WEST)
        if (state.buttonNorth) add(GamepadButton.NORTH)
        if (state.leftShoulder) add(GamepadButton.LB)
        if (state.rightShoulder) add(GamepadButton.RB)
        if (state.leftTrigger >= 0.35f) add(GamepadButton.LT)
        if (state.rightTrigger >= 0.35f) add(GamepadButton.RT)
        if (state.leftStickButton) add(GamepadButton.L3)
        if (state.rightStickButton) add(GamepadButton.R3)
        if (state.options) add(GamepadButton.START)
        if (state.share) add(GamepadButton.SELECT)
        if (state.ps) add(GamepadButton.GUIDE)
        if (state.dpad.y < 0) add(GamepadButton.DPAD_UP)
        if (state.dpad.y > 0) add(GamepadButton.DPAD_DOWN)
        if (state.dpad.x < 0) add(GamepadButton.DPAD_LEFT)
        if (state.dpad.x > 0) add(GamepadButton.DPAD_RIGHT)
    }

    fun toNormalizedPreviewState(reading: ControllerReading): NormalizedGamepadState {
        val s = reading.state
        return NormalizedGamepadState(
            deviceKey = reading.deviceSignature,
            deviceId = reading.id,
            leftX = s.leftStickX,
            leftY = s.leftStickY,
            rightX = s.rightStickX,
            rightY = s.rightStickY,
            rawLeftX = s.leftStickX,
            rawLeftY = s.leftStickY,
            rawRightX = s.rightStickX,
            rawRightY = s.rightStickY,
            leftTrigger = s.leftTrigger,
            rightTrigger = s.rightTrigger,
            leftTriggerActive = s.leftTrigger >= 0.35f,
            rightTriggerActive = s.rightTrigger >= 0.35f,
            south = s.buttonSouth,
            east = s.buttonEast,
            west = s.buttonWest,
            north = s.buttonNorth,
            l1 = s.leftShoulder,
            r1 = s.rightShoulder,
            l2 = s.leftTrigger >= 0.35f,
            r2 = s.rightTrigger >= 0.35f,
            l3 = s.leftStickButton,
            r3 = s.rightStickButton,
            start = s.options,
            back = s.share,
            guide = s.ps,
            dpadUp = s.dpad.y < 0,
            dpadDown = s.dpad.y > 0,
            dpadLeft = s.dpad.x < 0,
            dpadRight = s.dpad.x > 0,
            hatX = s.dpad.x,
            hatY = s.dpad.y,
        )
    }
}

/**
 * Tactile brand-aware gamepad button cap pill/circle used in mapping lists, live telemetry,
 * and in-app prompt previews.
 */
@Composable
internal fun GamepadButtonCap(
    button: GamepadButton,
    layout: ButtonLayoutFamily,
    modifier: Modifier = Modifier,
    pressed: Boolean = false,
    selected: Boolean = false,
    compact: Boolean = false,
    onClick: (() -> Unit)? = null,
) {
    val isFace = button in setOf(GamepadButton.SOUTH, GamepadButton.EAST, GamepadButton.WEST, GamepadButton.NORTH)
    val accent = GamepadButtonGlyphs.accentColor(button, layout) ?: MaterialTheme.colorScheme.primary
    val text = GamepadButtonGlyphs.label(button, layout)
    val shape = if (isFace) CircleShape else RoundedCornerShape(8.dp)
    val bg = when {
        pressed -> accent
        selected -> accent.copy(alpha = 0.24f)
        else -> MaterialTheme.colorScheme.surfaceVariant
    }
    val fg = when {
        pressed -> Color.White
        isFace -> accent
        else -> MaterialTheme.colorScheme.onSurface
    }
    val borderColor = when {
        pressed || selected -> accent
        else -> MaterialTheme.colorScheme.outline
    }

    val baseMod = modifier
        .clip(shape)
        .background(bg, shape)
        .border(if (selected || pressed) 1.5.dp else 1.dp, borderColor, shape)
        .let { if (onClick != null) it.clickable(onClick = onClick) else it }

    Box(
        modifier = if (isFace) {
            baseMod.size(if (compact) 26.dp else 32.dp)
        } else {
            baseMod.padding(horizontal = if (compact) 7.dp else 9.dp, vertical = if (compact) 3.dp else 5.dp)
        },
        contentAlignment = Alignment.Center,
    ) {
        Text(
            text = text,
            fontSize = if (compact) 11.sp else 12.sp,
            fontWeight = FontWeight.SemiBold,
            color = fg,
            maxLines = 1,
        )
    }
}

@Composable
internal fun ChordBadgeRow(
    chord: PcChord,
    layout: ButtonLayoutFamily,
    isLongPress: Boolean = false,
    modifier: Modifier = Modifier,
) {
    Row(
        modifier = modifier,
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        if (isLongPress) {
            Surface(
                shape = RoundedCornerShape(6.dp),
                color = PetitPadColors.WarningAmber.copy(alpha = 0.16f),
                border = BorderStroke(1.dp, PetitPadColors.WarningAmber.copy(alpha = 0.45f)),
            ) {
                Text(
                    text = "长按",
                    modifier = Modifier.padding(horizontal = 5.dp, vertical = 2.dp),
                    fontSize = 10.sp,
                    fontWeight = FontWeight.Medium,
                    color = PetitPadColors.WarningAmber,
                )
            }
        }
        if (chord.modifier != null) {
            GamepadButtonCap(button = chord.modifier, layout = layout, compact = true)
            Text("+", style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
        GamepadButtonCap(button = chord.key, layout = layout, compact = true)
    }
}

/**
 * Interactive ergonomic vector controller diagram.
 * - Live mode: shows real-time stick deflection, trigger depth bars, and lit pressed buttons.
 * - Editor mode: tapping any button selects it for immediate key/touch editing.
 */
@Composable
internal fun InteractiveGamepadDiagram(
    layout: ButtonLayoutFamily,
    modifier: Modifier = Modifier,
    pressedButtons: Set<GamepadButton> = emptySet(),
    selectedButton: GamepadButton? = null,
    leftStickX: Float = 0f,
    leftStickY: Float = 0f,
    rightStickX: Float = 0f,
    rightStickY: Float = 0f,
    leftTrigger: Float = 0f,
    rightTrigger: Float = 0f,
    onButtonClick: ((GamepadButton) -> Unit)? = null,
) {
    val bodySurface = MaterialTheme.colorScheme.surfaceVariant
    val bodyOutline = MaterialTheme.colorScheme.outline
    val stickWell = MaterialTheme.colorScheme.surface
    val stickAccent = MaterialTheme.colorScheme.primary

    BoxWithConstraints(
        modifier = modifier
            .fillMaxWidth()
            .aspectRatio(1.62f),
    ) {
        val wPx = constraints.maxWidth.toFloat().coerceAtLeast(1f)
        val hPx = constraints.maxHeight.toFloat().coerceAtLeast(1f)
        val compact = maxWidth < 340.dp

        // Clean ergonomic controller vector silhouette & live stick wells
        Canvas(modifier = Modifier.fillMaxSize()) {
            val w = size.width
            val h = size.height
            val shell = Path().apply {
                moveTo(w * 0.24f, h * 0.24f)
                lineTo(w * 0.76f, h * 0.24f)
                quadraticTo(w * 0.90f, h * 0.25f, w * 0.94f, h * 0.48f)
                quadraticTo(w * 0.97f, h * 0.78f, w * 0.85f, h * 0.92f)
                quadraticTo(w * 0.76f, h * 0.95f, w * 0.67f, h * 0.76f)
                lineTo(w * 0.33f, h * 0.76f)
                quadraticTo(w * 0.24f, h * 0.95f, w * 0.15f, h * 0.92f)
                quadraticTo(w * 0.03f, h * 0.78f, w * 0.06f, h * 0.48f)
                quadraticTo(w * 0.10f, h * 0.25f, w * 0.24f, h * 0.24f)
                close()
            }
            drawPath(shell, color = bodySurface)
            drawPath(shell, color = bodyOutline, style = Stroke(width = 1.6.dp.toPx(), join = StrokeJoin.Round))

            // Left & Right analog stick wells with real-time deflection dots
            val wellRadius = h * 0.125f
            fun drawStick(cx: Float, cy: Float, sx: Float, sy: Float, l3Pressed: Boolean) {
                val center = Offset(cx, cy)
                drawCircle(color = stickWell, radius = wellRadius, center = center)
                drawCircle(
                    color = if (l3Pressed) stickAccent else bodyOutline,
                    radius = wellRadius,
                    center = center,
                    style = Stroke(width = if (l3Pressed) 2.2.dp.toPx() else 1.4.dp.toPx()),
                )
                val dx = sx.coerceIn(-1f, 1f) * wellRadius * 0.65f
                val dy = sy.coerceIn(-1f, 1f) * wellRadius * 0.65f
                val active = (sx * sx + sy * sy) > 0.01f || l3Pressed
                drawCircle(
                    color = if (active) stickAccent else bodyOutline,
                    radius = wellRadius * 0.46f,
                    center = Offset(cx + dx, cy + dy),
                )
            }
            drawStick(w * 0.35f, h * 0.63f, leftStickX, leftStickY, GamepadButton.L3 in pressedButtons)
            drawStick(w * 0.65f, h * 0.63f, rightStickX, rightStickY, GamepadButton.R3 in pressedButtons)

            // Subtle analog depth fill under LT / RT positions
            val trigW = w * 0.16f
            val trigH = h * 0.045f
            drawRoundRect(
                color = stickAccent.copy(alpha = 0.20f),
                topLeft = Offset(w * 0.15f, h * 0.03f),
                size = Size(trigW, trigH),
                cornerRadius = CornerRadius(4.dp.toPx(), 4.dp.toPx()),
            )
            if (leftTrigger > 0.01f) {
                drawRoundRect(
                    color = stickAccent,
                    topLeft = Offset(w * 0.15f, h * 0.03f),
                    size = Size(trigW * leftTrigger.coerceIn(0f, 1f), trigH),
                    cornerRadius = CornerRadius(4.dp.toPx(), 4.dp.toPx()),
                )
            }
            drawRoundRect(
                color = stickAccent.copy(alpha = 0.20f),
                topLeft = Offset(w * 0.69f, h * 0.03f),
                size = Size(trigW, trigH),
                cornerRadius = CornerRadius(4.dp.toPx(), 4.dp.toPx()),
            )
            if (rightTrigger > 0.01f) {
                drawRoundRect(
                    color = stickAccent,
                    topLeft = Offset(w * 0.69f, h * 0.03f),
                    size = Size(trigW * rightTrigger.coerceIn(0f, 1f), trigH),
                    cornerRadius = CornerRadius(4.dp.toPx(), 4.dp.toPx()),
                )
            }
        }

        // Helper to anchor interactive button caps at normalized coordinates inside the diagram
        @Composable
        fun placeCap(btn: GamepadButton, u: Float, v: Float, capCompact: Boolean = compact) {
            Box(
                modifier = Modifier.offset {
                    IntOffset((wPx * u).roundToInt(), (hPx * v).roundToInt())
                },
            ) {
                GamepadButtonCap(
                    button = btn,
                    layout = layout,
                    pressed = btn in pressedButtons,
                    selected = btn == selectedButton,
                    compact = capCompact,
                    onClick = onButtonClick?.let { cb -> { cb(btn) } },
                )
            }
        }

        // Triggers & Shoulders
        placeCap(GamepadButton.LT, 0.16f, 0.08f, capCompact = true)
        placeCap(GamepadButton.RT, 0.72f, 0.08f, capCompact = true)
        placeCap(GamepadButton.LB, 0.18f, 0.20f, capCompact = true)
        placeCap(GamepadButton.RB, 0.70f, 0.20f, capCompact = true)

        // System buttons
        placeCap(GamepadButton.SELECT, 0.36f, 0.31f, capCompact = true)
        placeCap(GamepadButton.START, 0.54f, 0.31f, capCompact = true)

        // D-Pad Cross (left side)
        placeCap(GamepadButton.DPAD_UP, 0.18f, 0.35f, capCompact = true)
        placeCap(GamepadButton.DPAD_LEFT, 0.11f, 0.46f, capCompact = true)
        placeCap(GamepadButton.DPAD_RIGHT, 0.25f, 0.46f, capCompact = true)
        placeCap(GamepadButton.DPAD_DOWN, 0.18f, 0.57f, capCompact = true)

        // Face Diamond (right side)
        placeCap(GamepadButton.NORTH, 0.75f, 0.32f, capCompact = compact)
        placeCap(GamepadButton.WEST, 0.67f, 0.44f, capCompact = compact)
        placeCap(GamepadButton.EAST, 0.83f, 0.44f, capCompact = compact)
        placeCap(GamepadButton.SOUTH, 0.75f, 0.56f, capCompact = compact)

        // Stick clicks (L3 / R3) positioned cleanly below the stick wells
        placeCap(GamepadButton.L3, 0.30f, 0.78f, capCompact = true)
        placeCap(GamepadButton.R3, 0.61f, 0.78f, capCompact = true)
    }
}

/**
 * Real-time controller status panel for Home & Diagnostics:
 * shows live sticks, trigger bars, interactive controller button diagram, event rate,
 * calibration badge, and read-only mapped action preview.
 */
@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun LiveControllerStatusPanel(
    reading: ControllerReading,
    previewActions: List<String>,
    calibrationSourceLabel: String,
    mappingReady: Boolean,
    modifier: Modifier = Modifier,
) {
    val state = reading.state
    val layout = reading.profile.layout
    val pressed = GamepadButtonGlyphs.pressedButtonsFrom(state)

    Column(
        modifier = modifier.fillMaxWidth(),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Column(Modifier.weight(1f)) {
                Text(
                    text = "${reading.profile.brand} · ${reading.profile.modelName}",
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = FontWeight.SemiBold,
                )
                Text(
                    text = "${reading.transport} · ${layout.title} 布局 · $calibrationSourceLabel",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            if (reading.eventRateHz > 0.5f) {
                StatusPill(
                    text = String.format(Locale.ROOT, "%.0f Hz", reading.eventRateHz),
                    tone = StatusTone.INFO,
                )
            }
        }

        FlowRow(
            horizontalArrangement = Arrangement.spacedBy(6.dp),
            verticalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            StatusPill(
                text = "已识别 · ${reading.profile.compatibility.label}",
                tone = if (reading.usableForGame) StatusTone.SUCCESS else StatusTone.WARNING,
            )
            StatusPill(
                text = if (reading.inputVerified) "输入已响应" else "请按任意键测试",
                tone = if (reading.inputVerified) StatusTone.SUCCESS else StatusTone.NEUTRAL,
            )
            StatusPill(
                text = if (mappingReady) "映射就绪" else "待激活权限",
                tone = if (mappingReady) StatusTone.SUCCESS else StatusTone.WARNING,
            )
        }

        // Live controller silhouette showing button presses, stick motion, and trigger depth
        InteractiveGamepadDiagram(
            layout = layout,
            pressedButtons = pressed,
            leftStickX = state.leftStickX,
            leftStickY = state.leftStickY,
            rightStickX = state.rightStickX,
            rightStickY = state.rightStickY,
            leftTrigger = state.leftTrigger,
            rightTrigger = state.rightTrigger,
        )

        // Precise tabular live telemetry row
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(10.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                Text(
                    text = String.format(
                        Locale.ROOT,
                        "LS (%+.2f, %+.2f) · %s %.0f%%",
                        state.leftStickX,
                        state.leftStickY,
                        GamepadButtonGlyphs.label(GamepadButton.LT, layout),
                        state.leftTrigger * 100f,
                    ),
                    fontFamily = FontFamily.Monospace,
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                LinearProgressIndicator(
                    progress = { state.leftTrigger.coerceIn(0f, 1f) },
                    modifier = Modifier.fillMaxWidth().height(5.dp).clip(RoundedCornerShape(4.dp)),
                )
            }
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                Text(
                    text = String.format(
                        Locale.ROOT,
                        "RS (%+.2f, %+.2f) · %s %.0f%%",
                        state.rightStickX,
                        state.rightStickY,
                        GamepadButtonGlyphs.label(GamepadButton.RT, layout),
                        state.rightTrigger * 100f,
                    ),
                    fontFamily = FontFamily.Monospace,
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                LinearProgressIndicator(
                    progress = { state.rightTrigger.coerceIn(0f, 1f) },
                    modifier = Modifier.fillMaxWidth().height(5.dp).clip(RoundedCornerShape(4.dp)),
                )
            }
        }

        Surface(
            modifier = Modifier.fillMaxWidth(),
            shape = PetitSubShape,
            color = MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.6f),
        ) {
            Row(
                modifier = Modifier.padding(horizontal = 12.dp, vertical = 8.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Text(
                    text = "实时动作",
                    style = MaterialTheme.typography.labelMedium,
                    color = MaterialTheme.colorScheme.primary,
                    fontWeight = FontWeight.SemiBold,
                )
                Spacer(Modifier.width(2.dp))
                Text(
                    text = if (previewActions.isEmpty()) "等待摇杆或按键输入…" else previewActions.joinToString(" · "),
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurface,
                )
            }
        }
    }
}

/**
 * Compact visual preview card showing exactly what the floating in-game control hint HUD
 * displays for the active controller layout and game mode.
 */
@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun InGameHintPreviewCard(
    title: String,
    items: List<Pair<String, String>>,
    modifier: Modifier = Modifier,
) {
    Card(
        modifier = modifier.fillMaxWidth(),
        shape = PetitSubShape,
        colors = CardDefaults.cardColors(containerColor = Color(0xFF101922)),
        border = BorderStroke(1.dp, Color(0xFF2B3E4D)),
    ) {
        Column(
            modifier = Modifier.padding(horizontal = 12.dp, vertical = 10.dp),
            verticalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            Text(
                text = title,
                style = MaterialTheme.typography.labelMedium,
                color = PetitPadColors.MintDark,
                fontWeight = FontWeight.SemiBold,
            )
            FlowRow(
                horizontalArrangement = Arrangement.spacedBy(10.dp),
                verticalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                items.forEach { (key, action) ->
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(5.dp),
                    ) {
                        Surface(
                            shape = RoundedCornerShape(6.dp),
                            color = Color(0xFF233544),
                            border = BorderStroke(1.dp, Color(0xFF3E5A6E)),
                        ) {
                            Text(
                                text = key,
                                modifier = Modifier.padding(horizontal = 6.dp, vertical = 2.dp),
                                fontSize = 11.sp,
                                fontWeight = FontWeight.SemiBold,
                                color = Color.White,
                            )
                        }
                        Text(
                            text = action,
                            fontSize = 12.sp,
                            color = Color(0xFFD6E2EA),
                        )
                    }
                }
            }
        }
    }
}
