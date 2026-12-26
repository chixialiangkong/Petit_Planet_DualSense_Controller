package io.petitpad.poc.mapping

import io.petitpad.poc.controller.GamepadButton

enum class ActionTriggerType {
    HOLD,
    TAP,
    LONG_PRESS,
}

sealed interface OutputTarget {
    data class KeyOutput(val keyCode: Int) : OutputTarget
    data class TouchPointOutput(val slotId: Int, val u: Float, val v: Float) : OutputTarget
    data object ToggleBuildMode : OutputTarget
}

data class ButtonBindingRule(
    val button: GamepadButton,
    val modifier: GamepadButton? = null,
    val triggerType: ActionTriggerType = ActionTriggerType.HOLD,
    val longPressMs: Long = 350L,
    val output: OutputTarget,
    val buildModeOnly: Boolean = false,
)

data class OutputEvent(
    val target: OutputTarget,
    val down: Boolean,
)

/**
 * Event-driven mapping resolver supporting:
 * - Press / hold / release / tap / long-press
 * - Two-button chords (modifier + button) that cleanly cancel consumed modifier holds AND pending long-press timers (Issue #9)
 * - Reference-counted shared outputs: multiple physical buttons mapped to the same OutputTarget
 *   emit DOWN once and UP only when the LAST physical holder releases (Issue #10)
 * - Petit Planet Build Mode switching with automatic clean release of previous mode holds
 * - Complete release of all active outputs on controller disconnect or focus loss
 */
