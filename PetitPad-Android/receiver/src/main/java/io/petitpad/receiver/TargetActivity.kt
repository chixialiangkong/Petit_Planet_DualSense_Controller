package io.petitpad.receiver

import android.app.Activity
import android.os.Binder
import android.os.Bundle
import android.os.ResultReceiver

abstract class TargetActivity : Activity() {
    private val token = Binder()
    private val callback by lazy { intent.getParcelableExtra("onExit", ResultReceiver::class.java) }

    override fun onStart() {
        super.onStart()
        callback?.send(1, Bundle().apply { putBinder("owner",token) })
    }

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        callback?.send(if (hasFocus) 2 else 3,null)
    }

    override fun onStop() {
        if (!isChangingConfigurations) callback?.send(0,null)
        super.onStop()
    }
}
