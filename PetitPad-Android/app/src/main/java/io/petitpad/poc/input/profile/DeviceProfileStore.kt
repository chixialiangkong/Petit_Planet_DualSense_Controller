package io.petitpad.poc.input.profile

import android.content.Context
import io.petitpad.poc.profile.AtomicTextWriter
import io.petitpad.poc.profile.DefaultAtomicTextWriter
import java.io.File
import java.io.IOException
import java.security.MessageDigest

/**
 * Pure filesystem-backed per-device profile store (testable on JVM without Android Context).
 * - Isolates each device by SHA-256 filename derived from stable [DeviceProfile.deviceSignature].
 * - Writes atomically via [AtomicTextWriter].
 * - Gracefully ignores corrupted files by falling back to default (null).
 * - Maintains an in-memory cache for O(1) lookups on hot input paths.
 */
class DeviceProfileFileStore internal constructor(
    private val folder: File,
    private val writer: AtomicTextWriter = DefaultAtomicTextWriter,
) {
    constructor(folder: File) : this(folder, DefaultAtomicTextWriter)
    private val cache = linkedMapOf<String, DeviceProfile>()
    private var loadedAll = false

    private fun fileFor(signature: String): File = File(folder, "${sha256Hex(signature)}.json")

    @Synchronized
    fun load(deviceSignature: String): DeviceProfile? {
        if (deviceSignature.isBlank()) return null
        cache[deviceSignature]?.let { return it }
        val file = fileFor(deviceSignature)
        if (!file.exists()) return null
        val text = runCatching { file.readText(Charsets.UTF_8) }.getOrNull() ?: return null
        val decoded = DeviceProfileCodec.decodeOrNull(text) ?: return null
        if (decoded.deviceSignature != deviceSignature) return null
        cache[deviceSignature] = decoded
        return decoded
    }

    @Synchronized
    @Throws(IOException::class)
    fun save(profile: DeviceProfile) {
        require(profile.deviceSignature.isNotBlank()) { "deviceSignature must not be blank" }
        val encoded = DeviceProfileCodec.encode(profile)
        // Round-trip sanity check before touching disk
        requireNotNull(DeviceProfileCodec.decodeOrNull(encoded)) { "DeviceProfile encode/decode check failed" }
        writer.writeAtomic(fileFor(profile.deviceSignature), encoded)
        cache[profile.deviceSignature] = profile
    }

    @Synchronized
    fun reset(deviceSignature: String): Boolean {
        if (deviceSignature.isBlank()) return false
        cache.remove(deviceSignature)
        val file = fileFor(deviceSignature)
        return !file.exists() || file.delete()
    }

    @Synchronized
    fun isConfirmedGamepad(deviceSignature: String): Boolean =
        load(deviceSignature)?.confirmedAsGamepad == true

    @Synchronized
    fun allProfiles(): List<DeviceProfile> {
        if (!loadedAll) {
            folder.listFiles().orEmpty()
                .filter { it.isFile && it.extension == "json" }
                .forEach { file ->
                    val text = runCatching { file.readText(Charsets.UTF_8) }.getOrNull() ?: return@forEach
                    val decoded = DeviceProfileCodec.decodeOrNull(text) ?: return@forEach
                    cache.putIfAbsent(decoded.deviceSignature, decoded)
                }
            loadedAll = true
        }
        return cache.values.toList()
    }

    @Synchronized
    fun invalidateCache() {
        cache.clear()
        loadedAll = false
    }

    companion object {
        fun sha256Hex(input: String): String {
            val digest = MessageDigest.getInstance("SHA-256").digest(input.toByteArray(Charsets.UTF_8))
            val chars = CharArray(digest.size * 2)
            val hex = "0123456789abcdef"
            for (i in digest.indices) {
                val b = digest[i].toInt() and 0xFF
                chars[i * 2] = hex[b ushr 4]
                chars[i * 2 + 1] = hex[b and 0x0F]
            }
            return String(chars)
        }
    }
}

/**
 * Process-wide Android wrapper around [DeviceProfileFileStore] stored under `filesDir/device_profiles`.
 */
object DeviceProfileRepository {
    @Volatile
    private var instance: DeviceProfileFileStore? = null

    fun get(context: Context): DeviceProfileFileStore {
        instance?.let { return it }
        return synchronized(this) {
            instance ?: DeviceProfileFileStore(File(context.applicationContext.filesDir, "device_profiles"))
                .also { instance = it }
        }
    }
}