class ActionMappingEngine(
    private val rules: List<ButtonBindingRule>,
    private val emit: (OutputEvent) -> Boolean,
) {
    var buildMode: Boolean = false
        private set

    private val physicalDown = mutableSetOf<GamepadButton>()
    // Tracks which logical rules currently hold each OutputTarget (Issue #10).
    private val outputHolders = linkedMapOf<OutputTarget, MutableSet<ButtonBindingRule>>()
    // Reverse index for fast lookup by rule.
    private val activeRuleToOutput = linkedMapOf<ButtonBindingRule, OutputTarget>()
    private val pendingLongPress = mutableMapOf<ButtonBindingRule, Long>()
    private val chordConsumedModifiers = mutableSetOf<GamepadButton>()

    private fun activeRules(): List<ButtonBindingRule> {
        val modeRules = rules.filter { it.buildModeOnly == buildMode }
        val baseFallback = if (buildMode) {
            val overriddenButtons = modeRules.map { it.button to it.modifier }.toSet()
            rules.filter { !it.buildModeOnly && (it.button to it.modifier) !in overriddenButtons }
        } else {
            emptyList()
        }
        return modeRules + baseFallback
    }

    fun onButton(button: GamepadButton, down: Boolean, nowMs: Long): Boolean {
        if (down) {
            if (!physicalDown.add(button)) return true
            val currentRules = activeRules()

            // Prioritize two-button chords (either modifier held first, or reverse order if button is modifier of a held key)
            val chordRule = currentRules.firstOrNull {
                it.modifier != null && it.button == button && it.modifier in physicalDown
            } ?: currentRules.firstOrNull {
                it.modifier == button && it.button in physicalDown
            }
            if (chordRule != null) {
                val mod = chordRule.modifier!!
                val primary = chordRule.button
                // Cancel ALL pending single-button long-press timers on the consumed modifier (Issue #9)!
                pendingLongPress.keys.removeAll { it.modifier == null && (it.button == mod || it.button == primary) }
                // Release any active single-button hold on the consumed modifier (or primary in reverse-order press)
                val toCancel = activeRuleToOutput.keys
                    .filter { it.modifier == null && (it.button == mod || it.button == primary) }
                    .toList()
                for (rule in toCancel) {
                    if (!releaseRuleOutput(rule)) return false
                }
                chordConsumedModifiers.add(mod)
                return activateRule(chordRule, nowMs)
            }

            // Single-button rule
            val singleRule = currentRules.firstOrNull { it.modifier == null && it.button == button }
                ?: return true
            return activateRule(singleRule, nowMs)
        } else {
            if (!physicalDown.remove(button)) return true

            // Cancel any pending long-presses involving this button
            pendingLongPress.keys.removeAll { it.button == button || it.modifier == button }

            // Release any active outputs triggered by rules involving this button
            val toRelease = activeRuleToOutput.keys
                .filter { it.button == button || it.modifier == button }
                .toList()
            for (rule in toRelease) {
                if (!releaseRuleOutput(rule)) return false
            }
            chordConsumedModifiers.remove(button)
            return true
        }
    }

    fun tick(nowMs: Long): Boolean {
        if (pendingLongPress.isEmpty()) return true
        val ready = pendingLongPress.entries.filter { (_, dueMs) -> nowMs >= dueMs }.toList()
        for ((rule, _) in ready) {
            pendingLongPress.remove(rule)
            // Skip if this single-button rule's key was consumed by a chord while held (Issue #9).
            if (rule.modifier == null && rule.button in chordConsumedModifiers) continue
            if (rule.button in physicalDown && (rule.modifier == null || rule.modifier in physicalDown)) {
                if (!fireOutput(rule)) return false
            }
        }
        return true
    }

    private fun activateRule(rule: ButtonBindingRule, nowMs: Long): Boolean {
        return when (rule.triggerType) {
            ActionTriggerType.LONG_PRESS -> {
                pendingLongPress[rule] = nowMs + rule.longPressMs
                true
            }
            ActionTriggerType.TAP -> {
                if (rule.output == OutputTarget.ToggleBuildMode) {
                    toggleBuildMode()
                } else {
                    val alreadyHeld = (outputHolders[rule.output]?.isNotEmpty() == true)
                    if (alreadyHeld) true
                    else emit(OutputEvent(rule.output, true)) && emit(OutputEvent(rule.output, false))
                }
            }
            ActionTriggerType.HOLD -> fireOutput(rule)
        }
    }

    private fun fireOutput(rule: ButtonBindingRule): Boolean {
        if (rule.output == OutputTarget.ToggleBuildMode) {
            return toggleBuildMode()
        }
        if (rule in activeRuleToOutput) return true
        val holders = outputHolders.getOrPut(rule.output) { mutableSetOf() }
        val shouldEmitDown = holders.isEmpty()
        holders.add(rule)
        activeRuleToOutput[rule] = rule.output
        if (!shouldEmitDown) return true
        if (!emit(OutputEvent(rule.output, true))) {
            holders.remove(rule)
            if (holders.isEmpty()) outputHolders.remove(rule.output)
            activeRuleToOutput.remove(rule)
            return false
        }
        return true
    }

    private fun releaseRuleOutput(rule: ButtonBindingRule): Boolean {
        val target = activeRuleToOutput.remove(rule) ?: return true
        val holders = outputHolders[target] ?: return true
        holders.remove(rule)
        if (holders.isNotEmpty()) {
            // Another physical source is still holding this same OutputTarget -> do NOT send UP yet (Issue #10)!
            return true
        }
        outputHolders.remove(target)
        return emit(OutputEvent(target, false))
    }

    fun toggleBuildMode(): Boolean {
        if (!releaseAll()) return false
        buildMode = !buildMode
        return true
    }

    fun releaseAll(): Boolean {
        pendingLongPress.clear()
        chordConsumedModifiers.clear()
        val uniqueTargets = outputHolders.keys.toList().asReversed()
        outputHolders.clear()
        activeRuleToOutput.clear()
        physicalDown.clear()
        var ok = true
        for (target in uniqueTargets) {
            if (!emit(OutputEvent(target, false))) ok = false
        }
        return ok
    }

    fun activeOutputCount(): Int = outputHolders.size
}
