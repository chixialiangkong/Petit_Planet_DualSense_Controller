package io.petitpad.poc.mapping

import android.view.KeyEvent.*
import io.petitpad.poc.controller.GamepadButton
import io.petitpad.poc.controller.GamepadButton.*

enum class PcTriggerMode { HOLD, TAP, LONG }

sealed interface PcOutput {
    data class Keys(val keyCodes: List<Int>) : PcOutput
    data class TouchFraction(val slotId: Int, val u: Float, val v: Float) : PcOutput
    data object SystemBack : PcOutput
    data object ToggleBuildMode : PcOutput
    data object CycleBuildToolGroup : PcOutput
    data object None : PcOutput
}

data class PcChord(val modifier: GamepadButton?, val key: GamepadButton)

data class PcActionSpec(
    val id: String,
    val name: String,
    val group: String, // "core" | "menu" | "build"
    val mode: PcTriggerMode,
    val defaultChords: List<PcChord>,
    val keyOutput: PcOutput,
    val hybridOutput: PcOutput = keyOutput,
    val touchOutput: PcOutput = hybridOutput,
)

data class PcActionFrame(
    val heldActions: Set<String>,
    val tappedActions: Set<String>,
    val activeModifiers: Set<GamepadButton>,
)

/**
 * Full Kotlin port of PC PetitPad's 30-action《星布谷地》scheme + Build Mode 3-group tool cycling
 * + ChordResolver anti-misfire state machine, adapted to run 100% locally on Android
 * using only a phone and Bluetooth/USB controller (no PC required).
 */
object PcPetitPlanetCatalog {
    const val LONG_PRESS_MS = 350L

    val BUILD_TOOL_GROUP_NAMES = listOf("道路 / 印花", "河流", "山体")
    val BUILD_TOOL_GROUPS: List<List<String>> = listOf(
        listOf("build_tool_1", "build_tool_2", "build_tool_3"),
        listOf("build_river_1", "build_river_2", "build_river_3"),
        listOf("build_hill_1", "build_hill_2", "build_hill_3"),
    )

    private fun single(btn: GamepadButton) = listOf(PcChord(null, btn))
    private fun chord(mod: GamepadButton, key: GamepadButton) = listOf(PcChord(mod, key))
    private fun keys(vararg codes: Int) = PcOutput.Keys(codes.toList())

