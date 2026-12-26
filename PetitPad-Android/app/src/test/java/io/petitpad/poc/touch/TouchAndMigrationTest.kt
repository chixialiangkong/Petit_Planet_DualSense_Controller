package io.petitpad.poc.touch

import io.petitpad.poc.input.Frame
import io.petitpad.poc.input.Phase
import io.petitpad.poc.input.Point
import io.petitpad.poc.profile.GameProfile
import io.petitpad.poc.profile.PadButton
import io.petitpad.poc.profile.PadTouch
import io.petitpad.poc.profile.ProfileCodec
import io.petitpad.poc.profile.ScreenCoordMapper
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class TouchAndMigrationTest {

    @Test
    fun fiveConcurrentPointersOutOfOrderReleaseAndNoDuplicateDownOrInvalidUp() {
        var now = 100L
        val frames = mutableListOf<Frame>()
        val dispatcher = TouchEventDispatcher(clockMs = { now += 5L; now }, maxPointers = 10) {
            frames.add(it)
            true
        }

        // Press 5 independent slots: move(1), camera(2), interact(3), back(4), tool(5)
        for (slot in 1..5) {
            assertTrue(dispatcher.dispatchImmediate(TouchCommand.Down(slot, Point(slot * 100f, 200f))))
        }
        assertEquals(5, dispatcher.activePointerCount)
        assertEquals(Phase.DOWN, frames[0].phase)
        for (i in 1..4) assertEquals(Phase.JOIN, frames[i].phase)

        // Duplicate DOWN on active slot rejected; invalid UP on unknown slot rejected
        assertFalse(dispatcher.dispatchImmediate(TouchCommand.Down(1, Point(100f, 200f))))
        assertFalse(dispatcher.dispatchImmediate(TouchCommand.Up(99)))

        // Out-of-order release: 3, 1, 5, 2, 4
        for (slot in listOf(3, 1, 5, 2, 4)) {
            assertTrue(dispatcher.dispatchImmediate(TouchCommand.Up(slot)))
        }
        assertEquals(0, dispatcher.activePointerCount)
        assertEquals(Phase.UP, frames.last().phase)
        // Fixed downTime across entire gesture & monotonic eventTime
        val downTime = frames.first().start
        assertTrue(frames.all { it.start == downTime })
        for (i in 1 until frames.size) {
            assertTrue(frames[i].time >= frames[i - 1].time)
        }
    }

    @Test
    fun moveCoalescingMergesMovesWhilePreservingDownUpAndCancel() {
        var now = 10L
        val frames = mutableListOf<Frame>()
        val dispatcher = TouchEventDispatcher(clockMs = { now += 2L; now }) {
            frames.add(it)
            true
        }

        dispatcher.enqueue(TouchCommand.Down(1, Point(10f, 10f)))
        dispatcher.enqueue(TouchCommand.Move(1, Point(20f, 20f)))
        dispatcher.enqueue(TouchCommand.Move(1, Point(30f, 30f)))
        dispatcher.enqueue(TouchCommand.Move(1, Point(40f, 40f)))
        dispatcher.enqueue(TouchCommand.Up(1))
        assertTrue(dispatcher.flush())

        // 3 consecutive moves coalesced into 1 move with latest coords (40, 40)
        assertEquals(listOf(Phase.DOWN, Phase.MOVE, Phase.UP), frames.map { it.phase })
        assertEquals(Point(40f, 40f), frames[1].contacts.single().position)
        assertEquals(2L, dispatcher.metrics.snapshot(0).coalescedMoves)
    }

    @Test
    fun screenCoordMapperHandlesInsetsLetterboxAndDifferentAspectRatios() {
        // 20:9 phone with left camera cutout inset 100px, right nav bar 60px
        val rect20x9 = ScreenCoordMapper.computeContentRect(
            displayWidth = 2400,
            displayHeight = 1080,
            insetLeft = 100,
            insetTop = 0,
            insetRight = 60,
            insetBottom = 0,
            rotation = 1,
        )
        assertEquals(100f, rect20x9.left, 0.01f)
        assertEquals(2240f, rect20x9.width, 0.01f)

        val norm = ScreenCoordMapper.toNormalized(1220f, 540f, rect20x9)
        assertEquals(0.5f, norm.u, 0.001f)
        assertEquals(0.5f, norm.v, 0.001f)

        // Restore on a 16:9 tablet (2560x1600 letterboxed to 16:9 content rect -> 2560x1440 centered vertically)
        val tabletLetterbox = ScreenCoordMapper.computeContentRect(
            displayWidth = 2560,
            displayHeight = 1600,
            letterboxAspectRatio = 16f / 9f,
        )
        assertEquals(0f, tabletLetterbox.left, 0.01f)
        assertEquals(80f, tabletLetterbox.top, 0.01f)
        assertEquals(2560f, tabletLetterbox.width, 0.01f)
        assertEquals(1440f, tabletLetterbox.height, 0.01f)

        val restored = ScreenCoordMapper.toScreen(norm.u, norm.v, tabletLetterbox)
        assertEquals(1280f, restored.x, 0.01f)
        assertEquals(800f, restored.y, 0.01f)
    }

    @Test
    fun profileMigrationSchemaV1ToV2IsIdempotentAndPreservesBindings() {
        val original = GameProfile.planet().copy(
            buttons = PadTouch.planet.assign(PadButton.L1, 59),
        )
        // Simulate a v1 JSON payload (without `tuning` object and with schema=1)
        val v1Json = JSONObject(ProfileCodec.encode(original)).apply {
            put("schema", 1)
            remove("tuning")
        }.toString(2)

        val (migrated, oldSchema) = ProfileCodec.decodeWithSchema(v1Json)
        assertEquals(1, oldSchema)
        assertEquals(original.packageName, migrated.packageName)
        assertEquals(original.buttons, migrated.buttons)
        assertEquals(0.12f, migrated.tuning.leftDeadZone, 0.001f)
        assertEquals(0.15f, migrated.tuning.rightDeadZone, 0.001f)

        // Encode to v2 and verify idempotency
        val v2Text1 = ProfileCodec.encode(migrated)
        val (decoded2, schema2) = ProfileCodec.decodeWithSchema(v2Text1)
        assertEquals(2, schema2)
        val v2Text2 = ProfileCodec.encode(decoded2)
        assertEquals(v2Text1, v2Text2)

        // Corrupt JSON rejected safely
        assertTrue(runCatching { ProfileCodec.decodeWithSchema("{broken_json") }.isFailure)
    }
}
