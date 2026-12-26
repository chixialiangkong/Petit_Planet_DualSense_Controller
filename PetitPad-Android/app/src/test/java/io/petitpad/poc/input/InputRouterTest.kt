package io.petitpad.poc.input

import io.petitpad.poc.profile.Mode
import org.junit.Assert.*
import org.junit.Test

class InputRouterTest {
    @Test fun autoRequiresConfirmation() {
        assertNull(InputRouter.resolve(Mode.AUTO,null))
        assertNull(InputRouter.resolve(Mode.AUTO,Mode.AUTO))
        assertEquals(Mode.TOUCH,InputRouter.resolve(Mode.AUTO,Mode.TOUCH))
        assertEquals(Mode.KEYBOARD,InputRouter.resolve(Mode.KEYBOARD,Mode.TOUCH))
    }
    @Test fun copiedKeys() {
        assertEquals(62,InputRouter.output(false,62,1))
        assertNotEquals(InputRouter.output(true,62,1),InputRouter.output(true,62,2))
        assertEquals(51,InputRouter.output(true,19,2))
    }
}
