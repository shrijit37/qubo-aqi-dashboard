package tech.shrijit.aqi.live

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.graphics.Color
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.content.ContextCompat
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.Executors
import kotlin.math.roundToInt

/**
 * Ongoing foreground notification that polls the compact mobile snapshot every
 * minute so the AQI (plus PM2.5, outdoor AQI, fan speed, trend and freshness)
 * stays live in the Android notification bar even when the app is in the
 * background or its process has been killed.
 */
class AqiLiveService : Service() {
  companion object {
    private const val CHANNEL_ID = "aqi_live"
    private const val NOTIFICATION_ID = 202612
    private const val PREFS = "aqi_live_prefs"
    private const val KEY_CONFIG = "config"
    private const val ACTION_DISABLE = "tech.shrijit.aqi.live.DISABLE"
    private const val ACTION_REFRESH = "tech.shrijit.aqi.live.REFRESH"
    private const val DEFAULT_INTERVAL_MS = 60_000L

    @Volatile
    private var running = false

    fun saveConfig(context: Context, json: String) {
      context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        .edit().putString(KEY_CONFIG, json).apply()
    }

    fun loadConfig(context: Context): JSONObject? {
      val raw = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        .getString(KEY_CONFIG, null) ?: return null
      return try {
        JSONObject(raw)
      } catch (_: Exception) {
        null
      }
    }

    fun disable(context: Context) {
      saveConfig(context, """{"enabled":false}""")
      stop(context)
    }

    private fun stop(context: Context) {
      try {
        context.stopService(Intent(context, AqiLiveService::class.java))
      } catch (_: Exception) {
        // Service was already stopped.
      }
    }

    fun start(context: Context, forceRefresh: Boolean = false) {
      val intent = Intent(context, AqiLiveService::class.java).apply {
        if (forceRefresh) action = ACTION_REFRESH
      }
      try {
        ContextCompat.startForegroundService(context, intent)
      } catch (e: Exception) {
        // Android 12+ restricts background FGS starts (e.g. directly after boot).
        // The next foreground launch of the app retries automatically.
        android.util.Log.w("AqiLiveService", "Could not start foreground service", e)
      }
    }

    fun isRunning(): Boolean = running
  }

  private val executor = Executors.newSingleThreadExecutor()
  private val handler = Handler(Looper.getMainLooper())
  private var tick: Runnable? = null
  private var config = JSONObject()

  override fun onCreate() {
    super.onCreate()
    createChannel()
  }

  override fun onBind(intent: Intent?): IBinder? = null