    val ACTIONS: List<PcActionSpec> = listOf(
        // ---- Core actions ----
        PcActionSpec(
            id = "use_tool", name = "使用手持工具", group = "core",
            mode = PcTriggerMode.HOLD, defaultChords = single(RT),
            keyOutput = keys(KEYCODE_E),
            hybridOutput = PcOutput.TouchFraction(201, 0.885f, 0.720f),
            touchOutput = PcOutput.TouchFraction(201, 0.885f, 0.720f),
        ),
        PcActionSpec(
            id = "sprint", name = "冲刺 / 取消冲刺", group = "core",
            mode = PcTriggerMode.TAP, defaultChords = single(LB),
            keyOutput = keys(KEYCODE_SHIFT_LEFT),
            hybridOutput = PcOutput.TouchFraction(202, 0.788f, 0.818f),
            touchOutput = PcOutput.TouchFraction(202, 0.788f, 0.818f),
        ),
        PcActionSpec(
            id = "interact", name = "交互 / 拾取 / 跳跃", group = "core",
            mode = PcTriggerMode.HOLD, defaultChords = single(SOUTH),
            keyOutput = keys(KEYCODE_F),
            touchOutput = PcOutput.TouchFraction(205, 0.845f, 0.565f),
        ),
        PcActionSpec(
            id = "vault", name = "翻越 / 跳跃", group = "core",
            mode = PcTriggerMode.HOLD, defaultChords = single(SOUTH),
            keyOutput = keys(KEYCODE_SPACE),
            touchOutput = PcOutput.None,
        ),
        PcActionSpec(
            id = "close_ui", name = "关闭界面 / 返回", group = "core",
            mode = PcTriggerMode.TAP, defaultChords = single(EAST),
            keyOutput = keys(KEYCODE_ESCAPE),
            hybridOutput = keys(KEYCODE_ESCAPE),
            touchOutput = PcOutput.SystemBack,
        ),
        PcActionSpec(
            id = "context_exit", name = "退出当前场景（长按 B/○）", group = "core",
            mode = PcTriggerMode.LONG, defaultChords = single(EAST),
            keyOutput = keys(KEYCODE_ESCAPE),
            hybridOutput = PcOutput.SystemBack,
            touchOutput = PcOutput.SystemBack,
        ),
        PcActionSpec(
            id = "slow_walk", name = "慢走（长按 RB/R1）", group = "core",
            mode = PcTriggerMode.LONG, defaultChords = single(RB),
            keyOutput = keys(KEYCODE_CTRL_LEFT),
            touchOutput = PcOutput.None,
        ),
        PcActionSpec(
            id = "meal", name = "便携餐食 / 背包加餐", group = "core",
            mode = PcTriggerMode.HOLD, defaultChords = single(DPAD_DOWN),
            keyOutput = keys(KEYCODE_Z),
            touchOutput = PcOutput.TouchFraction(207, 0.720f, 0.840f),
        ),
        PcActionSpec(
            id = "stow_tool", name = "快速收起工具", group = "core",
            mode = PcTriggerMode.TAP, defaultChords = single(SELECT),
            keyOutput = keys(KEYCODE_R),
            touchOutput = PcOutput.TouchFraction(208, 0.755f, 0.560f),
        ),

        // ---- Menu & panel shortcuts ----
        PcActionSpec(
            id = "tool_wheel", name = "工具环", group = "menu",
            mode = PcTriggerMode.HOLD, defaultChords = single(LT),
            keyOutput = keys(KEYCODE_TAB),
            touchOutput = PcOutput.TouchFraction(209, 0.755f, 0.665f),
        ),
        PcActionSpec(
            id = "bag", name = "背包 / 种植快捷栏", group = "menu",
            mode = PcTriggerMode.TAP, defaultChords = listOf(PcChord(null, WEST), PcChord(RB, WEST)),
            keyOutput = keys(KEYCODE_E),
            hybridOutput = PcOutput.TouchFraction(204, 0.950f, 0.072f),
            touchOutput = PcOutput.TouchFraction(204, 0.950f, 0.072f),
        ),
        PcActionSpec(
            id = "map", name = "地图（短按 ↑）", group = "menu",
            mode = PcTriggerMode.TAP, defaultChords = single(DPAD_UP),
            keyOutput = keys(KEYCODE_M),
            touchOutput = PcOutput.TouchFraction(210, 0.910f, 0.165f),
        ),
        PcActionSpec(
            id = "emote", name = "表情动作（长按 ↑）", group = "menu",
            mode = PcTriggerMode.LONG, defaultChords = single(DPAD_UP),
            keyOutput = keys(KEYCODE_Q),
            touchOutput = PcOutput.TouchFraction(211, 0.805f, 0.072f),
        ),
        PcActionSpec(
            id = "camera", name = "相机", group = "menu",
            mode = PcTriggerMode.TAP, defaultChords = single(DPAD_RIGHT),
            keyOutput = keys(KEYCODE_C),
            touchOutput = PcOutput.TouchFraction(212, 0.855f, 0.072f),
        ),
        PcActionSpec(
            id = "starbay", name = "星湾（LB+↑）", group = "menu",
            mode = PcTriggerMode.TAP, defaultChords = chord(LB, DPAD_UP),
            keyOutput = keys(KEYCODE_X),
            touchOutput = PcOutput.TouchFraction(213, 0.053f, 0.064f),
        ),
        PcActionSpec(
            id = "guidebook", name = "生活指南（LB+↓）", group = "menu",
            mode = PcTriggerMode.TAP, defaultChords = chord(LB, DPAD_DOWN),
            keyOutput = keys(KEYCODE_G),
            touchOutput = PcOutput.TouchFraction(214, 0.069f, 0.189f),
        ),
        PcActionSpec(
            id = "lomi_trace", name = "络米足迹（LB+←）", group = "menu",
            mode = PcTriggerMode.TAP, defaultChords = chord(LB, DPAD_LEFT),
            keyOutput = keys(KEYCODE_L),
            touchOutput = PcOutput.TouchFraction(215, 0.069f, 0.189f),
        ),
        PcActionSpec(
            id = "memo", name = "备忘录（LB+→）", group = "menu",
            mode = PcTriggerMode.TAP, defaultChords = chord(LB, DPAD_RIGHT),
            keyOutput = keys(KEYCODE_J),
            touchOutput = PcOutput.TouchFraction(216, 0.069f, 0.189f),
        ),
        PcActionSpec(
            id = "chat", name = "聊天打字（LB+Y/△）", group = "menu",
            mode = PcTriggerMode.TAP, defaultChords = chord(LB, NORTH),
            keyOutput = keys(KEYCODE_ENTER),
            touchOutput = PcOutput.TouchFraction(217, 0.145f, 0.920f),
        ),
        PcActionSpec(
            id = "activity_center", name = "活动中心 / 左上角菜单（Start）", group = "menu",
            mode = PcTriggerMode.TAP, defaultChords = single(START),
            keyOutput = keys(KEYCODE_F2),
            touchOutput = PcOutput.TouchFraction(218, 0.053f, 0.064f),
        ),
        PcActionSpec(
            id = "star_sea", name = "星海唤舟（短按 RB/R1）", group = "menu",
            mode = PcTriggerMode.TAP, defaultChords = single(RB),
            keyOutput = keys(KEYCODE_F3),
            touchOutput = PcOutput.TouchFraction(219, 0.895f, 0.250f),
        ),
        PcActionSpec(
            id = "planet_build", name = "星球建设 / 任务（Y/△）", group = "menu",
            mode = PcTriggerMode.TAP, defaultChords = single(NORTH),
            keyOutput = keys(KEYCODE_K),
            touchOutput = PcOutput.TouchFraction(220, 0.069f, 0.189f),
        ),
        PcActionSpec(
            id = "precision_plant", name = "精准种植（短按 ←）", group = "menu",
            mode = PcTriggerMode.TAP, defaultChords = single(DPAD_LEFT),
            keyOutput = keys(KEYCODE_T),
            touchOutput = PcOutput.TouchFraction(221, 0.720f, 0.740f),
        ),
        PcActionSpec(
            id = "dig_soil", name = "挖土（LB+X/□）", group = "core",
            mode = PcTriggerMode.TAP, defaultChords = chord(LB, WEST),
            keyOutput = keys(KEYCODE_1),
            touchOutput = PcOutput.TouchFraction(222, 0.420f, 0.890f),
        ),
        PcActionSpec(
            id = "sow_seed", name = "撒种（LB+A/×）", group = "core",
            mode = PcTriggerMode.TAP, defaultChords = chord(LB, SOUTH),
            keyOutput = keys(KEYCODE_2),
            touchOutput = PcOutput.TouchFraction(223, 0.500f, 0.890f),
        ),
        PcActionSpec(
            id = "water_crop", name = "浇水（LB+B/○）", group = "core",
            mode = PcTriggerMode.TAP, defaultChords = chord(LB, EAST),
            keyOutput = keys(KEYCODE_3),
            touchOutput = PcOutput.TouchFraction(224, 0.580f, 0.890f),
        ),

        // ---- Build Mode actions (group = "build") ----
        PcActionSpec(
            id = "build_toggle", name = "切换建造模式（长按 ←）", group = "build",
            mode = PcTriggerMode.LONG, defaultChords = single(DPAD_LEFT),
            keyOutput = PcOutput.ToggleBuildMode,
            touchOutput = PcOutput.ToggleBuildMode,
        ),
        PcActionSpec(
            id = "build_rotate", name = "旋转物体 / 旋转印花（长按 ↑）", group = "build",
            mode = PcTriggerMode.LONG, defaultChords = emptyList(),
            keyOutput = keys(KEYCODE_E),
            touchOutput = PcOutput.TouchFraction(225, 0.885f, 0.580f),
        ),
        PcActionSpec(
            id = "build_focus", name = "找角度回到物体（Y/△）", group = "build",
            mode = PcTriggerMode.TAP, defaultChords = emptyList(),
            keyOutput = keys(KEYCODE_F),
            touchOutput = PcOutput.TouchFraction(226, 0.845f, 0.460f),
        ),
        PcActionSpec(
            id = "build_reclaim", name = "回收物品（X/□）", group = "build",
            mode = PcTriggerMode.TAP, defaultChords = emptyList(),
            keyOutput = keys(KEYCODE_R),
            touchOutput = PcOutput.TouchFraction(227, 0.785f, 0.720f),
        ),
        PcActionSpec(
            id = "build_tool_1", name = "道路·铺路 (1)", group = "build",
            mode = PcTriggerMode.TAP, defaultChords = emptyList(),
            keyOutput = keys(KEYCODE_1),
            touchOutput = PcOutput.TouchFraction(228, 0.420f, 0.890f),
        ),
        PcActionSpec(
            id = "build_tool_2", name = "道路·清除 (2)", group = "build",
            mode = PcTriggerMode.TAP, defaultChords = emptyList(),
            keyOutput = keys(KEYCODE_2),
            touchOutput = PcOutput.TouchFraction(229, 0.500f, 0.890f),
        ),
        PcActionSpec(
            id = "build_tool_3", name = "道路·修整边缘 (3)", group = "build",
            mode = PcTriggerMode.TAP, defaultChords = emptyList(),
            keyOutput = keys(KEYCODE_3),
            touchOutput = PcOutput.TouchFraction(230, 0.580f, 0.890f),
        ),
        PcActionSpec(
            id = "build_tool_4", name = "移动物品 (LB+↑ -> 4)", group = "build",
            mode = PcTriggerMode.TAP, defaultChords = emptyList(),
            keyOutput = keys(KEYCODE_4),
            touchOutput = PcOutput.TouchFraction(231, 0.660f, 0.890f),
        ),
        PcActionSpec(
            id = "build_river_1", name = "河流·布置 (1)", group = "build",
            mode = PcTriggerMode.TAP, defaultChords = emptyList(),
            keyOutput = keys(KEYCODE_1),
            touchOutput = PcOutput.TouchFraction(232, 0.420f, 0.890f),
        ),
        PcActionSpec(
            id = "build_river_2", name = "河流·删除 (2)", group = "build",
            mode = PcTriggerMode.TAP, defaultChords = emptyList(),
            keyOutput = keys(KEYCODE_2),
            touchOutput = PcOutput.TouchFraction(233, 0.500f, 0.890f),
        ),
        PcActionSpec(
            id = "build_river_3", name = "河流·修整边缘 (3)", group = "build",
            mode = PcTriggerMode.TAP, defaultChords = emptyList(),
            keyOutput = keys(KEYCODE_3),
            touchOutput = PcOutput.TouchFraction(234, 0.580f, 0.890f),
        ),
        PcActionSpec(
            id = "build_hill_1", name = "山体·加高 (1)", group = "build",
            mode = PcTriggerMode.TAP, defaultChords = emptyList(),
            keyOutput = keys(KEYCODE_1),
            touchOutput = PcOutput.TouchFraction(235, 0.420f, 0.890f),
        ),
        PcActionSpec(
            id = "build_hill_2", name = "山体·降低 (2)", group = "build",
            mode = PcTriggerMode.TAP, defaultChords = emptyList(),
            keyOutput = keys(KEYCODE_2),
            touchOutput = PcOutput.TouchFraction(236, 0.500f, 0.890f),
        ),
        PcActionSpec(
            id = "build_hill_3", name = "山体·修整边缘 (3)", group = "build",
            mode = PcTriggerMode.TAP, defaultChords = emptyList(),
            keyOutput = keys(KEYCODE_3),
            touchOutput = PcOutput.TouchFraction(237, 0.580f, 0.890f),
        ),
        PcActionSpec(
            id = "build_tool_cycle", name = "切换工具组（点按 RB）", group = "build",
            mode = PcTriggerMode.TAP, defaultChords = emptyList(),
            keyOutput = PcOutput.CycleBuildToolGroup,
            touchOutput = PcOutput.CycleBuildToolGroup,
        ),
        PcActionSpec(
            id = "build_undo", name = "撤销（RB+LT -> Ctrl+Z）", group = "build",
            mode = PcTriggerMode.TAP, defaultChords = emptyList(),
            keyOutput = keys(KEYCODE_CTRL_LEFT, KEYCODE_Z),
            touchOutput = PcOutput.TouchFraction(238, 0.110f, 0.072f),
        ),
        PcActionSpec(
            id = "build_redo", name = "重做（RB+RT -> Ctrl+Shift+Z）", group = "build",
            mode = PcTriggerMode.TAP, defaultChords = emptyList(),
            keyOutput = keys(KEYCODE_CTRL_LEFT, KEYCODE_SHIFT_LEFT, KEYCODE_Z),
            touchOutput = PcOutput.TouchFraction(239, 0.165f, 0.072f),
        ),
    )

