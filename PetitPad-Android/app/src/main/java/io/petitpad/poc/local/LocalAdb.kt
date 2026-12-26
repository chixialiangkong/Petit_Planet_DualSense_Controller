package io.petitpad.poc.local

import android.content.Context
import android.os.Build
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties.*
import io.github.muntashirakon.adb.AbsAdbConnectionManager
import java.security.KeyPairGenerator
import java.security.KeyStore
import java.security.PrivateKey
import java.util.concurrent.TimeUnit
import javax.security.auth.x500.X500Principal

internal object LocalPorts {
    private val PORT_REGEX = Regex("[0-9]{4,5}")
    private val CODE_REGEX = Regex("[0-9]{6}")

    fun parse(text: String): Int? = text.trim().takeIf { it.matches(PORT_REGEX) }
        ?.toIntOrNull()?.takeIf { it in 1024..65535 }

    /**
     * Validate a 6-digit pairing code as string, strictly preserving leading zeros.
     */
    fun pairingCode(text: String): String? {
        val trimmed = text.trim()
        return trimmed.takeIf { it.matches(CODE_REGEX) }
    }

    fun reply(text: String): Pair<Int, String>? {
        val digits = text.filterNot { it.isWhitespace() || it == ':' }
        val port = parse(digits.dropLast(6)) ?: return null
        val code = digits.takeLast(6)
        if (!code.matches(CODE_REGEX)) return null
        return port to code
    }
}

internal class LocalAdb private constructor(private val store: KeyStore) : AbsAdbConnectionManager() {
    init {
        setApi(Build.VERSION.SDK_INT)
        setTimeout(5, TimeUnit.SECONDS)
        setThrowOnUnauthorised(true)
    }

    override fun getDeviceName() = "PetitPad"
    override fun getCertificate() = store.getCertificate(ALIAS)
    override fun getPrivateKey() = store.getKey(ALIAS, null) as PrivateKey

    companion object {
        private const val ALIAS = "petitpad.local.v2"
        const val HOST = "127.0.0.1"
        fun prefs(context: Context) = context.getSharedPreferences("local_input", Context.MODE_PRIVATE)
        fun port(context: Context) = prefs(context).getInt("port", 0)
        fun isPaired(context: Context) = prefs(context).getBoolean("paired", false)

        @Synchronized
        fun hasKeyPair(): Boolean = runCatching {
            val keys = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
            keys.containsAlias(ALIAS) && keys.getCertificate(ALIAS) != null
        }.getOrDefault(false)

        @Synchronized
        fun clearCredentials(context: Context) {
            runCatching {
                val keys = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
                if (keys.containsAlias(ALIAS)) keys.deleteEntry(ALIAS)
            }
            prefs(context).edit().clear().apply()
        }

        @Synchronized
        fun create(): LocalAdb {
            val keys = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
            if (!keys.containsAlias(ALIAS)) {
                val spec = KeyGenParameterSpec.Builder(ALIAS, PURPOSE_SIGN or PURPOSE_VERIFY)
                    .setKeySize(2048).setCertificateSubject(X500Principal("CN=PetitPad"))
                    .setDigests(DIGEST_NONE, DIGEST_SHA256, DIGEST_SHA384, DIGEST_SHA512)
                    // Conscrypt builds the TLS 1.3 PSS block before calling the Keystore RSA primitive.
                    .setEncryptionPaddings(ENCRYPTION_PADDING_NONE)
                    .setSignaturePaddings(SIGNATURE_PADDING_RSA_PKCS1, SIGNATURE_PADDING_RSA_PSS)
                    .build()
                KeyPairGenerator.getInstance(KEY_ALGORITHM_RSA, "AndroidKeyStore").apply {
                    initialize(spec)
                    generateKeyPair()
                }
            }
            return LocalAdb(keys)
        }
    }
}
