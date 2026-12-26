package io.petitpad.poc.data

import android.content.Context
import android.net.Uri
import io.petitpad.poc.profile.GameProfile
import io.petitpad.poc.profile.ProfileRepository

internal class ImportExportManager(context: Context, private val repo: ProfileRepository) {
    private val resolver=context.contentResolver
    fun load(uri: Uri): GameProfile {
        val bytes = checkNotNull(resolver.openInputStream(uri)).use { it.readNBytes(2_000_001) }
        require(bytes.size <= 2_000_000) { "配置超过 2 MB" }
        return repo.decode(String(bytes,Charsets.UTF_8))
    }
    fun write(uri: Uri, profile: GameProfile) {
        val text=repo.encode(profile)
        repo.decode(text)
        checkNotNull(resolver.openOutputStream(uri,"wt")).bufferedWriter().use { it.write(text) }
    }
}
