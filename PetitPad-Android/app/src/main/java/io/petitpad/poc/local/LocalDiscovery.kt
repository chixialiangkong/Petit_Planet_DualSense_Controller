package io.petitpad.poc.local

import android.content.Context
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.net.nsd.NsdManager
import android.net.nsd.NsdServiceInfo
import android.os.Build
import java.io.IOException
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.NetworkInterface
import java.net.ServerSocket
import java.util.Collections
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.withTimeoutOrNull

internal object LocalEndpointValidator {
    /**
     * Confirm an mDNS-discovered port belongs to this device:
     * 1. Port must be in valid unprivileged range and not excluded.
     * 2. At least one resolved address must match a local NetworkInterface address.
     * 3. Local loopback port check confirms a local daemon is actually bound to that port.
     */
    fun isLocalPortBound(port: Int): Boolean {
        if (port !in 1024..65535) return false
        return try {
            ServerSocket().use { socket ->
                socket.reuseAddress = false
                socket.bind(InetSocketAddress(LocalAdb.HOST, port), 1)
                false
            }
        } catch (_: IOException) {
            true
        }
    }

    fun matchesLocalInterface(addresses: List<InetAddress>): Boolean =
        addresses.any { address ->
            address.isLoopbackAddress ||
                runCatching { NetworkInterface.getByInetAddress(address) != null }.getOrDefault(false)
        }
}

/**
 * Only use local addresses and loopback-port occupancy checks to confirm our own announcement.
 * All ADB traffic connects exclusively to 127.0.0.1.
 */
@Suppress("DEPRECATION")
internal suspend fun discoverPort(
    context: Context,
    pairing: Boolean,
    exclude: Int? = null,
    timeoutMs: Long = 4500L,
): Int? {
    val type = if (pairing) SERVICE_TYPE_PAIRING else SERVICE_TYPE_CONNECT
    val nsd = context.getSystemService(NsdManager::class.java) ?: return null
    val result = CompletableDeferred<Int?>()
    val seen = Collections.synchronizedSet(mutableSetOf<String>())
    val listener = object : NsdManager.DiscoveryListener {
        override fun onDiscoveryStarted(serviceType: String) = Unit
        override fun onDiscoveryStopped(serviceType: String) = Unit
        override fun onStartDiscoveryFailed(serviceType: String, code: Int) {
            result.complete(null)
        }
        override fun onStopDiscoveryFailed(serviceType: String, code: Int) = Unit
        override fun onServiceLost(service: NsdServiceInfo) {
            seen.remove(service.serviceName)
        }
        override fun onServiceFound(service: NsdServiceInfo) {
            if (!result.isActive) return
            if (!seen.add(service.serviceName)) return
            runCatching {
                nsd.resolveService(service, object : NsdManager.ResolveListener {
                    override fun onResolveFailed(serviceInfo: NsdServiceInfo, code: Int) {
                        seen.remove(serviceInfo.serviceName)
                    }
                    override fun onServiceResolved(info: NsdServiceInfo) {
                        if (info.port !in 1024..65535 || info.port == exclude || !result.isActive) return
                        val addresses = if (Build.VERSION.SDK_INT >= 34) info.hostAddresses else listOfNotNull(info.host)
                        if (LocalEndpointValidator.matchesLocalInterface(addresses) &&
                            LocalEndpointValidator.isLocalPortBound(info.port)
                        ) {
                            result.complete(info.port)
                        }
                    }
                })
            }
        }
    }
    return try {
        nsd.discoverServices(type, NsdManager.PROTOCOL_DNS_SD, listener)
        withTimeoutOrNull(timeoutMs) { result.await() }
    } catch (e: CancellationException) {
        throw e
    } catch (_: RuntimeException) {
        null
    } finally {
        result.cancel()
        seen.clear()
        runCatching { nsd.stopServiceDiscovery(listener) }
    }
}

internal fun isWifiConnected(context: Context): Boolean {
    val cm = context.getSystemService(ConnectivityManager::class.java) ?: return false
    val active: Network = cm.activeNetwork ?: return false
    val caps = cm.getNetworkCapabilities(active) ?: return false
    return caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) ||
        caps.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET)
}

internal const val SERVICE_TYPE_PAIRING = "_adb-tls-pairing._tcp"
internal const val SERVICE_TYPE_CONNECT = "_adb-tls-connect._tcp"