    val ACTIONS_BY_ID: Map<String, PcActionSpec> = ACTIONS.associateBy { it.id }

    val DEFAULT_BINDINGS: Map<String, List<PcChord>> = ACTIONS.associate { it.id to it.defaultChords }

    val DEFAULT_BUILD_OVERRIDES: Map<String, List<PcChord>> = mapOf(
        "build_toggle" to single(DPAD_LEFT),
        "build_rotate" to single(DPAD_UP),
        "build_focus" to single(NORTH),
        "build_reclaim" to single(WEST),
        "build_tool_1" to single(DPAD_UP),
        "build_tool_2" to single(DPAD_DOWN),
        "build_tool_3" to single(DPAD_RIGHT),
        "build_tool_4" to chord(LB, DPAD_UP),
        "build_river_1" to single(DPAD_UP),
        "build_river_2" to single(DPAD_DOWN),
        "build_river_3" to single(DPAD_RIGHT),
        "build_hill_1" to single(DPAD_UP),
        "build_hill_2" to single(DPAD_DOWN),
        "build_hill_3" to single(DPAD_RIGHT),
        "build_tool_cycle" to single(RB),
        "build_undo" to chord(RB, LT),
        "build_redo" to chord(RB, RT),
        // Yield ordinary bindings in Build Mode to prevent same-frame misfires
        "bag" to emptyList(),
        "planet_build" to emptyList(),
        "precision_plant" to emptyList(),
        "map" to emptyList(),
        "emote" to emptyList(),
        "meal" to emptyList(),
        "camera" to emptyList(),
        "starbay" to emptyList(),
        "dig_soil" to emptyList(),
        "sow_seed" to emptyList(),
        "water_crop" to emptyList(),
        "star_sea" to emptyList(),
        "context_exit" to emptyList(),
        "slow_walk" to emptyList(),
    )

