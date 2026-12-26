package io.petitpad.poc.activation

import android.view.HapticFeedbackConstants
import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.FastOutSlowInEasing
import androidx.compose.animation.core.tween
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.PathMeasure
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Dialog
import io.petitpad.poc.presentation.PetitPadColors
import io.petitpad.poc.presentation.isSystemAnimationEnabled

internal enum class SuccessFeedbackKind(
    val title: String,
    val description: String,
    val primaryButton: String,
) {
    PAIRING_SUCCESS(
        title = "配对成功",
        description = "PetitPad 已完成无线调试配对，现在可以启动手柄映射服务。",
        primaryButton = "启动映射服务",
    ),
    ACTIVATION_SUCCESS(
        title = "激活成功",
        description = "手柄映射服务已准备就绪，现在可以连接手柄并开始游戏。",
        primaryButton = "开始使用",
    ),
}

@Composable
internal fun SuccessFeedbackDialog(
    kind: SuccessFeedbackKind,
    onPrimaryAction: () -> Unit,
    onDismiss: () -> Unit,
) {
    val context = LocalContext.current
    val view = LocalView.current
    val animate = remember(context) { isSystemAnimationEnabled(context) }
    val circleScale = remember { Animatable(if (animate) 0.2f else 1f) }
    val checkProgress = remember { Animatable(if (animate) 0f else 1f) }

    LaunchedEffect(kind) {
        // Single gentle haptic feedback respecting system vibration settings.
        view.performHapticFeedback(HapticFeedbackConstants.CONFIRM)
        if (animate) {
            circleScale.animateTo(
                targetValue = 1f,
                animationSpec = tween(durationMillis = 190, easing = FastOutSlowInEasing),
            )
            checkProgress.animateTo(
                targetValue = 1f,
                animationSpec = tween(durationMillis = 210, easing = FastOutSlowInEasing),
            )
        }
    }

    Dialog(onDismissRequest = onDismiss) {
        Surface(
            shape = RoundedCornerShape(24.dp),
            color = MaterialTheme.colorScheme.surface,
            tonalElevation = 6.dp,
        ) {
            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 24.dp, vertical = 28.dp),
                horizontalAlignment = Alignment.CenterHorizontally,
                verticalArrangement = Arrangement.spacedBy(14.dp),
            ) {
                Canvas(modifier = Modifier.size(72.dp)) {
                    val radius = (size.minDimension / 2f) * circleScale.value
                    drawCircle(
                        color = PetitPadColors.SuccessGreen,
                        radius = radius,
                        center = center,
                    )
                    if (checkProgress.value > 0f) {
                        val fullCheck = Path().apply {
                            moveTo(size.width * 0.28f, size.height * 0.52f)
                            lineTo(size.width * 0.44f, size.height * 0.68f)
                            lineTo(size.width * 0.74f, size.height * 0.36f)
                        }
                        val measure = PathMeasure().apply { setPath(fullCheck, false) }
                        val segment = Path()
                        measure.getSegment(0f, measure.length * checkProgress.value, segment, true)
                        drawPath(
                            path = segment,
                            color = Color.White,
                            style = Stroke(
                                width = 6.dp.toPx(),
                                cap = StrokeCap.Round,
                                join = StrokeJoin.Round,
                            ),
                        )
                    }
                }
                Text(
                    text = kind.title,
                    style = MaterialTheme.typography.headlineSmall,
                    textAlign = TextAlign.Center,
                )
                Text(
                    text = kind.description,
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    textAlign = TextAlign.Center,
                )
                Button(
                    onClick = onPrimaryAction,
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Text(kind.primaryButton)
                }
                TextButton(onClick = onDismiss) {
                    Text("稍后再说")
                }
            }
        }
    }
}
