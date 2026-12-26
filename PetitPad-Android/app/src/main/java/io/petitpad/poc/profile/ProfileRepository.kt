package io.petitpad.poc.profile

import android.content.Context
import io.petitpad.poc.data.JsonSerializer
import io.petitpad.poc.data.LayoutStorage
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream
import java.io.IOException

internal sealed interface ProfileLoadResult {
    data class Ok(
        val profile: GameProfile,
        val migratedFromSchema: Int? = null,
        val warning: String = "",
    ) : ProfileLoadResult

    data class RecoveredFromBackup(
        val profile: GameProfile,
        val reason: String,
        val persistedToDisk: Boolean = true,
        val writeError: String = "",
    ) : ProfileLoadResult

    data class Corrupted(val packageName: String, val reason: String) : ProfileLoadResult
}

internal interface AtomicTextWriter {
    @Throws(IOException::class)
    fun writeAtomic(target: File, content: String)
}

internal object DefaultAtomicTextWriter : AtomicTextWriter {
    override fun writeAtomic(target: File, content: String) {
        val parent = target.parentFile
        if (parent != null && !parent.exists() && !parent.mkdirs()) {
            throw IOException("无法创建配置目录：${parent.name}")
        }
        val tmp = File(parent, "${target.name}.tmp")
        val bytes = content.toByteArray(Charsets.UTF_8)
        FileOutputStream(tmp).use { out ->
            out.write(bytes)
            out.flush()
            runCatching { out.fd.sync() }
        }
        if (target.exists() && !target.delete()) {
            // Fallback atomic rename on POSIX / replace on Windows
            if (!tmp.renameTo(target)) {
                tmp.delete()
                throw IOException("无法替换目标配置文件：${target.name}")
            }
            return
        }
        if (!tmp.renameTo(target)) {
            tmp.delete()
            throw IOException("无法写入目标配置文件：${target.name}")
        }
    }
}

/**
 * Pure filesystem-backed profile store with strict checked writes, backup-before-overwrite,
 * corruption protection (never overwrites a valid backup with a corrupted file), and safe rollback (Issue #8).
 */