    fun effectiveBindings(buildMode: Boolean, toolGroup: Int = 0): Map<String, List<PcChord>> {
        if (!buildMode) return DEFAULT_BINDINGS
        val merged = DEFAULT_BINDINGS.toMutableMap()
        merged.putAll(DEFAULT_BUILD_OVERRIDES)
        val clamped = toolGroup.mod(BUILD_TOOL_GROUPS.size)
        BUILD_TOOL_GROUPS.forEachIndexed { idx, ids ->
            if (idx != clamped) {
                for (id in ids) merged[id] = emptyList()
            }
        }
        return merged
    }
}

/**
 * Faithful Kotlin port of PC PetitPad's ChordResolver:
 * - Modifier + primary chords take priority, suppress single-key triggers & modifier long/tap.
 * - Releasing modifier before primary keeps primary consumed until released.
 * - Dual-use short-tap + long-press keys fire tap on release (<350ms) and hold at >=350ms without ever firing both.
 */
class PcChordResolver(private val longPressMs: Long = PcPetitPlanetCatalog.LONG_PRESS_MS) {
    private var previous: Set<GamepadButton> = emptySet()
    private val modifierUsed = mutableSetOf<GamepadButton>()
    private val consumedKeys = mutableSetOf<GamepadButton>()
    private var activeChordKeys = mutableSetOf<Triple<String, GamepadButton, GamepadButton>>()
    private val pressedAt = mutableMapOf<GamepadButton, Long>()
    private val longActive = mutableSetOf<GamepadButton>()
    private val pressTappedKeys = mutableSetOf<GamepadButton>()
    private val chordStartedAt = mutableMapOf<Triple<String, GamepadButton, GamepadButton>, Long>()
    private val chordLongDone = mutableSetOf<Triple<String, GamepadButton, GamepadButton>>()
    private var pendingLongTimer = false

