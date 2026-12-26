package io.petitpad.poc.presentation

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.NavigationRail
import androidx.compose.material3.NavigationRailItem
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.VerticalDivider
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp

/**
 * Window width size classes aligned with Android large-screen / foldable guidelines:
 * - COMPACT (< 600dp): Phone portrait -> Bottom NavigationBar + single scrollable column.
 * - MEDIUM (600..839dp): Foldable / landscape phone / small tablet -> NavigationRail + structured panes.
 * - EXPANDED (>= 840dp): Tablet / wide landscape -> NavigationRail + dual-pane workspace.
 */
enum class AppWidthClass(val title: String) {
    COMPACT("手机竖屏"),
    MEDIUM("折叠屏 / 横屏"),
    EXPANDED("平板宽屏"),
}

data class AdaptiveLayoutMetrics(
    val widthDp: Int,
    val heightDp: Int,
    val widthClass: AppWidthClass,
    val isLandscape: Boolean,
    val useNavigationRail: Boolean,
    val useTwoPane: Boolean,
    val contentMaxWidthDp: Int,
    val gridColumns: Int,
    val horizontalPaddingDp: Int,
) {
    companion object {
        /**
         * Pure-Kotlin breakpoint resolver (unit-testable on JVM across phones, foldables, and tablets).
         */
        fun resolve(widthDp: Int, heightDp: Int): AdaptiveLayoutMetrics {
            val safeW = widthDp.coerceAtLeast(320)
            val safeH = heightDp.coerceAtLeast(320)
            val isLandscape = safeW > safeH
            val widthClass = when {
                safeW >= 840 -> AppWidthClass.EXPANDED
                safeW >= 600 -> AppWidthClass.MEDIUM
                else -> AppWidthClass.COMPACT
            }
            val useRail = widthClass != AppWidthClass.COMPACT
            // Switch to genuine side-by-side 2-pane layout on tablets (>= 840dp) or landscape >= 720dp
            val useTwoPane = widthClass == AppWidthClass.EXPANDED || (isLandscape && safeW >= 720)
            val gridColumns = when {
                safeW >= 1000 -> 3
                safeW >= 600 -> 2
                else -> 1
            }
            val maxW = when (widthClass) {
                AppWidthClass.COMPACT -> safeW
                AppWidthClass.MEDIUM -> 900
                AppWidthClass.EXPANDED -> 1280
            }
            val pad = when (widthClass) {
                AppWidthClass.COMPACT -> 16
                AppWidthClass.MEDIUM -> 20
                AppWidthClass.EXPANDED -> 24
            }
            return AdaptiveLayoutMetrics(
                widthDp = safeW,
                heightDp = safeH,
                widthClass = widthClass,
                isLandscape = isLandscape,
                useNavigationRail = useRail,
                useTwoPane = useTwoPane,
                contentMaxWidthDp = maxW,
                gridColumns = gridColumns,
                horizontalPaddingDp = pad,
            )
        }
    }
}

@Composable
internal fun rememberAppLayoutMetrics(): AdaptiveLayoutMetrics {
    val cfg = LocalConfiguration.current
    return AdaptiveLayoutMetrics.resolve(cfg.screenWidthDp, cfg.screenHeightDp)
}

internal data class AdaptiveNavDestination(
    val id: String,
    val label: String,
    val icon: NavIconKind,
)

/**
 * Adaptive top-level navigation container:
 * - Phone (COMPACT): Material 3 bottom NavigationBar.
 * - Tablet / Foldable / Wide Landscape (MEDIUM & EXPANDED): Material 3 left NavigationRail.
 */
