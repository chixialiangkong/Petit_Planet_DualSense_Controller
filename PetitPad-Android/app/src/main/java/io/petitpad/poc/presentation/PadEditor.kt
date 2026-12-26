package io.petitpad.poc.presentation

import android.graphics.ImageDecoder
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.Image
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.systemBarsPadding
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import io.petitpad.poc.controller.ButtonLayoutFamily
import io.petitpad.poc.controller.GamepadButton
import io.petitpad.poc.mapping.PcOutput
import io.petitpad.poc.mapping.PcPetitPlanetCatalog
import io.petitpad.poc.mapping.PcTriggerMode
import io.petitpad.poc.profile.PadBindings
import io.petitpad.poc.profile.PadButton
import io.petitpad.poc.profile.PadTouch
import io.petitpad.poc.profile.Presets
import io.petitpad.poc.profile.ProfileRepository
import java.util.Locale
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

class PadEditor : ComponentActivity() {
    @OptIn(ExperimentalLayoutApi::class)
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        val repo = ProfileRepository(this)
        val profile = runCatching { repo.read() }.getOrNull() ?: return finish()

        setContent {
            PetitPadTheme {
                Surface(Modifier.fillMaxSize(), color = MaterialTheme.colorScheme.background) {
                    val metrics = rememberAppLayoutMetrics()
                    var codes by rememberSaveable { mutableStateOf(profile.buttons.wire()) }
                    var pcSchemeEnabled by rememberSaveable { mutableStateOf(profile.tuning.pcSchemeEnabled) }
                    var pcHybridTouch by rememberSaveable { mutableStateOf(profile.tuning.pcHybridTouch) }
                    var pcFullTouch by rememberSaveable { mutableStateOf(profile.tuning.pcFullTouch) }
                    var showInGameHints by rememberSaveable { mutableStateOf(profile.tuning.showInGameHints) }
                    var showTouchDebug by rememberSaveable { mutableStateOf(profile.tuning.showTouchDebugOverlay) }
                    var analogLeft by rememberSaveable { mutableStateOf(profile.analog) }
                    var stickCenterX by rememberSaveable { mutableFloatStateOf(profile.centerX) }
                    var stickCenterY by rememberSaveable { mutableFloatStateOf(profile.centerY) }
                    var previewLayout by remember { mutableStateOf(ButtonLayoutFamily.XBOX) }
                    var editorTab by rememberSaveable { mutableIntStateOf(0) } // 0 = 单键与截图, 1 = 30项动作总览
                    var actionGroupFilter by rememberSaveable { mutableStateOf("all") }
                    var searchQuery by rememberSaveable { mutableStateOf("") }
                    var selectedDiagramButton by remember { mutableStateOf<GamepadButton?>(null) }

                    var calibratingStick by remember { mutableStateOf(false) }
                    var editing by remember { mutableStateOf<PadButton?>(null) }
                    var message by remember { mutableStateOf("") }
                    val choices = remember { mapOf("不映射" to 0) + PadTouch.labels + Presets.codes }
                    var screenshot by remember { mutableStateOf<ImageBitmap?>(null) }
                    var calibrating by remember { mutableStateOf<PadButton?>(null) }
                    val scope = rememberCoroutineScope()

                    val picker = rememberLauncherForActivityResult(ActivityResultContracts.GetContent()) { uri ->
                        if (uri != null) scope.launch {
                            try {
                                screenshot = withContext(Dispatchers.IO) {
                                    val source = ImageDecoder.createSource(contentResolver, uri)
                                    ImageDecoder.decodeBitmap(source) { decoder, info, _ ->
                                        val size = info.size
                                        require(size.width > size.height)
                                        if (size.width > 1920) {
                                            decoder.setTargetSize(
                                                1920,
                                                (size.height * 1920L / size.width).toInt().coerceAtLeast(1),
                                            )
                                        }
                                    }.asImageBitmap()
                                }
                                message = "已加载游戏横屏截图，可点选左摇杆中心或任意按键直接定位坐标"
                            } catch (e: Exception) {
                                message = "请选取未裁剪的横屏游戏截图"
                            }
                        }
                    }

                    val actionToPadButton = remember {
                        mapOf(
                            "interact" to PadButton.CROSS,
                            "close_ui" to PadButton.CIRCLE,
                            "bag" to PadButton.SQUARE,
                            "planet_build" to PadButton.TRIANGLE,
                            "sprint" to PadButton.L1,
                            "star_sea" to PadButton.R1,
                            "tool_wheel" to PadButton.L2,
                            "use_tool" to PadButton.R2,
                            "map" to PadButton.UP,
                            "meal" to PadButton.DOWN,
                            "precision_plant" to PadButton.LEFT,
                            "camera" to PadButton.RIGHT,
                            "activity_center" to PadButton.OPTIONS,
                            "stow_tool" to PadButton.CREATE,
                        )
                    }

                    fun describeCode(code: Int): String {
                        val named = choices.entries.firstOrNull { it.value == code }?.key
                        if (named != null) return named
                        return if (PadTouch.isPoint(code)) {
                            String.format(Locale.ROOT, "触控 (%.2f, %.2f)", PadTouch.x(code), PadTouch.y(code))
                        } else "自定义 ($code)"
                    }

                    Column(Modifier.fillMaxSize().systemBarsPadding()) {
                        // Top bar
                        Row(
                            modifier = Modifier
                                .fillMaxWidth()
                                .padding(horizontal = metrics.horizontalPaddingDp.dp, vertical = 10.dp),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                        ) {
                            Column(Modifier.weight(1f)) {
                                Text("按键映射编辑器", style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.SemiBold)
                                Text(
                                    "${profile.name} · ${if (pcSchemeEnabled && pcFullTouch) "全触控手游" else if (pcSchemeEnabled && pcHybridTouch) "PC 混合" else "自定义键位"}",
                                    style = MaterialTheme.typography.bodySmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                )
                            }
                            TextButton(onClick = { finish() }) { Text("返回") }
                            Button(onClick = {
                                runCatching {
                                    val bindings = PadButton.entries.fold(PadBindings()) { b, key ->
                                        b.assign(key, codes[key.ordinal])
                                    }
                                    repo.save(
                                        profile.copy(
                                            buttons = bindings,
                                            analog = analogLeft || (pcSchemeEnabled && pcFullTouch),
                                            centerX = stickCenterX,
                                            centerY = stickCenterY,
                                            tuning = profile.tuning.copy(
                                                pcSchemeEnabled = pcSchemeEnabled,
                                                pcHybridTouch = pcHybridTouch,
                                                pcFullTouch = pcFullTouch,
                                                showInGameHints = showInGameHints,
                                                showTouchDebugOverlay = showTouchDebug,
                                            ),
                                        ),
                                    )
                                }.onSuccess { finish() }.onFailure { message = "保存失败，请检查游戏配置" }
                            }) { Text("保存") }
                        }
                        HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)

                        AdaptiveTwoPaneContent(
                            metrics = metrics,
                            leftWeight = 0.45f,
                            rightWeight = 0.55f,
                            leftPane = {
                                if (message.isNotEmpty()) {
                                    Text(
                                        text = message,
                                        color = if ("失败" in message || "请选取" in message) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.primary,
                                        style = MaterialTheme.typography.bodySmall,
                                    )
                                }

                                // Interactive Controller Diagram Card
                                Card(
                                    modifier = Modifier.fillMaxWidth(),
                                    shape = PetitCardShape,
                                    colors = petitCardColors(),
                                    border = petitCardBorder(),
                                ) {
                                    Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                                        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                                            Text("点击手柄按键直接编辑", Modifier.weight(1f), style = MaterialTheme.typography.titleMedium)
                                            StatusPill(text = previewLayout.title, tone = StatusTone.INFO)
                                        }
                                        FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                            listOf(
                                                ButtonLayoutFamily.XBOX to "Xbox",
                                                ButtonLayoutFamily.PLAYSTATION to "PS",
                                                ButtonLayoutFamily.NINTENDO to "Switch",
                                            ).forEach { (fam, lbl) ->
                                                FilterChip(
                                                    selected = previewLayout == fam,
                                                    onClick = { previewLayout = fam },
                                                    label = { Text(lbl) },
                                                )
                                            }
                                        }
                                        InteractiveGamepadDiagram(
                                            layout = previewLayout,
                                            selectedButton = selectedDiagramButton,
                                            onButtonClick = { gb ->
                                                selectedDiagramButton = gb
                                                GamepadButtonGlyphs.toPadButton(gb)?.let { padBtn ->
                                                    editing = padBtn
                                                }
                                            },
                                        )
                                        selectedDiagramButton?.let { gb ->
                                            val pb = GamepadButtonGlyphs.toPadButton(gb)
                                            if (pb != null) {
                                                Text(
                                                    text = "当前选中：${GamepadButtonGlyphs.label(gb, previewLayout)} -> ${describeCode(codes[pb.ordinal])}",
                                                    style = MaterialTheme.typography.bodySmall,
                                                    color = MaterialTheme.colorScheme.primary,
                                                )
                                            }
                                        }
                                    }
                                }

                                // Scheme & Screenshot Calibration Card
                                Card(
                                    modifier = Modifier.fillMaxWidth(),
                                    shape = PetitCardShape,
                                    colors = petitCardColors(),
                                    border = petitCardBorder(),
                                ) {
                                    Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                                        Text("映射方案与截图定位", style = MaterialTheme.typography.titleMedium)
                                        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                                            Column(Modifier.weight(1f)) {
                                                Text("《星布谷地》30 项完整方案", style = MaterialTheme.typography.titleSmall)
                                                Text(
                                                    "LB/RB 组合键 · 长按←建造模式 · RB 切工具组",
                                                    style = MaterialTheme.typography.bodySmall,
                                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                                )
                                            }
                                            Switch(checked = pcSchemeEnabled, onCheckedChange = { pcSchemeEnabled = it })
                                        }
                                        if (pcSchemeEnabled) {
                                            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                                                Text("全触控手游模式（推荐）", Modifier.weight(1f), style = MaterialTheme.typography.bodySmall)
                                                Switch(checked = pcFullTouch, onCheckedChange = {
                                                    pcFullTouch = it
                                                    if (it) {
                                                        pcHybridTouch = true
                                                        analogLeft = true
                                                    }
                                                })
                                            }
                                            if (!pcFullTouch) {
                                                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                                                    Text("PC 混合触控（视角 + 冲刺/背包触点）", Modifier.weight(1f), style = MaterialTheme.typography.bodySmall)
                                                    Switch(checked = pcHybridTouch, onCheckedChange = { pcHybridTouch = it })
                                                }
                                            }
                                        }
                                        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                                            Text("游戏内显示操作提示条", Modifier.weight(1f), style = MaterialTheme.typography.bodySmall)
                                            Switch(checked = showInGameHints, onCheckedChange = { showInGameHints = it })
                                        }
                                        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                                            Text("游戏内触点可视化调试叠加", Modifier.weight(1f), style = MaterialTheme.typography.bodySmall)
                                            Switch(checked = showTouchDebug, onCheckedChange = { showTouchDebug = it })
                                        }
                                        HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                                        Text(
                                            String.format(
                                                Locale.ROOT,
                                                "左摇杆中心：(%.3f, %.3f) · %s",
                                                stickCenterX,
                                                stickCenterY,
                                                if (analogLeft || (pcSchemeEnabled && pcFullTouch)) "模拟触控摇杆" else "WASD 键盘",
                                            ),
                                            fontFamily = FontFamily.Monospace,
                                            style = MaterialTheme.typography.labelSmall,
                                            color = MaterialTheme.colorScheme.primary,
                                        )
                                        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                                            Button(onClick = { picker.launch("image/*") }) {
                                                Text(if (screenshot == null) "导入横屏截图校准" else "更换游戏截图")
                                            }
                                            if (screenshot != null) {
                                                OutlinedButton(onClick = { calibratingStick = true }) {
                                                    Text("定位左摇杆中心")
                                                }
                                            }
                                            TextButton(onClick = {
                                                pcSchemeEnabled = false
                                                pcFullTouch = false
                                                codes = PadTouch.planet.wire()
                                                message = "已载入单键混合预设"
                                            }) { Text("单键混合预设") }
                                            TextButton(onClick = {
                                                codes = PadBindings().wire()
                                                message = "已恢复默认键位覆盖"
                                            }) { Text("恢复默认") }
                                        }
                                    }
                                }
                            },
                            rightPane = {
                                // Editor View Tabs
                                FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                    FilterChip(
                                        selected = editorTab == 0,
                                        onClick = { editorTab = 0 },
                                        label = { Text("按键与触控坐标列表") },
                                    )
                                    FilterChip(
                                        selected = editorTab == 1,
                                        onClick = { editorTab = 1 },
                                        label = { Text("《星布谷地》30 项动作方案") },
                                    )
                                }

                                if (editorTab == 0) {
                                    Card(
                                        modifier = Modifier.fillMaxWidth(),
                                        shape = PetitCardShape,
                                        colors = petitCardColors(),
                                        border = petitCardBorder(),
                                    ) {
                                        Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                                            Text("点击任意按键更改输出或截图定位", style = MaterialTheme.typography.titleMedium)
                                            PadButton.entries.chunked(2).forEach { pair ->
                                                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                                    pair.forEach { button ->
                                                        val code = codes[button.ordinal]
                                                        val isTouch = PadTouch.isPoint(code)
                                                        OutlinedButton(
                                                            modifier = Modifier.weight(1f),
                                                            onClick = { editing = button },
                                                            contentPadding = PaddingValues(horizontal = 10.dp, vertical = 10.dp),
                                                        ) {
                                                            Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                                                                Text(
                                                                    text = GamepadButtonGlyphs.labelForPadButton(button, previewLayout),
                                                                    style = MaterialTheme.typography.labelLarge,
                                                                    fontWeight = FontWeight.SemiBold,
                                                                )
                                                                Text(
                                                                    text = describeCode(code),
                                                                    style = MaterialTheme.typography.labelSmall,
                                                                    color = if (isTouch) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.onSurfaceVariant,
                                                                    maxLines = 1,
                                                                )
                                                            }
                                                        }
                                                    }
                                                }
                                            }
                                        }
                                    }
                                } else {
                                    Card(
                                        modifier = Modifier.fillMaxWidth(),
                                        shape = PetitCardShape,
                                        colors = petitCardColors(),
                                        border = petitCardBorder(),
                                    ) {
                                        Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                                            Text("30 项动作组合键与触点坐标", style = MaterialTheme.typography.titleMedium)
                                            OutlinedTextField(
                                                value = searchQuery,
                                                onValueChange = { searchQuery = it },
                                                modifier = Modifier.fillMaxWidth(),
                                                singleLine = true,
                                                label = { Text("搜索动作（如：工具、背包、建造、撤销）") },
                                            )
                                            FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                                listOf("all" to "全部", "core" to "核心", "menu" to "菜单", "build" to "建造").forEach { (g, lbl) ->
                                                    FilterChip(
                                                        selected = actionGroupFilter == g,
                                                        onClick = { actionGroupFilter = g },
                                                        label = { Text(lbl) },
                                                    )
                                                }
                                            }
                                            val buildBindings = remember { PcPetitPlanetCatalog.effectiveBindings(buildMode = true, toolGroup = 0) }
                                            val q = searchQuery.trim().lowercase(Locale.ROOT)
                                            val visibleActions = PcPetitPlanetCatalog.ACTIONS.filter { spec ->
                                                (actionGroupFilter == "all" || spec.group == actionGroupFilter) &&
                                                    (q.isEmpty() || q in spec.name.lowercase(Locale.ROOT) || q in spec.id.lowercase(Locale.ROOT))
                                            }
                                            visibleActions.forEach { spec ->
                                                val chords = if (spec.group == "build") buildBindings[spec.id].orEmpty() else spec.defaultChords
                                                val padOverrideBtn = actionToPadButton[spec.id]
                                                val customCode = padOverrideBtn?.let { codes[it.ordinal] }
                                                val outputDesc = when {
                                                    customCode != null && PadTouch.isPoint(customCode) ->
                                                        String.format(Locale.ROOT, "已校准触点 (%.2f, %.2f)", PadTouch.x(customCode), PadTouch.y(customCode))
                                                    spec.touchOutput is PcOutput.TouchFraction ->
                                                        String.format(Locale.ROOT, "默认触点 (%.2f, %.2f)", spec.touchOutput.u, spec.touchOutput.v)
                                                    spec.touchOutput is PcOutput.SystemBack -> "系统返回（关闭界面，不误触背包）"
                                                    spec.touchOutput is PcOutput.ToggleBuildMode -> "切换建造模式"
                                                    spec.touchOutput is PcOutput.CycleBuildToolGroup -> "循环切换工具组"
                                                    else -> "键盘输出"
                                                }
                                                Row(
                                                    modifier = Modifier
                                                        .fillMaxWidth()
                                                        .let { m ->
                                                            if (padOverrideBtn != null) m.clickable { editing = padOverrideBtn }
                                                            else m
                                                        }
                                                        .padding(vertical = 6.dp),
                                                    verticalAlignment = Alignment.CenterVertically,
                                                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                                                ) {
                                                    Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                                                        Text(spec.name, style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.Medium)
                                                        Text(
                                                            outputDesc,
                                                            style = MaterialTheme.typography.labelSmall,
                                                            color = if (customCode != null && PadTouch.isPoint(customCode)) MaterialTheme.colorScheme.primary
                                                            else MaterialTheme.colorScheme.onSurfaceVariant,
                                                        )
                                                    }
                                                    if (chords.isNotEmpty()) {
                                                        ChordBadgeRow(
                                                            chord = chords.first(),
                                                            layout = previewLayout,
                                                            isLongPress = spec.mode == PcTriggerMode.LONG,
                                                        )
                                                    }
                                                    if (padOverrideBtn != null && screenshot != null) {
                                                        TextButton(onClick = { calibrating = padOverrideBtn }) { Text("定位") }
                                                    }
                                                }
                                                HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant.copy(alpha = 0.5f))
                                            }
                                        }
                                    }
                                }
                                Spacer(Modifier.height(16.dp))
                            },
                        )
                    }

                    editing?.let { button ->
                        AlertDialog(
                            onDismissRequest = { editing = null },
                            title = { Text("${GamepadButtonGlyphs.labelForPadButton(button, previewLayout)} 的映射输出") },
                            text = {
                                LazyVerticalGrid(
                                    columns = GridCells.Adaptive(76.dp),
                                    modifier = Modifier.heightIn(max = 360.dp),
                                ) {
                                    items(choices.entries.toList()) { (label, key) ->
                                        TextButton(
                                            contentPadding = PaddingValues(4.dp),
                                            onClick = {
                                                codes = codes.copyOf().also { it[button.ordinal] = key }
                                                editing = null
                                            },
                                        ) { Text(label) }
                                    }
                                }
                            },
                            dismissButton = {
                                if (screenshot != null) {
                                    TextButton(onClick = {
                                        editing = null
                                        calibrating = button
                                    }) { Text("在截图上定位") }
                                }
                            },
                            confirmButton = { TextButton(onClick = { editing = null }) { Text("取消") } },
                        )
                    }

                    calibrating?.let { button ->
                        Calibrate(
                            bitmap = checkNotNull(screenshot),
                            label = GamepadButtonGlyphs.labelForPadButton(button, previewLayout),
                            initial = codes[button.ordinal],
                            cancel = { calibrating = null },
                        ) { code ->
                            codes = codes.copyOf().also { it[button.ordinal] = code }
                            calibrating = null
                            message = "已更新 ${GamepadButtonGlyphs.labelForPadButton(button, previewLayout)} 触控坐标"
                        }
                    }

                    if (calibratingStick && screenshot != null) {
                        Calibrate(
                            bitmap = checkNotNull(screenshot),
                            label = "左摇杆中心",
                            initial = PadTouch.point(stickCenterX.coerceIn(0.05f, 0.95f), stickCenterY.coerceIn(0.05f, 0.95f)),
                            cancel = { calibratingStick = false },
                        ) { code ->
                            stickCenterX = PadTouch.x(code).coerceIn(0.05f, 0.95f)
                            stickCenterY = PadTouch.y(code).coerceIn(0.05f, 0.95f)
                            analogLeft = true
                            calibratingStick = false
                            message = "已更新左摇杆触控中心"
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun Calibrate(
    bitmap: ImageBitmap,
    label: String,
    initial: Int,
    cancel: () -> Unit,
    apply: (Int) -> Unit,
) {
    var point by remember { mutableIntStateOf(initial) }
    val accent = MaterialTheme.colorScheme.primary
    Dialog(onDismissRequest = cancel, properties = DialogProperties(usePlatformDefaultWidth = false)) {
        Surface(color = MaterialTheme.colorScheme.background) {
            Column(
                Modifier.systemBarsPadding().padding(12.dp),
                horizontalAlignment = Alignment.CenterHorizontally,
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    Column(Modifier.weight(1f)) {
                        Text("点击截图定位：$label", style = MaterialTheme.typography.titleMedium)
                        if (PadTouch.isPoint(point)) {
                            Text(
                                String.format(Locale.ROOT, "归一化坐标 (%.3f, %.3f)", PadTouch.x(point), PadTouch.y(point)),
                                fontFamily = FontFamily.Monospace,
                                style = MaterialTheme.typography.labelSmall,
                                color = accent,
                            )
                        }
                    }
                    TextButton(onClick = cancel) { Text("取消") }
                    Button(onClick = { apply(point) }, enabled = PadTouch.isPoint(point)) { Text("确定") }
                }
                Box(
                    Modifier
                        .aspectRatio(bitmap.width.toFloat() / bitmap.height)
                        .pointerInput(bitmap) {
                            detectTapGestures { p ->
                                point = PadTouch.point(
                                    (p.x / size.width).coerceIn(0f, 1f),
                                    (p.y / size.height).coerceIn(0f, 1f),
                                )
                            }
                        },
                ) {
                    Image(bitmap, "游戏截图", Modifier.fillMaxSize())
                    if (PadTouch.isPoint(point)) Canvas(Modifier.matchParentSize()) {
                        val cx = PadTouch.x(point) * size.width
                        val cy = PadTouch.y(point) * size.height
                        val center = Offset(cx, cy)
                        val r = 12.dp.toPx()
                        drawCircle(Color.Black.copy(alpha = 0.7f), r, center, style = Stroke(4.5.dp.toPx()))
                        drawCircle(accent, r, center, style = Stroke(2.2.dp.toPx()))
                        drawLine(accent, Offset(cx - r * 1.4f, cy), Offset(cx + r * 1.4f, cy), 1.5.dp.toPx())
                        drawLine(accent, Offset(cx, cy - r * 1.4f), Offset(cx, cy + r * 1.4f), 1.5.dp.toPx())
                    }
                }
            }
        }
    }
}