internal class ProfileFileStore(
    private val folder: File,
    private val selfPackageName: String = "io.petitpad.poc",
    private val writer: AtomicTextWriter = DefaultAtomicTextWriter,
    private val fallbackLayoutProvider: () -> KeyboardLayout = { Presets.create("WASD") },
) {
    private val backupFolder = File(folder, "backups")

    fun validatePackageId(id: String) {
        require(id.length <= 180 && id.matches(Regex("[a-zA-Z][a-zA-Z0-9_]*(\\.[a-zA-Z][a-zA-Z0-9_]*)+"))) {
            "请输入有效包名"
        }
        require(id != selfPackageName) { "不能选择 PetitPad 自身" }
    }

    private fun profileFile(id: String): File {
        validatePackageId(id)
        return File(folder, "$id.json")
    }

    private fun backupFile(id: String, schema: Int): File =
        File(backupFolder, "$id.v$schema.bak.json")

    fun ids(): List<String> = (listOf(GameProfile.PLANET_PACKAGE, GameProfile.TEST_PACKAGE) +
        folder.listFiles().orEmpty()
            .filter { it.isFile && it.extension == "json" }
            .map { it.nameWithoutExtension }
            .sorted()).distinct()

    fun readSafe(id: String): ProfileLoadResult {
        val source = profileFile(id)
        if (!source.exists()) {
            val defaultProfile = when (id) {
                GameProfile.PLANET_PACKAGE -> GameProfile.planet()
                GameProfile.TEST_PACKAGE -> GameProfile(layout = fallbackLayoutProvider())
                else -> return ProfileLoadResult.Corrupted(id, "配置文件不存在")
            }
            return ProfileLoadResult.Ok(defaultProfile)
        }

        val rawText = try {
            source.readText(Charsets.UTF_8)
        } catch (e: IOException) {
            return tryRecoverBackup(id, "无法读取配置文件：${e.message ?: e.javaClass.simpleName}")
        }

        val parsed = runCatching { ProfileCodec.decodeWithSchema(rawText) }
        if (parsed.isSuccess) {
            val (profile, schema) = parsed.getOrThrow()
            if (profile.packageName != id) {
                return tryRecoverBackup(id, "配置包名与文件名不匹配")
            }
            if (schema < ProfileRepository.CURRENT_SCHEMA) {
                // Step 1: Backup original FIRST. If backup fails, protect original and do NOT overwrite! (Issue #8)
                val backupTarget = backupFile(id, schema)
                if (!backupTarget.exists()) {
                    try {
                        writer.writeAtomic(backupTarget, rawText)
                    } catch (e: IOException) {
                        return ProfileLoadResult.Ok(
                            profile = profile,
                            migratedFromSchema = null,
                            warning = "旧配置备份失败，已保留原文件未改写（${e.message ?: "存储不可写"}）",
                        )
                    }
                }
                // Step 2: Atomic migration write. If write fails, report honestly and keep backup intact.
                return try {
                    writer.writeAtomic(source, ProfileCodec.encode(profile))
                    ProfileLoadResult.Ok(profile = profile, migratedFromSchema = schema)
                } catch (e: IOException) {
                    ProfileLoadResult.Ok(
                        profile = profile,
                        migratedFromSchema = null,
                        warning = "配置升级保存失败，已保留原配置备份（${e.message ?: "存储空间不足"}）",
                    )
                }
            }
            return ProfileLoadResult.Ok(profile)
        }
        return tryRecoverBackup(id, parsed.exceptionOrNull()?.message ?: "配置 JSON 已损坏")
    }

    private fun tryRecoverBackup(id: String, reason: String): ProfileLoadResult {
        val candidates = listOf(ProfileRepository.CURRENT_SCHEMA, 1).map { backupFile(id, it) }.filter { it.exists() }
        for (bak in candidates) {
            val text = runCatching { bak.readText(Charsets.UTF_8) }.getOrNull() ?: continue
            val recovered = runCatching { ProfileCodec.decodeWithSchema(text).first }.getOrNull() ?: continue
            if (recovered.packageName == id) {
                return try {
                    writer.writeAtomic(profileFile(id), ProfileCodec.encode(recovered))
                    ProfileLoadResult.RecoveredFromBackup(
                        profile = recovered,
                        reason = reason,
                        persistedToDisk = true,
                    )
                } catch (e: IOException) {
                    ProfileLoadResult.RecoveredFromBackup(
                        profile = recovered,
                        reason = reason,
                        persistedToDisk = false,
                        writeError = e.message ?: "写入恢复文件失败",
                    )
                }
            }
        }
        return ProfileLoadResult.Corrupted(id, reason)
    }

    @Throws(IOException::class)
    fun save(p: GameProfile) {
        val output = profileFile(p.packageName)
        val encoded = ProfileCodec.encode(p)
        // Round-trip validation before touching disk
        ProfileCodec.decodeWithSchema(encoded)

        // Backup existing valid file before replacing; NEVER overwrite a good backup with a corrupt file!
        if (output.exists()) {
            val existingText = runCatching { output.readText(Charsets.UTF_8) }.getOrNull()
            val existingValid = existingText != null && runCatching {
                ProfileCodec.decodeWithSchema(existingText).first.packageName == p.packageName
            }.getOrDefault(false)
            if (existingValid) {
                try {
                    writer.writeAtomic(backupFile(p.packageName, ProfileRepository.CURRENT_SCHEMA), existingText!!)
                } catch (e: IOException) {
                    throw IOException("保存前备份原配置失败，已中止写入以保护数据：${e.message}", e)
                }
            }
        }
        writer.writeAtomic(output, encoded)
    }

    @Throws(IOException::class)
    fun restoreDefault(id: String): GameProfile {
        val fallback = if (id == GameProfile.PLANET_PACKAGE) GameProfile.planet()
        else GameProfile(packageName = id, name = id)
        save(fallback)
        return fallback
    }
}