@Composable
internal fun AdaptiveNavigationScaffold(
    metrics: AdaptiveLayoutMetrics,
    destinations: List<AdaptiveNavDestination>,
    selectedId: String,
    onSelect: (String) -> Unit,
    topBar: @Composable () -> Unit,
    content: @Composable () -> Unit,
) {
    if (metrics.useNavigationRail) {
        Scaffold { insets ->
            Row(
                modifier = Modifier
                    .fillMaxSize()
                    .padding(insets),
            ) {
                NavigationRail(
                    containerColor = MaterialTheme.colorScheme.surface,
                ) {
                    destinations.forEach { dest ->
                        val selected = dest.id == selectedId
                        NavigationRailItem(
                            selected = selected,
                            onClick = { onSelect(dest.id) },
                            icon = {
                                PetitVectorIcon(
                                    kind = dest.icon,
                                    tint = if (selected) MaterialTheme.colorScheme.primary
                                    else MaterialTheme.colorScheme.onSurfaceVariant,
                                )
                            },
                            label = { Text(dest.label) },
                        )
                    }
                }
                VerticalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                Column(
                    modifier = Modifier
                        .weight(1f)
                        .fillMaxHeight(),
                ) {
                    topBar()
                    HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                    Box(
                        modifier = Modifier
                            .weight(1f)
                            .fillMaxWidth(),
                        contentAlignment = Alignment.TopCenter,
                    ) {
                        Box(
                            modifier = Modifier
                                .fillMaxSize()
                                .widthIn(max = metrics.contentMaxWidthDp.dp),
                        ) {
                            content()
                        }
                    }
                }
            }
        }
    } else {
        Scaffold(
            bottomBar = {
                Column {
                    HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                    NavigationBar(containerColor = MaterialTheme.colorScheme.surface) {
                        destinations.forEach { dest ->
                            val selected = dest.id == selectedId
                            NavigationBarItem(
                                selected = selected,
                                onClick = { onSelect(dest.id) },
                                icon = {
                                    PetitVectorIcon(
                                        kind = dest.icon,
                                        tint = if (selected) MaterialTheme.colorScheme.primary
                                        else MaterialTheme.colorScheme.onSurfaceVariant,
                                    )
                                },
                                label = { Text(dest.label) },
                            )
                        }
                    }
                }
            },
        ) { insets ->
            Column(
                modifier = Modifier
                    .fillMaxSize()
                    .padding(insets),
            ) {
                topBar()
                HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                Box(
                    modifier = Modifier
                        .weight(1f)
                        .fillMaxWidth(),
                ) {
                    content()
                }
            }
        }
    }
}

/**
 * Restructures secondary screens cleanly between phone single-column scroll and
 * tablet/landscape independent two-pane workspace (never stretches phone cards to 1000dp!).
 */
@Composable
internal fun AdaptiveTwoPaneContent(
    metrics: AdaptiveLayoutMetrics,
    modifier: Modifier = Modifier,
    leftWeight: Float = 0.48f,
    rightWeight: Float = 0.52f,
    paneSpacing: Dp = 16.dp,
    itemSpacing: Dp = 12.dp,
    leftPane: @Composable ColumnScope.() -> Unit,
    rightPane: @Composable ColumnScope.() -> Unit,
) {
    val pad = metrics.horizontalPaddingDp.dp
    if (metrics.useTwoPane) {
        Box(
            modifier = modifier.fillMaxSize(),
            contentAlignment = Alignment.TopCenter,
        ) {
            Row(
                modifier = Modifier
                    .fillMaxSize()
                    .widthIn(max = metrics.contentMaxWidthDp.dp)
                    .padding(horizontal = pad, vertical = 12.dp),
                horizontalArrangement = Arrangement.spacedBy(paneSpacing),
            ) {
                Column(
                    modifier = Modifier
                        .weight(leftWeight)
                        .fillMaxHeight()
                        .verticalScroll(rememberScrollState()),
                    verticalArrangement = Arrangement.spacedBy(itemSpacing),
                    content = leftPane,
                )
                Column(
                    modifier = Modifier
                        .weight(rightWeight)
                        .fillMaxHeight()
                        .verticalScroll(rememberScrollState()),
                    verticalArrangement = Arrangement.spacedBy(itemSpacing),
                    content = rightPane,
                )
            }
        }
    } else {
        Column(
            modifier = modifier
                .fillMaxSize()
                .verticalScroll(rememberScrollState())
                .padding(horizontal = pad, vertical = 12.dp),
            verticalArrangement = Arrangement.spacedBy(itemSpacing),
        ) {
            leftPane()
            rightPane()
        }
    }
}
