package io.petitpad.poc.presentation

import android.content.Intent
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts.CreateDocument
import androidx.activity.result.contract.ActivityResultContracts.OpenDocument
import androidx.activity.result.contract.ActivityResultContracts.StartActivityForResult
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.systemBarsPadding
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
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import io.petitpad.poc.data.ImportExportManager
import io.petitpad.poc.profile.GameProfile
import io.petitpad.poc.profile.Mode
import io.petitpad.poc.profile.ProfileRepository

class GameProfileEditor : ComponentActivity() {
    private val repo by lazy { ProfileRepository(this) }
    private val transfer by lazy { ImportExportManager(this, repo) }
    private var draft by mutableStateOf(GameProfile())
    private var notice by mutableStateOf("")
    private var ids by mutableStateOf(listOf<String>())
    private var existing by mutableStateOf(false)

    private fun attempt(task: () -> Unit) {
        try {
            task()
        } catch (e: Exception) {
            notice = "无法完成 · ${e.message?.take(85)}"
        }
    }

    private fun load(id: String) = attempt {
        draft = repo.read(id)
        existing = true
        notice = ""
    }

    private fun save() {
        require(existing || draft.packageName !in ids) { "已存在同名包，请先选择对应配置" }
        if (draft.mode == Mode.TOUCH || draft.confirmed == Mode.TOUCH) {
            val b = windowManager.currentWindowMetrics.bounds
            val r = draft.radius * minOf(b.width(), b.height())
            require(
                draft.centerX * b.width() in r..(b.width() - r) &&
                    draft.centerY * b.height() in r..(b.height() - r),
            ) { "摇杆范围超出屏幕，请调整中心或偏移" }
        }
        repo.save(draft)
        existing = true
        ids = repo.ids()
        notice = "已保存并选中 ${draft.name}"
    }

    override fun onCreate(state: Bundle?) {
        super.onCreate(state)
        enableEdgeToEdge()
        ids = repo.ids()
        load(repo.selected)
        setContent {
            PetitPadTheme {
                Surface(Modifier.fillMaxSize(), color = MaterialTheme.colorScheme.background) {
                    Profiles()
                }
            }
        }
    }

    @Composable
    private fun Profiles() {
        val metrics = rememberAppLayoutMetrics()
        val editKeys = rememberLauncherForActivityResult(StartActivityForResult()) { load(repo.selected) }
        val read = rememberLauncherForActivityResult(OpenDocument()) { uri ->
            if (uri != null) attempt {
                draft = transfer.load(uri)
                existing = draft.packageName in ids
                notice = if (existing) "已预览。点保存将替换同包名配置" else "已预览。点保存导入"
            }
        }
        val write = rememberLauncherForActivityResult(CreateDocument("application/json")) { uri ->
            if (uri != null) attempt {
                transfer.write(uri, draft)
                notice = "已导出当前配置"
            }
        }

        Column(Modifier.fillMaxSize().systemBarsPadding().imePadding()) {
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = metrics.horizontalPaddingDp.dp, vertical = 10.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Text("游戏与手感配置", Modifier.weight(1f), style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.SemiBold)
                TextButton(onClick = { finish() }) { Text("返回") }
                Button(onClick = { attempt { save() } }) { Text("保存并选中") }
            }
            HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)