internal class ProfileRepository(private val context: Context) {
    private val store = ProfileFileStore(
        folder = File(context.filesDir, "profiles"),
        selfPackageName = context.packageName,
        fallbackLayoutProvider = { LayoutStorage(context).read() },
    )
    private val prefs = context.getSharedPreferences("active_profile", Context.MODE_PRIVATE)
    val selected: String get() = prefs.getString("package", null) ?: GameProfile.PLANET_PACKAGE

    fun ids() = store.ids()

    fun read(id: String = selected): GameProfile {
        return when (val result = readSafe(id)) {
            is ProfileLoadResult.Ok -> result.profile
            is ProfileLoadResult.RecoveredFromBackup -> result.profile
            is ProfileLoadResult.Corrupted -> throw IllegalStateException(result.reason)
        }
    }

    fun readSafe(id: String = selected): ProfileLoadResult = store.readSafe(id)

    fun restoreDefault(id: String): GameProfile = store.restoreDefault(id).also {
        prefs.edit().putString("package", it.packageName).apply()
    }

    fun save(p: GameProfile) {
        store.save(p)
        prefs.edit().putString("package", p.packageName).apply()
    }

    fun encode(p: GameProfile): String = ProfileCodec.encode(p)

    fun decode(text: String): GameProfile {
        val (profile, _) = ProfileCodec.decodeWithSchema(text)
        store.validatePackageId(profile.packageName)
        return profile
    }

    companion object {
        const val CURRENT_SCHEMA = 2
    }
}

/**
 * Pure Kotlin JSON encoder/decoder/migrator (schema v1 -> v2) testable in JVM unit tests without Context.
 */
internal object ProfileCodec {
    fun encode(p: GameProfile): String = JSONObject().apply {
        put("schema", ProfileRepository.CURRENT_SCHEMA)
        put("game", JSONObject().put("packageName", p.packageName).put("name", p.name))
        put("mode", p.mode.name)
        put("confirmed", p.confirmed?.name ?: "")
        put("layout", JsonSerializer.encode(p.layout))
        put("padVersion", 2)
        put("buttons", encodeBindings(p.buttons))
        put(
            "stick",
            JSONObject()
                .put("x", p.centerX)
                .put("y", p.centerY)
                .put("analog", p.analog)
                .put("radius", p.radius)
                .put("deadZone", p.deadZone)
                .put("sensitivity", p.sensitivity),
        )
        put(
            "tuning",
            JSONObject()
                .put("leftDeadZone", p.tuning.leftDeadZone)
                .put("rightDeadZone", p.tuning.rightDeadZone)
                .put("maxOutput", p.tuning.maxOutput)
                .put("rightSensX", p.tuning.rightSensX)
                .put("rightSensY", p.tuning.rightSensY)
                .put("invertRightY", p.tuning.invertRightY)
                .put("responseCurve", p.tuning.responseCurve)
                .put("triggerPressThreshold", p.tuning.triggerPressThreshold)
                .put("triggerReleaseThreshold", p.tuning.triggerReleaseThreshold)
                .put("refreshRateHz", p.tuning.refreshRateHz)
                .put("buildModeOverrides", encodeBindings(p.tuning.buildModeOverrides))
                .put("pcSchemeEnabled", p.tuning.pcSchemeEnabled)
                .put("pcHybridTouch", p.tuning.pcHybridTouch)
                .put("pcFullTouch", p.tuning.pcFullTouch)
                .put("hapticsEnabled", p.tuning.hapticsEnabled)
                .put("hapticsIntensity", p.tuning.hapticsIntensity)
                .put("showInGameHints", p.tuning.showInGameHints)
                .put("showTouchDebugOverlay", p.tuning.showTouchDebugOverlay)
                .put("mvpDirectMode", p.tuning.mvpDirectMode),
        )
    }.toString(2)

