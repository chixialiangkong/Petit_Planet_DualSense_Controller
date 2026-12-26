package io.petitpad.poc.local

import org.junit.Assert.*
import org.junit.Test

class LocalPortsTest {
    @Test fun leadingZeroesArePreserved() {
        assertEquals(35637 to "001234", LocalPorts.reply("35637 001234"))
        assertEquals(35637 to "001234", LocalPorts.reply("35637:001234"))
        assertEquals(5555 to "001234", LocalPorts.reply("5555001234"))
    }

    @Test fun onlyAcceptPortAndCode() {
        for (text in listOf("10.0.2.16:34567 123456", "65536 123456", "1023 123456",
            "123456", "35550 abcdef", "5555 123", "5555 1234567 88"))
            assertNull(LocalPorts.reply(text))
    }

    @Test fun rejectAddressAndMalformedPort() {
        for (text in listOf("remote:12345", "65536", "1023", "1234/5", "1 2 3 4"))
            assertNull(LocalPorts.parse(text))
        assertEquals(65535, LocalPorts.parse("65535"))
    }
}
