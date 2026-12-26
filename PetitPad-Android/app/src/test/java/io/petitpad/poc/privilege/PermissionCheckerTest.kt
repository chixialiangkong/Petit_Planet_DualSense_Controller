package io.petitpad.poc.privilege

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Test

class PermissionCheckerTest {
    @Test fun onlyVerifiedShellIsAccepted() {
        for (uid in listOf(-1, 0, 2000, 10200)) for (granted in listOf(true, false)) {
            for (available in listOf(true, false)) {
                assertEquals(uid == 2000 && granted && available,
                    PermissionChecker.failure(uid, granted, available) == null)
            }
        }
        assertNotNull(PermissionChecker.failure(2000, true, true, "SecurityException"))
    }
}
