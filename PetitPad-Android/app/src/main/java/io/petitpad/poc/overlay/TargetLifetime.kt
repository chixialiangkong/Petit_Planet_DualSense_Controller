package io.petitpad.poc.overlay

import android.content.Context
import android.content.Intent
import android.os.*

/** The target APK has no dependency on the PetitPad class loader. */
internal class TargetLifetime(private val app: Context) : ResultReceiver(Handler(Looper.getMainLooper())) {
    companion object {
        @Volatile var focused = false
            private set
    }
    private var token: IBinder? = null
    private val died = IBinder.DeathRecipient { close() }

    @Synchronized
    override fun onReceiveResult(resultCode: Int, resultData: Bundle?) {
        if (resultCode == 2 || resultCode == 3) {
            focused = resultCode == 2
            return
        }
        val owner = resultData?.getBinder("owner")
        if (resultCode != 1 || owner == null) return close()
        if (owner === token) return
        runCatching { token?.unlinkToDeath(died,0) }
        token = owner
        try {
            owner.linkToDeath(died,0)
        } catch (_: RemoteException) {
            close()
        }
    }

    @Synchronized
    private fun close() {
        runCatching { token?.unlinkToDeath(died,0) }
        token = null
        focused = false
        app.stopService(Intent(app, OverlayService::class.java))
    }

    fun forTarget(): ResultReceiver {
        val parcel = Parcel.obtain()
        return try {
            writeToParcel(parcel,0)
            parcel.setDataPosition(0)
            ResultReceiver.CREATOR.createFromParcel(parcel)
        } finally {
            parcel.recycle()
        }
    }
}
