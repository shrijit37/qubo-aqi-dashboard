import Constants from 'expo-constants'

const extra = (Constants.expoConfig?.extra ?? {}) as Record<string, unknown>

export const DEFAULT_API_BASE_URL = 'https://aqi.shrijit.tech'

export const API_BASE_URL = (
  process.env.EXPO_PUBLIC_API_BASE_URL ||
  (typeof extra.apiBaseUrl === 'string' ? extra.apiBaseUrl : '') ||
  DEFAULT_API_BASE_URL
).replace(/\/+$/, '')

/** Expo project ID for remote push tokens. Set via `eas init` or EXPO_PUBLIC_EAS_PROJECT_ID. */
export const EAS_PROJECT_ID = (
  process.env.EXPO_PUBLIC_EAS_PROJECT_ID ||
  (typeof extra.easProjectId === 'string' ? extra.easProjectId : '') ||
  ''
).trim()

export const BACKGROUND_FETCH_TASK = 'aqi-background-refresh'
export const LIVE_NOTIFICATION_ID = 'aqi-live'
export const PUSH_CHANNEL_ID = 'aqi_alerts'

export const REFRESH_INTERVAL_OPTIONS = [
  { label: '30 seconds', ms: 30_000 },
  { label: '1 minute', ms: 60_000 },
  { label: '2 minutes', ms: 120_000 },
  { label: '5 minutes', ms: 300_000 },
] as const
