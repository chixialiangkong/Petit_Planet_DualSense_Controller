package io.petitpad.poc.backend

import java.io.BufferedReader

internal class DualSenseIdentity {
    var node: String? = null
    private var bus = ""
    private var vendor = ""
    private var product = ""
    private var name = ""

    fun put(line: String) {
        val text = line.trim()
        val candidate = NODE.find(text)
        when {
            candidate != null -> {
                node = candidate.value
                bus = ""
                vendor = ""
                product = ""
                name = ""
            }
            text.startsWith("bus:") -> bus = text.substringAfter(':').trim()
            text.startsWith("vendor ") -> vendor = text.substringAfter(' ').trim()
            text.startsWith("product ") -> product = text.substringAfter(' ').trim()
            text.startsWith("name:") -> name = text.substringAfter(':').trim().trim('"')
        }
    }

    fun matches(): Boolean = node != null && bus == "0005" &&
        vendor.equals("054c", true) && product.equals("0ce6", true) &&
        name.lowercase() in names
    companion object {
        private val names = setOf("dualsense wireless controller", "wireless controller",
            "sony interactive entertainment wireless controller", "sony interactive entertainment dualsense wireless controller")
        private val NODE = Regex("/dev/input/event[0-9]+$")

        fun discover(reader: BufferedReader): String? {
            val identity = DualSenseIdentity()
            return reader.lineSequence().firstNotNullOfOrNull { line ->
                identity.put(line)
                identity.node.takeIf { identity.matches() }
            }
        }
    }
}
