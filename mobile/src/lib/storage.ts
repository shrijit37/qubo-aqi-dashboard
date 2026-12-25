import AsyncStorage from '@react-native-async-storage/async-storage'
import * as SecureStore from 'expo-secure-store'

import { DEFAULT_API_BASE_URL } from '../config'
import { DEFAULT_SETTINGS, type Snapshot, type UserSettings } from '../types'

const TOKEN_KEY = 'aqi_mobile_token'
const SERVER_KEY = 'aqi_server_url'
const PUSH_TOKEN_KEY = 'aqi_expo_push_token'
const SNAPSHOT_KEY = 'aqi_cached_snapshot'
const SETTINGS_KEY = 'aqi_user_settings'
const ALERT_STATE_KEY = 'aqi_alert_state'

export type Session = { token: string; serverUrl: string }

export async function loadSession(): Promise<Session | null> {
  const [token, serverUrl] = await Promise.all([
    SecureStore.getItemAsync(TOKEN_KEY),
    AsyncStorage.getItem(SERVER_KEY),
  ])
  if (!token) return null
  return { token, serverUrl: serverUrl || DEFAULT_API_BASE_URL }
}

export async function saveSession(session: Session): Promise<void> {
  await Promise.all([
    SecureStore.setItemAsync(TOKEN_KEY, session.token),
    AsyncStorage.setItem(SERVER_KEY, session.serverUrl),
  ])
}

export async function clearSession(): Promise<void> {
  await Promise.all([
    SecureStore.deleteItemAsync(TOKEN_KEY),
    AsyncStorage.multiRemove([PUSH_TOKEN_KEY, ALERT_STATE_KEY]),
  ])
}

export async function loadSettings(): Promise<UserSettings> {
  try {
    const raw = await AsyncStorage.getItem(SETTINGS_KEY)
    if (!raw) return { ...DEFAULT_SETTINGS }
    return { ...DEFAULT_SETTINGS, ...(JSON.parse(raw) as Partial<UserSettings>) }
  } catch {
    return { ...DEFAULT_SETTINGS }
  }
}

export async function saveSettings(settings: UserSettings): Promise<void> {
  await AsyncStorage.setItem(SETTINGS_KEY, JSON.stringify(settings))
}

export async function loadCachedSnapshot(): Promise<Snapshot | null> {
  try {
    const raw = await AsyncStorage.getItem(SNAPSHOT_KEY)
    return raw ? (JSON.parse(raw) as Snapshot) : null
  } catch {
    return null
  }
}

export async function saveCachedSnapshot(snapshot: Snapshot): Promise<void> {
  await AsyncStorage.setItem(SNAPSHOT_KEY, JSON.stringify(snapshot))
}

export async function loadPushToken(): Promise<string | null> {
  return AsyncStorage.getItem(PUSH_TOKEN_KEY)
}

export async function savePushToken(token: string | null): Promise<void> {
  if (token) await AsyncStorage.setItem(PUSH_TOKEN_KEY, token)
  else await AsyncStorage.removeItem(PUSH_TOKEN_KEY)
}

export async function loadAlertState(): Promise<{ aqi: number | null; at: number } | null> {
  try {
    const raw = await AsyncStorage.getItem(ALERT_STATE_KEY)
    return raw ? (JSON.parse(raw) as { aqi: number | null; at: number }) : null
  } catch {
    return null
  }
}

export async function saveAlertState(state: { aqi: number | null; at: number }): Promise<void> {
  await AsyncStorage.setItem(ALERT_STATE_KEY, JSON.stringify(state))
}
