package io.petitpad.poc.data

import android.content.Context
import android.graphics.BitmapFactory
import android.util.AtomicFile
import android.util.Base64
import io.petitpad.poc.profile.*
import org.json.JSONArray
import org.json.JSONObject
import java.io.File

internal object JsonSerializer {
    fun encode(layout: KeyboardLayout) = JSONObject().put("schema",1).put("name",layout.name)
        .put("locked",layout.locked).put("keys",JSONArray().apply {
            for (key in layout.keys) put(JSONObject().apply {
                put("code",key.code); put("text",key.label); put("x",key.x); put("y",key.y)
                put("size",key.size); put("rotation",key.rotation); put("alpha",key.alpha)
                put("visible",key.visible); put("style",key.style.name); put("image",key.image)
                put("targetX",key.targetX); put("targetY",key.targetY)
            })
        })

    fun decode(data: JSONObject): KeyboardLayout {
        require(data.getInt("schema") == 1)
        val array = data.getJSONArray("keys")
        require(array.length() in 1..80)
        val keys = List(array.length()) { index ->
            val obj = array.getJSONObject(index)
            fun number(field: String, min: Float = 0f, max: Float = 1f) =
                obj.getDouble(field).toFloat().also { require(it in min..max) }
            val image = obj.getString("image")
            if (image.isNotEmpty()) require(bitmap(image) != null)
            KeyBinding(obj.getString("text").also { require(it.length <= 16) },
                obj.getInt("code").also { require(it in Presets.codes.values) },
                number("x"),number("y"),number("size",.04f,.30f),number("rotation",-180f,180f),
                number("alpha",.1f),obj.getBoolean("visible"),KeyStyle.valueOf(obj.getString("style")),
                image,number("targetX"),number("targetY"))
        }
        return KeyboardLayout(data.getString("name"),keys,data.getBoolean("locked"))
    }

    fun bitmap(encoded: String): android.graphics.Bitmap? {
        if (encoded.isEmpty() || encoded.length > 150000) return null
        return runCatching {
            val bytes = Base64.decode(encoded,Base64.DEFAULT)
            val options = BitmapFactory.Options().apply { inJustDecodeBounds = true }
            BitmapFactory.decodeByteArray(bytes,0,bytes.size,options)
            require(options.outWidth in 1..160 && options.outHeight in 1..160)
            BitmapFactory.decodeByteArray(bytes,0,bytes.size)
        }.getOrNull()
    }
}

internal class LayoutStorage(context: Context) {
    private val file = AtomicFile(File(context.filesDir,"keyboard.json"))
    fun read() = if (!file.baseFile.exists()) Presets.create("WASD")
        else JsonSerializer.decode(JSONObject(String(file.readFully(), Charsets.UTF_8)))
    fun save(value: KeyboardLayout) {
        val data = JsonSerializer.encode(value).toString().toByteArray()
        require(data.size <= 2_000_000)
        val stream = file.startWrite()
        try {
            stream.write(data)
            file.finishWrite(stream)
        } catch (e: Exception) {
            file.failWrite(stream)
            throw e
        }
    }
}
