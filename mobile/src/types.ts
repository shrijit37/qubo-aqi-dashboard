export type Band =
  | 'good'
  | 'moderate'
  | 'sensitive'
  | 'unhealthy'
  | 'very'
  | 'hazardous'
  | 'waiting'

export type Snapshot = {
  aqi: number | null
  pm25: number | null
  avg_pm25_24h: number | null
  category: string
  band: Band
  color: string
  note: string
  outdoor_aqi: number | null
  outdoor_pm25: number | null
  location_name: string | null
  outdoor_wind: { speed: number | null; direction: number | null } | null
  direction: string
  target_aqi: number | null
  improvement_min: number | null
  is_on: boolean | null
  fan_speed: number | null
  mode: string | null
  filter_life: number | null
  fresh: boolean
  stale_reason: string | null
  age_seconds: number | null
  updated_at: string | null
  mqtt: string | null
  server_time: number
  control_enabled: boolean
  control_mode: string | null
  target_pm25: number | null
}

export type HistoryRow = {
  minute: number
  pm25: number
  avg_pm25: number
  recorded_at: string
}

export type UserSettings = {
  /** Android foreground service / iOS Live Activity toggle. */
  liveNotification: boolean
  /** Refresh cadence for the persistent notification. */
  liveIntervalMs: number
  showOutdoor: boolean
  showFan: boolean
  showTrend: boolean
  showLocation: boolean
  /** Threshold alerts (locally displayed + remote push registered with backend). */
  pushEnabled: boolean
  alertThresholds: number[]
  /** Background polling for widget/Live Activity updates. */
  widgetRefresh: boolean
}

export const DEFAULT_SETTINGS: UserSettings = {
  liveNotification: false,
  liveIntervalMs: 60_000,
  showOutdoor: true,
  showFan: true,
  showTrend: true,
  showLocation: true,
  pushEnabled: true,
  alertThresholds: [100, 150],
  widgetRefresh: true,
}

export type WidgetSnapshot = {
  aqi: string
  category: string
  color: string
  pm25: string
  outdoorAqi: string
  fan: string
  trend: string
  updated: string
  fresh: boolean
  location: string
}