    val hasPendingTimers: Boolean
        get() = pendingLongTimer

    fun reset() {
        previous = emptySet()
        modifierUsed.clear()
        consumedKeys.clear()
        activeChordKeys.clear()
        pressedAt.clear()
        longActive.clear()
        pressTappedKeys.clear()
        chordStartedAt.clear()
        chordLongDone.clear()
        pendingLongTimer = false
    }

    fun step(
        pressed: Set<GamepadButton>,
        bindings: Map<String, List<PcChord>>,
        nowMs: Long,
    ): PcActionFrame {
        val justPressed = pressed - previous
        val justReleased = previous - pressed

        val consumedSnapshot = consumedKeys.toSet()
        val longActiveSnapshot = longActive.toSet()
        val pressTappedSnapshot = pressTappedKeys.toSet()

        consumedKeys.removeAll(justReleased)
        pressTappedKeys.removeAll(justReleased)
        for (btn in justPressed) pressedAt[btn] = nowMs
        for (btn in justReleased) pressedAt.remove(btn)

        val chords = mutableListOf<Triple<String, GamepadButton, GamepadButton>>()
        val singles = mutableListOf<Triple<String, GamepadButton, PcTriggerMode>>()
        val modifiers = mutableSetOf<GamepadButton>()

        for ((actionId, chordList) in bindings) {
            val spec = PcPetitPlanetCatalog.ACTIONS_BY_ID[actionId] ?: continue
            for (c in chordList) {
                if (c.modifier != null) {
                    chords.add(Triple(actionId, c.modifier, c.key))
                    modifiers.add(c.modifier)
                } else {
                    singles.add(Triple(actionId, c.key, spec.mode))
                }
            }
        }

        val longKeys = singles.filter { it.third == PcTriggerMode.LONG }.map { it.second }.toSet()

        val heldActions = mutableSetOf<String>()
        val tappedActions = mutableSetOf<String>()
        val chordDownNow = mutableSetOf<Triple<String, GamepadButton, GamepadButton>>()

        // 1) High-priority two-button chords
        for ((actionId, mod, key) in chords) {
            val spec = PcPetitPlanetCatalog.ACTIONS_BY_ID[actionId] ?: continue
            val ck = Triple(actionId, mod, key)
            val bothDown = (mod in pressed) && (key in pressed)
            // Precision planting conflict rule from PC PetitPad: RB+X (bag) takes priority over LB+X (dig_soil)
            if (bothDown && actionId == "dig_soil" && RB in pressed) continue
            if (bothDown) {
                chordDownNow.add(ck)
                modifierUsed.add(mod)
                consumedKeys.add(key)
                val started = chordStartedAt.getOrPut(ck) {
                    chordLongDone.remove(ck)
                    nowMs
                }
                when (spec.mode) {
                    PcTriggerMode.HOLD -> heldActions.add(actionId)
                    PcTriggerMode.LONG -> if (nowMs - started >= longPressMs) {
                        heldActions.add(actionId)
                        chordLongDone.add(ck)
                    }
                    PcTriggerMode.TAP -> if (ck !in activeChordKeys) {
                        tappedActions.add(actionId)
                    }
                }
            } else if (ck in chordStartedAt) {
                if (spec.mode == PcTriggerMode.LONG && ck !in chordLongDone && (mod in justReleased || key in justReleased)) {
                    tappedActions.add(actionId)
                }
                chordStartedAt.remove(ck)
                chordLongDone.remove(ck)
            }
        }
        activeChordKeys = chordDownNow

        // 2) Single-button bindings
        for ((actionId, key, mode) in singles) {
            if (mode == PcTriggerMode.LONG) {
                val started = pressedAt[key]
                if (started != null &&
                    key in pressed &&
                    key !in consumedKeys &&
                    key !in modifierUsed &&
                    nowMs - started >= longPressMs
                ) {
                    heldActions.add(actionId)
                    longActive.add(key)
                }
                continue
            }
            if (mode == PcTriggerMode.TAP && key in longKeys) {
                if (key in justReleased &&
                    key !in longActiveSnapshot &&
                    key !in consumedSnapshot &&
                    key !in pressTappedSnapshot &&
                    key !in consumedKeys &&
                    key !in modifierUsed
                ) {
                    tappedActions.add(actionId)
                }
                continue
            }
            if (key in modifiers) {
                if (mode == PcTriggerMode.HOLD) {
                    if (key in pressed && key !in modifierUsed) heldActions.add(actionId)
                } else {
                    if (key in justReleased && key !in modifierUsed) tappedActions.add(actionId)
                }
                continue
            }
            if (key in consumedKeys) continue
            if (mode == PcTriggerMode.HOLD) {
                if (key in pressed) heldActions.add(actionId)
            } else {
                if (key in justPressed) {
                    tappedActions.add(actionId)
                    pressTappedKeys.add(key)
                }
            }
        }

        modifierUsed.removeAll(justReleased)
        longActive.removeAll(justReleased)
        previous = pressed.toSet()

        pendingLongTimer = longKeys.any { key ->
            key in pressed && key !in longActive && key !in consumedKeys && key !in modifierUsed && key in pressedAt
        } || chordStartedAt.keys.any { ck ->
            val spec = PcPetitPlanetCatalog.ACTIONS_BY_ID[ck.first]
            spec?.mode == PcTriggerMode.LONG && ck !in chordLongDone
        }

        return PcActionFrame(
            heldActions = heldActions,
            tappedActions = tappedActions,
            activeModifiers = modifiers.intersect(pressed),
        )
    }
}