  override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
    if (intent?.action == ACTION_DISABLE) {
      disable(this)
      stopSelf()
      return START_NOT_STICKY
    }
    val cfg = loadConfig(this)
    if (cfg == null || !cfg.optBoolean("enabled", false)) {
      stopForeground(STOP_FOREGROUND_REMOVE)
      stopSelf()
      return START_NOT_STICKY
    }
    config = cfg
    running = true
    startAsForeground(buildNotification(null, "Connecting to air-quality feed…"))
    tick?.let { handler.removeCallbacks(it) }
    scheduleTick(0L)
    return START_STICKY
  }

  override fun onDestroy() {
    running = false
    tick?.let { handler.removeCallbacks(it) }
    executor.shutdownNow()
    super.onDestroy()
  }

  private fun createChannel() {
    if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
    val channel = NotificationChannel(
      CHANNEL_ID,
      "Live air quality",
      NotificationManager.IMPORTANCE_LOW,
    ).apply {
      description = "Ongoing live indoor AQI, PM2.5, outdoor air quality and fan status"
      setShowBadge(false)
      enableVibration(false)
      setSound(null, null)
    }
    getSystemService(NotificationManager::class.java).createNotificationChannel(channel)
  }

  private fun startAsForeground(notification: Notification) {
    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
      startForeground(NOTIFICATION_ID, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC)
    } else {
      startForeground(NOTIFICATION_ID, notification)
    }
  }

  private fun scheduleTick(delayMs: Long) {
    val runnable = Runnable {
      val current = loadConfig(this)
      if (current == null || !current.optBoolean("enabled", false)) {
        disable(this)
        stopForeground(STOP_FOREGROUND_REMOVE)
        stopSelf()
        return@Runnable
      }
      config = current
      executor.execute {
        val snapshot = fetchSnapshot(config)
        handler.post {
          if (!running) return@post
          val message = when {
            snapshot == null -> "Feed unreachable · retrying"
            snapshot.optBoolean("fresh") -> null
            else -> "Cached · not live"
          }
          try {
            NotificationManagerCompat.from(this)
              .notify(NOTIFICATION_ID, buildNotification(snapshot, message))
          } catch (_: SecurityException) {
            // Notification permission was revoked while the service was running.
          }
          val interval = (config.optLong("intervalMs", DEFAULT_INTERVAL_MS))
            .coerceIn(15_000L, 15 * 60_000L)
          scheduleTick(interval)
        }
      }
    }
    tick = runnable
    handler.postDelayed(runnable, delayMs)
  }

  private fun validBearerToken(token: String): Boolean =
    token.length in 16..4096 && token.none { it <= ' ' || it == '\r' || it == '\n' }

  private fun fetchSnapshot(cfg: JSONObject): JSONObject? {
    val baseUrl = cfg.optString("serverUrl", "").trimEnd('/')
    val token = cfg.optString("token", "")
    // Only forward a well-formed bearer token; never allow header injection
    // from tampered shared preferences (CR/LF or spaces would split headers).
    if (baseUrl.isEmpty() || token.isEmpty() || !validBearerToken(token)) return null
    if (!baseUrl.startsWith("https://") && !baseUrl.startsWith("http://")) return null
    var connection: HttpURLConnection? = null
    return try {
      val url = URL("$baseUrl/api/mobile/snapshot")
      connection = (url.openConnection() as HttpURLConnection).apply {
        requestMethod = "GET"
        connectTimeout = 8_000
        readTimeout = 10_000
        setRequestProperty("Authorization", "Bearer $token")
        setRequestProperty("Accept", "application/json")
      }
      if (connection.responseCode != 200) return null
      JSONObject(connection.inputStream.bufferedReader().use { it.readText() })
    } catch (_: Exception) {
      null
    } finally {
      connection?.disconnect()
    }
  }

  private fun buildNotification(snapshot: JSONObject?, status: String?): Notification {
    val launchIntent = packageManager.getLaunchIntentForPackage(packageName)?.apply {
      flags = Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
    }
    // minSdk is 24, so FLAG_IMMUTABLE is always honored on supported devices.
    val contentPending = PendingIntent.getActivity(
      this, 0, launchIntent,
      PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
    )
    val refreshPending = PendingIntent.getService(
      this, 1, Intent(this, AqiLiveService::class.java).apply { action = ACTION_REFRESH },
      PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
    )
    val disablePending = PendingIntent.getService(
      this, 2, Intent(this, AqiLiveService::class.java).apply { action = ACTION_DISABLE },
      PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
    )

    val title: String
    val summary: String
    val details: String
    var accent = "#94a3b8"

    if (snapshot == null) {
      title = "Qubo AQI"
      summary = status ?: "Waiting for a reading"
      details = summary
    } else {
      val aqi = snapshot.opt("aqi")
      val pm25 = snapshot.opt("pm25")
      val aqiText = if (aqi == JSONObject.NULL || aqi == null) "—" else aqi.toString()
      val category = snapshot.optString("category", "Waiting for data")
      val color = snapshot.optString("color", "#94a3b8")
      if (snapshot.optBoolean("fresh")) accent = color

      val pmText = if (pm25 == JSONObject.NULL || pm25 == null) "—" else formatNumber(pm25)
      title = if (aqiText == "—") "Qubo AQI · waiting" else "AQI $aqiText · $category"
      val lines = mutableListOf<String>()
      lines.add("Indoor PM2.5 $pmText µg/m³")

      if (config.optBoolean("showOutdoor", true)) {
        val outdoorAqi = snapshot.opt("outdoor_aqi")
        val outdoorText = if (outdoorAqi == JSONObject.NULL || outdoorAqi == null) "—" else outdoorAqi.toString()
        val location = if (config.optBoolean("showLocation", true)) {
          snapshot.optString("location_name", "").takeIf { it.isNotBlank() }?.let { " · $it" } ?: ""
        } else ""
        lines.add("Outdoor AQI $outdoorText$location")
      }
      if (config.optBoolean("showFan", true)) {
        val speed = snapshot.opt("fan_speed")
        val speedText = if (speed == JSONObject.NULL || speed == null) "—" else speed.toString()
        val mode = snapshot.optString("mode", "manual")
        val filter = snapshot.opt("filter_life")
        val filterText = if (filter == JSONObject.NULL || filter == null) "" else " · filter $filter%"
        val power = if (snapshot.optBoolean("is_on", true)) "" else " · off"
        lines.add("Fan $mode · speed $speedText$filterText$power")
      }
      if (config.optBoolean("showTrend", true)) {
        val direction = snapshot.optString("direction", "steady")
        val target = snapshot.opt("target_aqi")
        val minutes = snapshot.opt("improvement_min")
        val trend = if (target != JSONObject.NULL && target != null && minutes != JSONObject.NULL && minutes != null) {
          " · could reach AQI $target in ~$minutes min"
        } else ""
        lines.add("Trend $direction$trend")
      }
      val ageSeconds = snapshot.optLong("age_seconds", -1)
      val updated = snapshot.optString("updated_at", "")
      val updatedLabel = formatTime(updated)
      val freshness = if (snapshot.optBoolean("fresh")) {
        "Live"
      } else if (ageSeconds >= 0) {
        "Cached · ${ageSeconds / 60} min old"
      } else {
        "Cached · not live"
      }
      status?.let { lines.add(it) }
      val note = snapshot.optString("note", "")
      if (note.isNotBlank()) lines.add(note)
      lines.add("Updated $updatedLabel · $freshness")

      summary = "$title · PM2.5 $pmText µg/m³"
      details = lines.joinToString("\n")
    }

    val builder = NotificationCompat.Builder(this, CHANNEL_ID)
      .setSmallIcon(R.drawable.aqi_stat_icon)
      .setContentTitle(title)
      .setContentText(summary)
      .setStyle(NotificationCompat.BigTextStyle().bigText(details))
      .setOngoing(true)
      .setAutoCancel(false)
      .setOnlyAlertOnce(true)
      .setPriority(NotificationCompat.PRIORITY_LOW)
      .setCategory(NotificationCompat.CATEGORY_STATUS)
      .setColor(resolveColor(accent))
      .setContentIntent(contentPending)
      .addAction(R.drawable.aqi_stat_icon, "Refresh", refreshPending)
      .addAction(R.drawable.aqi_stat_icon, "Turn off", disablePending)

    return builder.build()
  }

  private fun resolveColor(hex: String): Int {
    return try {
      Color.parseColor(hex)
    } catch (_: IllegalArgumentException) {
      Color.parseColor("#94a3b8")
    }
  }

  private fun formatNumber(value: Any): String {
    return try {
      val n = value.toString().toDouble()
      if (n < 10) String.format(Locale.US, "%.1f", n) else n.roundToInt().toString()
    } catch (_: Exception) {
      value.toString()
    }
  }

  private fun formatTime(iso: String): String {
    if (iso.isBlank()) return "—"
    return try {
      val parser = SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss", Locale.US)
      val date = parser.parse(iso.substring(0, minOf(iso.length, 19)))
      SimpleDateFormat("HH:mm", Locale.getDefault()).format(date ?: Date())
    } catch (_: Exception) {
      "—"
    }
  }
}
