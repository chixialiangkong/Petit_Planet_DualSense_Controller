package io.petitpad.poc.overlay

import io.petitpad.poc.profile.GameProfile
import kotlinx.coroutines.CancellationException

internal suspend fun checkedCalibrationStep(step: suspend () -> Boolean): Boolean =
    try {
        step()
    } catch (cancelled: CancellationException) {
        throw cancelled
    } catch (_: Exception) {
        false
    }

internal suspend fun completeCalibration(
    save: (suspend () -> GameProfile)?,
    applyLive: suspend (GameProfile) -> Boolean,
    resume: suspend () -> Boolean,
): String? {
    val saved = if (save == null) null else try {
        save()
    } catch (cancelled: CancellationException) {
        throw cancelled
    } catch (_: Exception) {
        null
    }
    val applied = saved != null && checkedCalibrationStep { applyLive(saved) }
    val resumed = checkedCalibrationStep(resume)
    return when {
        !resumed -> (if (saved != null) "点位已保存，" else if (save != null) "保存失败，" else "") +
            "映射未恢复，请重新启动映射"
        save == null -> null
        saved == null -> "保存失败，继续使用原点位"
        !applied -> "点位已保存，实时更新失败，请重新启动映射"
        else -> "已保存点位并实时生效"
    }
}
