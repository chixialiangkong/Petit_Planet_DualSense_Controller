package io.petitpad.poc.presentation

import android.graphics.Bitmap
import android.graphics.ImageDecoder
import android.os.Bundle
import android.util.Base64
import androidx.activity.ComponentActivity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.*
import androidx.compose.foundation.gestures.detectDragGestures
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.*
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.unit.*
import io.petitpad.poc.data.JsonSerializer
import io.petitpad.poc.input.InputRouter
import io.petitpad.poc.profile.*
import java.io.ByteArrayOutputStream
import kotlin.math.roundToInt

internal val Mint = Color(0xff8be1c4)
internal val Ink = Color(0xff101a23)

@Composable
internal fun Level(label: String, value: Float, range: ClosedFloatingPointRange<Float>, change: (Float)->Unit) {
    Row(verticalAlignment = Alignment.CenterVertically) {
        Text("$label  ${if (range.endInclusive > 10) value.toInt().toString()+"°" else (value*100).roundToInt().toString()+"%"}",
            Modifier.width(112.dp),fontSize=13.sp)
        Slider(value,change, valueRange=range, modifier=Modifier.weight(1f))
    }
}

@Composable
internal fun Strip(content: @Composable RowScope.()->Unit) {
    Row(Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
        horizontalArrangement=Arrangement.spacedBy(8.dp),verticalAlignment=Alignment.CenterVertically,
        content=content)
}

