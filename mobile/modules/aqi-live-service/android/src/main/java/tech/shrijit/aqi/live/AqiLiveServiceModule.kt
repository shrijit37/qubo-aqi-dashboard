package tech.shrijit.aqi.live

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.os.Build
import androidx.core.content.ContextCompat
import expo.modules.kotlin.modules.Module
import expo.modules.kotlin.modules.ModuleDefinition

class AqiLiveServiceModule : Module() {
  private val context: Context
    get() = requireNotNull(appContext.reactContext) { "Android context is unavailable" }

  override fun definition() = ModuleDefinition {
    Name("AqiLiveService")

    /** Persist the config and start the ongoing foreground notification. */
    Function("start") { configJson: String ->
      if (!hasNotificationPermission()) return@Function false
      AqiLiveService.saveConfig(context, configJson)
      AqiLiveService.start(context)
      true
    }

    Function("stop") {
      AqiLiveService.disable(context)
    }

    Function("refresh") {
      AqiLiveService.start(context, forceRefresh = true)
    }

    Function("isRunning") {
      AqiLiveService.isRunning()
    }

    Function("hasPermission") {
      hasNotificationPermission()
    }
  }

  private fun hasNotificationPermission(): Boolean {
    if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) return true
    return ContextCompat.checkSelfPermission(
      context,
      Manifest.permission.POST_NOTIFICATIONS
    ) == PackageManager.PERMISSION_GRANTED
  }
}
