package io.petitpad.poc

import io.petitpad.poc.touch.LeftStickMapping
import io.petitpad.poc.backend.GameDisplayCheck
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlin.math.hypot

class LeftStickMappingTest {
    @Test fun centerDriftDoesNotMove() {
        assertNull(LeftStickMapping.project(128, 127))
        assertNull(LeftStickMapping.project(133, 121))
    }

    @Test fun projectionUsesScreenAxesAndClampsDiagonalRadius() {
        val center = LeftStickMapping.center()
        val upRight = requireNotNull(LeftStickMapping.project(255, 0))
        assertTrue(upRight.x > center.x && upRight.y < center.y)
        assertEquals(148f, hypot(upRight.x - center.x, upRight.y - center.y), .1f)
    }

    @Test fun displayGateRequiresGameFocusAndMatchingGeometryOnPrimaryDisplay() {
        val calibrated = sequenceOf(
            "  Display: mDisplayId=0 rootTasks=11",
            "    init=1440x3200 440dpi base=1440x3200 630dpi cur=3200x1440 app=3080x1440",
            "  mCurrentFocus=Window{405768e u0 com.miHoYo.Planet/com.mihoyo.combosdk.ComboSDKActivity}",
        )
        assertTrue(GameDisplayCheck.calibratedGameInFocus(calibrated))
        assertFalse(GameDisplayCheck.calibratedGameInFocus(calibrated.map { it.replace("cur=3200x1440", "cur=1440x3200") }))
        assertFalse(GameDisplayCheck.calibratedGameInFocus(calibrated.map { it.replace(" u0 com.miHoYo.Planet/", " u0 com.other/") }))
        assertFalse(GameDisplayCheck.calibratedGameInFocus(calibrated.map { it.replace("mDisplayId=0", "mDisplayId=2") }))
    }
}