class KeyboardEditor : ComponentActivity() {
    private val repo by lazy { ProfileRepository(this) }
    private var draft by mutableStateOf(KeyboardLayout("",emptyList()))
    private var index by mutableIntStateOf(0)
    private var message by mutableStateOf("")

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        draft = runCatching { repo.read().layout }.getOrElse {
            message = "布局读取失败，请检查本地配置"
            Presets.create("WASD")
        }
        setContent {
            MaterialTheme(colorScheme=darkColorScheme(primary=Mint,background=Ink)) {
                Surface(Modifier.fillMaxSize(),color=Ink) { Editor() }
            }
        }
    }

    private fun edit(key: KeyBinding, i: Int = index) {
        if (draft.locked) return
        draft = draft.copy(keys=draft.keys.toMutableList().apply { set(i,key) })
    }

    @Composable
    private fun Preview() {
        BoxWithConstraints(Modifier.fillMaxWidth().height(240.dp).background(Color(0xff1c2c3a),RoundedCornerShape(14.dp))) {
            val w = constraints.maxWidth
            val h = constraints.maxHeight
            draft.keys.forEachIndexed { i,k ->
                val side = minOf(maxWidth,maxHeight)*k.size
                val radius = if (k.style == KeyStyle.ROUND) 50 else 18
                val shape = RoundedCornerShape(radius)
                val selected = i==index
                val fill = if (!k.visible || k.style==KeyStyle.CLEAR) Color.Transparent else Color(0xff476378).copy(alpha=k.alpha)
                Box(Modifier.offset { IntOffset(((w-side.roundToPx())*k.x).roundToInt(),
                    ((h-side.roundToPx())*k.y).roundToInt()) }
                    .size(side).rotate(k.rotation).background(fill,shape)
                    .border(if (selected) 2.dp else 1.dp,if (selected) Mint else Color(0xff7391a4),shape)
                    .clickable { index=i }.pointerInput(i,w,h,draft.locked) {
                        if (!draft.locked) detectDragGestures(onDragStart={ index=i }) { change,delta ->
                            change.consume()
                            val old=draft.keys[i]
                            edit(old.copy(x=(old.x+delta.x/(w-size.width).coerceAtLeast(1)).coerceIn(0f,1f),
                                y=(old.y+delta.y/(h-size.height).coerceAtLeast(1)).coerceIn(0f,1f)),i)
                        }
                    },contentAlignment=Alignment.Center) {
                    val icon = remember(k.image) { JsonSerializer.bitmap(k.image)?.asImageBitmap() }
                    if (k.style==KeyStyle.IMAGE && icon!=null) Image(icon,null,Modifier.fillMaxSize(),alpha=k.alpha)
                    Text(k.label, fontSize=if (k.label.length>2) 8.sp else 11.sp,maxLines=1,
                        color=if (k.visible) Color.White else Color.Gray)
                }
            }
        }
    }

    @Composable
    private fun Editor() {
        val key=draft.keys[index]
        val enabled=!draft.locked
        val picker=rememberLauncherForActivityResult(ActivityResultContracts.GetContent()) { uri ->
            if (uri != null) runCatching {
                val source=ImageDecoder.createSource(contentResolver,uri)
                val image=ImageDecoder.decodeBitmap(source) { decoder,_,_ ->
                    decoder.allocator=ImageDecoder.ALLOCATOR_SOFTWARE
                    decoder.setTargetSize(128,128)
                }
                val bytes=ByteArrayOutputStream()
                check(image.compress(Bitmap.CompressFormat.PNG,100,bytes))
                edit(key.copy(style=KeyStyle.IMAGE,image=Base64.encodeToString(bytes.toByteArray(),Base64.NO_WRAP)))
            }.onFailure { message="无法读取图片" }
        }
        Column(Modifier.systemBarsPadding().imePadding().padding(horizontal=16.dp)) {
            Row(Modifier.fillMaxWidth(),verticalAlignment=Alignment.CenterVertically) {
                Text("键盘布局",Modifier.weight(1f),style=MaterialTheme.typography.titleLarge)
                TextButton(onClick={ draft=draft.copy(locked=enabled) }) {
                    Text(if (enabled) "锁定布局" else "解锁布局")
                }
                Button(onClick={
                    runCatching {
                        val b = windowManager.currentWindowMetrics.bounds
                        Geometry(b.width().toFloat(),b.height().toFloat()).validate(draft.keys)
                        repo.save(repo.read().copy(layout=draft))
                    }.onSuccess { finish() }
                        .onFailure { message=it.message ?: "保存失败，图片总大小上限 2 MB" }
                }) { Text("保存") }
            }
            if (message.isNotEmpty()) Text(message,color=MaterialTheme.colorScheme.error)
            Column(Modifier.weight(1f).verticalScroll(rememberScrollState()),
                verticalArrangement=Arrangement.spacedBy(8.dp)) {
                Strip {
                    Presets.names.forEach { name ->
                        FilterChip(draft.name==name,{ draft=Presets.create(name); index=0 },
                            { Text(name) },enabled=enabled)
                    }
                }
                Preview()
                Text("拖动按键调整位置，灰字表示已隐藏。",fontSize=13.sp,color=Mint)
                Strip {
                    draft.keys.forEachIndexed { i,k ->
                        FilterChip(i==index,{index=i},{Text(k.label.ifEmpty { "键 ${i+1}" })})
                    }
                }
                if (enabled) {
                    Strip {
                        OutlinedButton(onClick={edit(key.copy(visible=!key.visible))}) { Text(if (key.visible) "隐藏" else "显示") }
                        OutlinedButton(enabled=draft.keys.size<80,onClick={
                            draft=draft.copy(keys=draft.keys+key.copy(x=(key.x+.15f)%1f,y=(key.y+.10f)%1f))
                            index=draft.keys.lastIndex
                        }) { Text("复制") }
                        OutlinedButton(enabled=draft.keys.size>1,onClick={
                            val items=draft.keys.toMutableList()
                            items.removeAt(index)
                            index=0
                            draft=draft.copy(keys=items)
                        }) { Text("删除") }
                    }
                    OutlinedTextField(key.label,{ if (it.length<=16) edit(key.copy(label=it)) },
                        Modifier.fillMaxWidth(),label={Text("按键文字")},singleLine=true)
                    Strip {
                        Text("键码")
                        Presets.codes.forEach { (name,code) ->
                            FilterChip(key.code==code,{ edit(key.copy(code=code,label=name)) },{Text(name)})
                        }
                    }
                    Strip {
                        KeyStyle.entries.forEach { style ->
                            FilterChip(key.style==style,{
                                if (style==KeyStyle.IMAGE) picker.launch("image/*")
                                else edit(key.copy(style=style,image=""))
                            },{Text(style.title)})
                        }
                    }
                    Level("大小",key.size,.04f.. .30f) {edit(key.copy(size=it))}
                    Level("旋转",key.rotation,-180f..180f) {edit(key.copy(rotation=it))}
                    Level("不透明度",key.alpha,.1f..1f) {edit(key.copy(alpha=it))}
                    if (InputRouter.direction(key.code)==null) {
                        Text("触控目标 · 可用屏幕中的位置",color=Mint)
                        Level("目标 X",key.targetX,.01f.. .99f) {edit(key.copy(targetX=it))}
                        Level("目标 Y",key.targetY,.01f.. .99f) {edit(key.copy(targetY=it))}
                    } else Text("方向键共用游戏配置中的摇杆",color=Mint)
                    Level("水平位置",key.x,0f..1f) {edit(key.copy(x=it))}
                    Level("垂直位置",key.y,0f..1f) {edit(key.copy(y=it))}
                }
                Spacer(Modifier.height(24.dp))
            }
        }
    }
}
