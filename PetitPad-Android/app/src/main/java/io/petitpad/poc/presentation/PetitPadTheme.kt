package io.petitpad.poc.presentation

import android.content.Context
import android.provider.Settings
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp

internal object PetitPadColors {
    val MintDark = Color(0xFF7BE3BC)
    val MintLight = Color(0xFF0E7A56)
    val BgDark = Color(0xFF0E151B)
    val SurfaceDark = Color(0xFF16212A)
    val SurfaceElevatedDark = Color(0xFF1D2B36)
    val OutlineDark = Color(0xFF2B3E4D)
    val OnSurfaceDark = Color(0xFFE9F0F4)
    val OnSurfaceMutedDark = Color(0xFF9FB2BF)

    val BgLight = Color(0xFFF3F7F9)
    val SurfaceLight = Color(0xFFFFFFFF)
    val SurfaceElevatedLight = Color(0xFFE7EFF4)
    val OutlineLight = Color(0xFFC8D7E0)
    val OnSurfaceLight = Color(0xFF121E27)
    val OnSurfaceMutedLight = Color(0xFF4B606E)

    val SuccessGreen = Color(0xFF22C55E)
    val WarningAmber = Color(0xFFF59E0B)
    val ErrorRed = Color(0xFFEF4444)
    val InfoBlue = Color(0xFF38BDF8)

    // Authentic controller button accent colors (restrained, legible on dark & light caps)
    val PsCrossBlue = Color(0xFF60A5FA)
    val PsCircleCoral = Color(0xFFF87171)
    val PsSquarePink = Color(0xFFE879F9)
    val PsTriangleMint = Color(0xFF34D399)
    val XboxAGreen = Color(0xFF22C55E)
    val XboxBRed = Color(0xFFEF4444)
    val XboxXBlue = Color(0xFF3B82F6)
    val XboxYAmber = Color(0xFFEAB308)
}

internal val PetitCardShape = RoundedCornerShape(16.dp)
internal val PetitSubShape = RoundedCornerShape(12.dp)

@Composable
internal fun petitCardColors() = CardDefaults.cardColors(
    containerColor = MaterialTheme.colorScheme.surface,
    contentColor = MaterialTheme.colorScheme.onSurface,
)

@Composable
internal fun petitCardBorder() = BorderStroke(
    width = 1.dp,
    color = MaterialTheme.colorScheme.outlineVariant,
)

@Composable
internal fun PetitPadTheme(
    darkTheme: Boolean = isSystemInDarkTheme(),
    content: @Composable () -> Unit,
) {
    val scheme = if (darkTheme) {
        darkColorScheme(
            primary = PetitPadColors.MintDark,
            onPrimary = Color(0xFF05291C),
            primaryContainer = Color(0xFF103F31),
            onPrimaryContainer = Color(0xFFA7F3D7),
            secondary = PetitPadColors.InfoBlue,
            onSecondary = Color(0xFF062536),
            secondaryContainer = Color(0xFF153447),
            onSecondaryContainer = Color(0xFFBAE6FD),
            background = PetitPadColors.BgDark,
            surface = PetitPadColors.SurfaceDark,
            surfaceVariant = PetitPadColors.SurfaceElevatedDark,
            onBackground = PetitPadColors.OnSurfaceDark,
            onSurface = PetitPadColors.OnSurfaceDark,
            onSurfaceVariant = PetitPadColors.OnSurfaceMutedDark,
            outline = PetitPadColors.OutlineDark,
            outlineVariant = PetitPadColors.OutlineDark,
            error = PetitPadColors.ErrorRed,
            errorContainer = Color(0xFF3F161A),
            onErrorContainer = Color(0xFFFECACA),
        )
    } else {
        lightColorScheme(
            primary = PetitPadColors.MintLight,
            onPrimary = Color.White,
            primaryContainer = Color(0xFFD1FAE5),
            onPrimaryContainer = Color(0xFF064E3B),
            secondary = Color(0xFF0284C7),
            onSecondary = Color.White,
            secondaryContainer = Color(0xFFE0F2FE),
            onSecondaryContainer = Color(0xFF0C4A6E),
            background = PetitPadColors.BgLight,
            surface = PetitPadColors.SurfaceLight,
            surfaceVariant = PetitPadColors.SurfaceElevatedLight,
            onBackground = PetitPadColors.OnSurfaceLight,
            onSurface = PetitPadColors.OnSurfaceLight,
            onSurfaceVariant = PetitPadColors.OnSurfaceMutedLight,
            outline = PetitPadColors.OutlineLight,
            outlineVariant = PetitPadColors.OutlineLight,
            error = Color(0xFFDC2626),
            errorContainer = Color(0xFFFEE2E2),
            onErrorContainer = Color(0xFF7F1D1D),
        )
    }
    MaterialTheme(colorScheme = scheme, content = content)
}

internal enum class StatusTone { SUCCESS, WARNING, ERROR, INFO, NEUTRAL }

