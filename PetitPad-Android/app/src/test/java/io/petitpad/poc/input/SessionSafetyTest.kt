package io.petitpad.poc.input

import io.petitpad.poc.backend.DualSenseIdentity
import io.petitpad.poc.local.SessionTransport
import io.petitpad.poc.privilege.PadWindow
import org.junit.Assert.*
import org.junit.Test
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

class SessionSafetyTest {
    @Test fun sharedKeysKeepSingleTimerUntilLastRelease() {
        for (first in 1..2) {
            val edges = mutableListOf<Pair<Int,Boolean>>()
            val keys = SharedKeys { code, down -> edges.add(code to down) }
            keys.change(1,51,true)
            keys.change(2,51,true)
            assertFalse(keys.change(2,51,true))
            keys.change(first,51,false)
            assertEquals(listOf(51 to true), edges)
            keys.change(3-first,51,false)
            assertEquals(listOf(51 to true,51 to false), edges)
        }
    }

    @Test fun failedCancelRetainsPointersForRetry() {
        val frames = mutableListOf<Frame>()
        var attempts = 0
        val p = PointerStateManager({ 1L }) {
            frames.add(it)
            it.phase != Phase.CANCEL || ++attempts == 2
        }
        p.update(3,Point(20f,30f))
        p.update(2,Point(40f,50f))
        assertFalse(p.cancel())
        assertTrue(p.cancel())
        assertTrue(p.cancel())
        assertEquals(2,attempts)
        assertEquals(frames[2].contacts,frames[3].contacts)
    }

    @Test fun failedUpIsNotRetriedAfterFocusLoss() {
        var up = 0
        val state = KeyStateManager({1L}) { it.down || ++up > 2 }
        state.change(51,true)
        assertFalse(state.release { false })
        assertEquals(1, up)
        assertTrue(state.release { true })
        assertEquals(3, up)
        val warning = ReleaseStatus.message(ReleaseStatus.FOCUS_LOST or ReleaseStatus.KEYS)
        assertTrue("键盘" in warning && "失焦" in warning && "触控" !in warning)
    }

    @Test fun phoneTabletAndWindowChanges() {
        for ((w,h) in listOf(3200 to 1440,2560 to 1600,2048 to 1536,1280 to 720)) {
            fun window(display: Int = 0, mode: Int = 1, boxed: Boolean = false, x: Int = 0,
                       right: Int = w, rotation: Int = 1, id: Int = 1) =
                PadWindow.check(id,display,mode,rotation,boxed,x,0,right,h,w,h)
            assertNotNull(window())
            assertNull(window(1))
            assertNull(window(mode=5))
            assertNull(window(boxed=true))
            assertNull(window(x=1))
            assertNull(window(right=w-1))
            assertNotEquals(window(),window(rotation=3))
            assertNotEquals(window(),window(id=2))
        }
        assertNull(PadWindow.check(1,0,1,0,false,0,0,720,1280,720,1280))
    }

    @Test fun bluetoothAliasesRejectUsbAndTouchpadSiblings() {
        fun find(bus: String, name: String) = DualSenseIdentity.discover(
            "add device 1: /dev/input/event9\nbus: $bus\nvendor 054C\nproduct 0CE6\nname: $name".reader().buffered())
        for (name in listOf("Wireless Controller","DualSense Wireless Controller","Sony Interactive Entertainment Wireless Controller")) {
            assertEquals("/dev/input/event9",find("0005", name))
            assertNull(find("0003",name))
            assertNull(find("0005","$name Touchpad"))
            assertNull(find("0005","$name Motion Sensors"))
        }
    }

    @Test(timeout=3000) fun hungReadAbortsTransportAndRejectsLateReply() {
        val aborted = CountDownLatch(1)
        val session = SessionTransport { aborted.countDown() }
        assertEquals("true",session.request(500) { "true" })
        assertTrue(runCatching { session.request(65) { Thread.sleep(5000); "late" } }.isFailure)
        assertTrue(aborted.await(1,TimeUnit.SECONDS))
        assertTrue(runCatching { session.request(100) { "release" } }.isFailure)
    }

    @Test(timeout=3000) fun closeDeadlineIncludesTimeQueuedBehindRead() {
        val entered = CountDownLatch(1)
        val aborted = CountDownLatch(1)
        val session = SessionTransport { aborted.countDown() }
        val slow = kotlin.concurrent.thread {
            runCatching { session.request(5000) { entered.countDown(); Thread.sleep(5000); "late" } }
        }
        assertTrue(entered.await(1,TimeUnit.SECONDS))
        assertTrue(runCatching { session.request(80) { "release" } }.isFailure)
        assertTrue(aborted.await(1,TimeUnit.SECONDS))
        slow.join(500)
        assertFalse(slow.isAlive)
    }
}
