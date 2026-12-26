package io.petitpad.poc.mapping

import io.petitpad.poc.feedback.FeedbackEvent

/**
 * Pure semantic commands emitted by the coordinate-free Mapping Engine ([MappingSession]).
 * Strictly contains NO screen coordinates, NO pixels, NO ContentRect, and NO TouchEventDispatcher types.
 */
sealed interface MappingCommand {
    data class SetKey(val sourceId: String, val keyCode: Int, val down: Boolean) : MappingCommand
    data class SetGameActionHold(val actionId: String, val down: Boolean) : MappingCommand
    data class TriggerGameActionTap(val actionId: String) : MappingCommand
    data object TriggerSystemBack : MappingCommand
    data class SetCustomTouchHold(val buttonKey: String, val buildMode: Boolean, val down: Boolean) : MappingCommand
    data class UpdateMoveVector(val x: Float, val y: Float) : MappingCommand
    data class UpdateCameraVector(val x: Float, val y: Float, val nowMs: Long) : MappingCommand
    data class UpdateToolWheelVector(val x: Float, val y: Float) : MappingCommand
    data class StopCamera(val nowMs: Long) : MappingCommand
    data class StepCamera(val nowMs: Long) : MappingCommand
    data class SetMenuMode(val active: Boolean, val nowMs: Long) : MappingCommand
    data class MenuMoveVector(val x: Float, val y: Float, val nowMs: Long) : MappingCommand
    data class MenuSwipeVector(val x: Float, val y: Float, val nowMs: Long) : MappingCommand
    data object MenuConfirm : MappingCommand
    data object MenuCancel : MappingCommand
    data class EmitFeedback(val event: FeedbackEvent) : MappingCommand
    data object ReleaseAllOutputs : MappingCommand
}