@Composable
internal fun StatusPill(
    text: String,
    tone: StatusTone,
    modifier: Modifier = Modifier,
) {
    val accent = when (tone) {
        StatusTone.SUCCESS -> PetitPadColors.SuccessGreen
        StatusTone.WARNING -> PetitPadColors.WarningAmber
        StatusTone.ERROR -> PetitPadColors.ErrorRed
        StatusTone.INFO -> MaterialTheme.colorScheme.secondary
        StatusTone.NEUTRAL -> MaterialTheme.colorScheme.onSurfaceVariant
    }
    Surface(
        modifier = modifier,
        shape = RoundedCornerShape(999.dp),
        color = accent.copy(alpha = 0.14f),
        border = BorderStroke(1.dp, accent.copy(alpha = 0.35f)),
    ) {
        Row(
            modifier = Modifier.padding(horizontal = 10.dp, vertical = 4.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            Box(
                modifier = Modifier
                    .size(7.dp)
                    .background(accent, CircleShape),
            )
            Text(
                text = text,
                style = MaterialTheme.typography.labelMedium,
                fontWeight = FontWeight.Medium,
                color = if (tone == StatusTone.NEUTRAL) MaterialTheme.colorScheme.onSurface else accent,
                maxLines = 1,
            )
        }
    }
}

internal enum class NavIconKind { HOME, GAMEPAD, MAPPING, DIAGNOSTICS }

/**
 * Clean single-weight vector icons drawn on Compose Canvas so navigation bars & rails look
 * cohesive without adding external icon font dependencies.
 */
@Composable
internal fun PetitVectorIcon(
    kind: NavIconKind,
    tint: Color,
    modifier: Modifier = Modifier,
    size: Dp = 20.dp,
) {
    Canvas(modifier = modifier.size(size)) {
        val w = this.size.width
        val h = this.size.height
        val stroke = Stroke(width = 1.9.dp.toPx(), cap = StrokeCap.Round, join = StrokeJoin.Round)
        when (kind) {
            NavIconKind.HOME -> {
                val roof = Path().apply {
                    moveTo(w * 0.14f, h * 0.48f)
                    lineTo(w * 0.50f, h * 0.16f)
                    lineTo(w * 0.86f, h * 0.48f)
                }
                val body = Path().apply {
                    moveTo(w * 0.24f, h * 0.44f)
                    lineTo(w * 0.24f, h * 0.84f)
                    lineTo(w * 0.76f, h * 0.84f)
                    lineTo(w * 0.76f, h * 0.44f)
                }
                drawPath(roof, tint, style = stroke)
                drawPath(body, tint, style = stroke)
            }
            NavIconKind.GAMEPAD -> {
                drawRoundRect(
                    color = tint,
                    topLeft = Offset(w * 0.10f, h * 0.26f),
                    size = Size(w * 0.80f, h * 0.50f),
                    cornerRadius = CornerRadius(h * 0.22f, h * 0.22f),
                    style = stroke,
                )
                // Left D-pad cross
                drawLine(tint, Offset(w * 0.24f, h * 0.51f), Offset(w * 0.40f, h * 0.51f), stroke.width, StrokeCap.Round)
                drawLine(tint, Offset(w * 0.32f, h * 0.43f), Offset(w * 0.32f, h * 0.59f), stroke.width, StrokeCap.Round)
                // Right face dots
                drawCircle(tint, radius = w * 0.05f, center = Offset(w * 0.65f, h * 0.45f))
                drawCircle(tint, radius = w * 0.05f, center = Offset(w * 0.74f, h * 0.55f))
            }
            NavIconKind.MAPPING -> {
                val r = CornerRadius(3.dp.toPx(), 3.dp.toPx())
                drawRoundRect(tint, Offset(w * 0.14f, h * 0.16f), Size(w * 0.30f, h * 0.30f), r, style = stroke)
                drawRoundRect(tint, Offset(w * 0.56f, h * 0.16f), Size(w * 0.30f, h * 0.30f), r, style = stroke)
                drawRoundRect(tint, Offset(w * 0.14f, h * 0.56f), Size(w * 0.30f, h * 0.30f), r, style = stroke)
                drawRoundRect(tint, Offset(w * 0.56f, h * 0.56f), Size(w * 0.30f, h * 0.30f), r, style = stroke)
            }
            NavIconKind.DIAGNOSTICS -> {
                val shield = Path().apply {
                    moveTo(w * 0.50f, h * 0.12f)
                    lineTo(w * 0.82f, h * 0.26f)
                    lineTo(w * 0.82f, h * 0.54f)
                    quadraticTo(w * 0.82f, h * 0.78f, w * 0.50f, h * 0.88f)
                    quadraticTo(w * 0.18f, h * 0.78f, w * 0.18f, h * 0.54f)
                    lineTo(w * 0.18f, h * 0.26f)
                    close()
                }
                val check = Path().apply {
                    moveTo(w * 0.36f, h * 0.52f)
                    lineTo(w * 0.47f, h * 0.63f)
                    lineTo(w * 0.66f, h * 0.40f)
                }
                drawPath(shield, tint, style = stroke)
                drawPath(check, tint, style = stroke)
            }
        }
    }
}

internal fun isSystemAnimationEnabled(context: Context): Boolean {
    val scale = runCatching {
        Settings.Global.getFloat(context.contentResolver, Settings.Global.ANIMATOR_DURATION_SCALE, 1f)
    }.getOrDefault(1f)
    return scale > 0f
}