            AdaptiveTwoPaneContent(
                metrics = metrics,
                leftWeight = 0.46f,
                rightWeight = 0.54f,
                leftPane = {
                    if (notice.isNotEmpty()) {
                        Text(
                            text = notice,
                            color = if ("无法完成" in notice) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.primary,
                            style = MaterialTheme.typography.bodySmall,
                        )
                    }

                    Card(
                        modifier = Modifier.fillMaxWidth(),
                        shape = PetitCardShape,
                        colors = petitCardColors(),
                        border = petitCardBorder(),
                    ) {
                        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                            Text("目标游戏与应用", style = MaterialTheme.typography.titleMedium)
                            Strip {
                                OutlinedButton(onClick = {
                                    draft = GameProfile(packageName = "", name = "")
                                    existing = false
                                    notice = "填入游戏包名，先在靶场测试，再选择实际模式"
                                }) { Text("新增游戏") }
                                ids.forEach { id ->
                                    FilterChip(
                                        selected = id == draft.packageName,
                                        onClick = { load(id) },
                                        label = {
                                            Text(
                                                when (id) {
                                                    GameProfile.TEST_PACKAGE -> "输入靶场"
                                                    GameProfile.PLANET_PACKAGE -> "星布谷地"
                                                    else -> id
                                                },
                                            )
                                        },
                                    )
                                }
                            }
                            OutlinedTextField(
                                value = draft.name,
                                onValueChange = { draft = draft.copy(name = it) },
                                modifier = Modifier.fillMaxWidth(),
                                singleLine = true,
                                label = { Text("游戏名称") },
                            )
                            OutlinedTextField(
                                value = draft.packageName,
                                onValueChange = { draft = draft.copy(packageName = it.trim(), confirmed = null) },
                                modifier = Modifier.fillMaxWidth(),
                                singleLine = true,
                                readOnly = existing,
                                label = { Text("应用包名") },
                            )
                            Text("输入模式", style = MaterialTheme.typography.titleSmall)
                            Strip {
                                Mode.entries.forEach { mode ->
                                    FilterChip(draft.mode == mode, { draft = draft.copy(mode = mode) }, { Text(mode.title) })
                                }
                            }
                            if (draft.mode == Mode.AUTO) {
                                Text(
                                    "自动模式只使用您确认的结果。可先选手动模式试用，确认游戏响应后再回来设置。",
                                    style = MaterialTheme.typography.bodySmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                )
                                Strip {
                                    listOf(Mode.KEYBOARD, Mode.TOUCH).forEach { mode ->
                                        FilterChip(
                                            draft.confirmed == mode,
                                            { draft = draft.copy(confirmed = mode) },
                                            { Text("确认用${mode.title}") },
                                        )
                                    }
                                }
                            }
                            HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                            Text("屏幕布局 · ${draft.layout.name}（${draft.layout.keys.count { it.visible }} 键）", style = MaterialTheme.typography.bodySmall)
                            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                OutlinedButton(
                                    onClick = {
                                        attempt {
                                            save()
                                            editKeys.launch(Intent(this@GameProfileEditor, KeyboardEditor::class.java))
                                        }
                                    },
                                    modifier = Modifier.weight(1f),
                                ) { Text("保存并编辑键位") }
                                OutlinedButton(
                                    onClick = {
                                        attempt {
                                            save()
                                            startActivity(Intent(this@GameProfileEditor, PadEditor::class.java))
                                        }
                                    },
                                    modifier = Modifier.weight(1f),
                                ) { Text("手柄键位编辑器") }
                            }
                            Strip {
                                OutlinedButton(onClick = { read.launch(arrayOf("application/json", "text/plain")) }) { Text("导入 JSON") }
                                OutlinedButton(onClick = {
                                    attempt {
                                        repo.decode(repo.encode(draft))
                                        write.launch("${draft.packageName}.json")
                                    }
                                }) { Text("导出 JSON") }
                            }
                            Text(
                                "配置默认保存在本机。导出包含键位和按键图片，请选择可信的保存位置。",
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                    }
                },
                rightPane = {
                    Card(
                        modifier = Modifier.fillMaxWidth(),
                        shape = PetitCardShape,
                        colors = petitCardColors(),
                        border = petitCardBorder(),
                    ) {
                        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                            Text("摇杆与视角手感", style = MaterialTheme.typography.titleMedium)
                            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                                Text("实时触控用拖动摇杆替换方向键", Modifier.weight(1f), style = MaterialTheme.typography.bodySmall)
                                Switch(draft.analog, { draft = draft.copy(analog = it) })
                            }
                            Level("中心 X", draft.centerX, .05f.. .95f) { draft = draft.copy(centerX = it) }
                            Level("中心 Y", draft.centerY, .05f.. .95f) { draft = draft.copy(centerY = it) }
                            Level("最大偏移", draft.radius, .02f.. .30f) { draft = draft.copy(radius = it) }
                            Level("左摇杆死区", draft.tuning.leftDeadZone, 0f.. .6f) {
                                draft = draft.copy(deadZone = it, tuning = draft.tuning.copy(leftDeadZone = it))
                            }
                            Level("左摇杆灵敏度", draft.sensitivity, .1f..3f) { draft = draft.copy(sensitivity = it) }
                            HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                            Level("右摇杆死区", draft.tuning.rightDeadZone, 0f.. .6f) {
                                draft = draft.copy(tuning = draft.tuning.copy(rightDeadZone = it))
                            }
                            Level("视角水平灵敏度", draft.tuning.rightSensX, .1f..3f) {
                                draft = draft.copy(tuning = draft.tuning.copy(rightSensX = it))
                            }
                            Level("视角垂直灵敏度", draft.tuning.rightSensY, .1f..3f) {
                                draft = draft.copy(tuning = draft.tuning.copy(rightSensY = it))
                            }
                            Level("响应曲线", draft.tuning.responseCurve, .5f..2.5f) {
                                draft = draft.copy(tuning = draft.tuning.copy(responseCurve = it))
                            }
                            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                                Text("右摇杆反转 Y 轴", Modifier.weight(1f), style = MaterialTheme.typography.bodySmall)
                                Switch(draft.tuning.invertRightY, { draft = draft.copy(tuning = draft.tuning.copy(invertRightY = it)) })
                            }
                            HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                            Level("扳机触发阈值", draft.tuning.triggerPressThreshold, .15f.. .9f) { press ->
                                val release = draft.tuning.triggerReleaseThreshold.coerceAtMost((press - 0.05f).coerceAtLeast(0.05f))
                                draft = draft.copy(
                                    tuning = draft.tuning.copy(
                                        triggerPressThreshold = press,
                                        triggerReleaseThreshold = release,
                                    ),
                                )
                            }
                            Level("扳机释放阈值", draft.tuning.triggerReleaseThreshold, .05f.. .8f) { rel ->
                                val clamped = rel.coerceAtMost((draft.tuning.triggerPressThreshold - 0.05f).coerceAtLeast(0.05f))
                                draft = draft.copy(tuning = draft.tuning.copy(triggerReleaseThreshold = clamped))
                            }
                            Strip {
                                Text("镜头刷新率", style = MaterialTheme.typography.bodySmall)
                                listOf(60, 90, 120).forEach { hz ->
                                    FilterChip(
                                        draft.tuning.refreshRateHz == hz,
                                        { draft = draft.copy(tuning = draft.tuning.copy(refreshRateHz = hz)) },
                                        { Text("${hz}Hz") },
                                    )
                                }
                            }
                        }
                    }

                    Card(
                        modifier = Modifier.fillMaxWidth(),
                        shape = PetitCardShape,
                        colors = petitCardColors(),
                        border = petitCardBorder(),
                    ) {
                        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                            Text("游戏内提示与震动反馈", style = MaterialTheme.typography.titleMedium)
                            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                                Column(Modifier.weight(1f)) {
                                    Text("显示游戏内操作提示条", style = MaterialTheme.typography.bodyMedium)
                                    Text(
                                        "按当前手柄品牌自动切换图标，支持探索/建造/菜单光标模式提示",
                                        style = MaterialTheme.typography.bodySmall,
                                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                                    )
                                }
                                Switch(
                                    checked = draft.tuning.showInGameHints,
                                    onCheckedChange = { draft = draft.copy(tuning = draft.tuning.copy(showInGameHints = it)) },
                                )
                            }
                            HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                                Column(Modifier.weight(1f)) {
                                    Text("开启实体手柄震动反馈", style = MaterialTheme.typography.bodyMedium)
                                    Text(
                                        "仅驱动实体手柄马达，不冒用手机震动",
                                        style = MaterialTheme.typography.bodySmall,
                                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                                    )
                                }
                                Switch(
                                    checked = draft.tuning.hapticsEnabled,
                                    onCheckedChange = { draft = draft.copy(tuning = draft.tuning.copy(hapticsEnabled = it)) },
                                )
                            }
                            if (draft.tuning.hapticsEnabled) {
                                Level("震动强度", draft.tuning.hapticsIntensity, 0.1f..1.0f) {
                                    draft = draft.copy(tuning = draft.tuning.copy(hapticsIntensity = it))
                                }
                            }
                        }
                    }
                    Spacer(Modifier.height(16.dp))
                },
            )
        }
    }
}
