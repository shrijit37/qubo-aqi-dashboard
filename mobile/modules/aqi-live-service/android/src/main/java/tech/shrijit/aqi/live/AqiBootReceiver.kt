package tech.shrijit.aqi.live

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent

/** Restores the live notification after a reboot when the user left it enabled. */
class AqiBootReceiver : BroadcastReceiver() {
  override fun onReceive(context: Context, intent: Intent) {
    if (intent.action != Intent.ACTION_BOOT_COMPLETED) return
    val config = AqiLiveService.loadConfig(context) ?: return
    if (!config.optBoolean("enabled", false)) return
    AqiLiveService.start(context)
  }
}