    fun decodeWithSchema(text: String): Pair<GameProfile, Int> {
        require(text.toByteArray(Charsets.UTF_8).size <= 2_000_000) { "配置超过 2 MB" }
        val data = JSONObject(text)
        val schema = data.getInt("schema")
        require(schema == 1 || schema == 2) { "不支持此配置版本" }
        val game = data.getJSONObject("game")
        val id = game.getString("packageName")
        require(id.length <= 180 && id.matches(Regex("[a-zA-Z][a-zA-Z0-9_]*(\\.[a-zA-Z][a-zA-Z0-9_]*)+"))) {
            "请输入有效包名"
        }
        val name = game.getString("name").trim()
        require(name.isNotEmpty() && name.length <= 64) { "名称应为 1 至 64 个字符" }
        val stick = data.getJSONObject("stick")
        fun field(obj: JSONObject, key: String, min: Float, max: Float, default: Float? = null): Float {
            val v = if (obj.has(key)) obj.getDouble(key).toFloat()
            else default ?: error("缺少参数 $key")
            require(v in min..max) { "摇杆参数越界" }
            return v
        }
        val layout = JsonSerializer.decode(data.getJSONObject("layout"))
        require(layout.keys.any { it.visible }) { "没有可用按键" }
        val buttons = decodeBindings(data.optJSONObject("buttons"))
        val deadZone = field(stick, "deadZone", 0f, .8f)

        val tuning = data.optJSONObject("tuning")?.let { t ->
            val press = field(t, "triggerPressThreshold", 0.05f, 1.0f, 0.35f)
            val release = field(t, "triggerReleaseThreshold", 0.0f, 0.95f, 0.18f)
            require(release < press) { "扳机释放阈值必须小于按下阈值" }
            val hz = t.optInt("refreshRateHz", 60).let { if (it in setOf(60, 90, 120)) it else 60 }
            MappingTuning(
                leftDeadZone = field(t, "leftDeadZone", 0f, 0.8f, deadZone),
                rightDeadZone = field(t, "rightDeadZone", 0f, 0.8f, 0.15f),
                maxOutput = field(t, "maxOutput", 0.1f, 1.0f, 1.0f),
                rightSensX = field(t, "rightSensX", 0.1f, 3.0f, 1.0f),
                rightSensY = field(t, "rightSensY", 0.1f, 3.0f, 1.0f),
                invertRightY = t.optBoolean("invertRightY", false),
                responseCurve = field(t, "responseCurve", 0.5f, 3.0f, 1.0f),
                triggerPressThreshold = press,
                triggerReleaseThreshold = release,
                refreshRateHz = hz,
                buildModeOverrides = decodeBindings(t.optJSONObject("buildModeOverrides")),
                pcSchemeEnabled = t.optBoolean("pcSchemeEnabled", false),
                pcHybridTouch = t.optBoolean("pcHybridTouch", true),
                pcFullTouch = t.optBoolean("pcFullTouch", false),
                hapticsEnabled = t.optBoolean("hapticsEnabled", true),
                hapticsIntensity = field(t, "hapticsIntensity", 0f, 1f, 0.65f),
                showInGameHints = t.optBoolean("showInGameHints", true),
                showTouchDebugOverlay = t.optBoolean("showTouchDebugOverlay", false),
                mvpDirectMode = t.optBoolean("mvpDirectMode", false),
            )
        } ?: MappingTuning(leftDeadZone = deadZone)

        val profile = GameProfile(
            packageName = id,
            name = name,
            mode = Mode.valueOf(data.getString("mode")),
            confirmed = data.optString("confirmed").takeIf { it.isNotEmpty() }?.let { Mode.valueOf(it) },
            layout = layout,
            centerX = field(stick, "x", .05f, .95f),
            centerY = field(stick, "y", .05f, .95f),
            radius = field(stick, "radius", .02f, .3f),
            deadZone = deadZone,
            sensitivity = field(stick, "sensitivity", .1f, 3f),
            analog = stick.optBoolean("analog", false),
            buttons = buttons,
            tuning = tuning,
        )
        return profile to schema
    }

    private fun encodeBindings(bindings: PadBindings): JSONObject = JSONObject().apply {
        for ((button, key) in bindings.overrides) put(button.name, key)
    }

    private fun decodeBindings(obj: JSONObject?): PadBindings {
        if (obj == null) return PadBindings()
        return PadBindings(
            obj.keys().asSequence().associate { name ->
                val key = obj.getInt(name)
                require(key == 0 || PadTouch.isTouch(key) || key in Presets.codes.values) { "手柄键位无效" }
                PadButton.valueOf(name) to key
            },
        )
    }
}
