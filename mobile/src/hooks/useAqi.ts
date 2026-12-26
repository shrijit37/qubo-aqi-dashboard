import { useCallback, useEffect, useRef, useState } from 'react'
import { AppState, Platform, type AppStateStatus } from 'react-native'

import * as Notifications from 'expo-notifications'

import {
  ApiError,
  getHistory,
  getSnapshot,
  mobileLogout,
  registerPushToken,
  setPushThresholds,
  unregisterPushToken,
} from '../lib/api'
import { syncLiveSurfaces, stopAllLiveSurfaces } from '../lib/live'
import { deviceLabel, getExpoPushToken, requestNotificationPermissions, showLocalAqiAlert } from '../lib/notifications'
import {
  clearSession,
  loadAlertState,
  loadCachedSnapshot,
  loadPushToken,
  saveAlertState,
  saveCachedSnapshot,
  savePushToken,
  type Session,
} from '../lib/storage'
import { publishSnapshotToSurfaces } from '../lib/widget'
import type { HistoryRow, Snapshot, UserSettings } from '../types'

const LOCAL_ALERT_COOLDOWN_MS = 15 * 60_000

export function useAqiData(session: Session, settings: UserSettings) {
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null)
  const [history, setHistory] = useState<HistoryRow[]>([])
  const [refreshing, setRefreshing] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [sessionExpired, setSessionExpired] = useState(false)
  const lastPushTokenRef = useRef<string | null>(null)

  const refresh = useCallback(async () => {
    setRefreshing(true)
    try {
      const [next, rows] = await Promise.all([getSnapshot(session), getHistory(session, 6)])
      setSnapshot(next)
      setHistory(rows)
      setError(null)
      await saveCachedSnapshot(next)
      syncLiveSurfaces(session, settings, next)

      // Local alert fallback: the backend sends the same threshold alert via
      // Expo Push when a remote push token is registered.
      if (settings.pushEnabled && next.aqi != null && next.fresh && !lastPushTokenRef.current) {
        const crossed = settings.alertThresholds.find((t) => next.aqi! >= t)
        const state = await loadAlertState()
        if (
          crossed != null
          && (!state || Date.now() - state.at > LOCAL_ALERT_COOLDOWN_MS || state.aqi! < crossed)
        ) {
          await saveAlertState({ aqi: next.aqi, at: Date.now() })
          await showLocalAqiAlert(
            `AQI reached ${crossed}`,
            `Indoor AQI ${next.aqi} (${next.category}) · PM2.5 ${next.pm25 ?? '—'} µg/m³`,
            { aqi: next.aqi, band: next.band },
          )
        }
      }
      return next
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        setSessionExpired(true)
      } else {
        setError(err instanceof Error ? err.message : 'Could not refresh air-quality data')
      }
      return null
    } finally {
      setRefreshing(false)
    }
  }, [session, settings])

  useEffect(() => {
    let active = true
    loadCachedSnapshot().then((cached) => {
      if (active && cached) {
        setSnapshot(cached)
        publishSnapshotToSurfaces(cached, false)
      }
      if (active) void refresh()
    })
    return () => {
      active = false
    }
  }, [refresh])

  useEffect(() => {
    const timer = setInterval(() => void refresh(), 60_000)
    const onAppState = (state: AppStateStatus) => {
      if (state === 'active') void refresh()
    }
    const subscription = AppState.addEventListener('change', onAppState)
    return () => {
      clearInterval(timer)
      subscription.remove()
    }
  }, [refresh])

  /** Register (or unregister) the Expo push token and alert thresholds. */
  useEffect(() => {
    let active = true
    async function syncPush() {
      const existing = await loadPushToken()
      if (!settings.pushEnabled) {
        if (existing) {
          try {
            await unregisterPushToken(session, existing)
          } catch { /* best effort */ }
          await savePushToken(null)
        }
        lastPushTokenRef.current = null
        return
      }
      const granted = await requestNotificationPermissions()
      if (!granted) {
        lastPushTokenRef.current = null
        return
      }
      const token = await getExpoPushToken()
      lastPushTokenRef.current = token
      if (!token) return
      try {
        await registerPushToken(session, {
          token,
          platform: Platform.OS === 'ios' ? 'ios' : 'android',
          device_name: deviceLabel(),
          live_notification: settings.liveNotification,
          widget_enabled: settings.widgetRefresh,
        })
        await savePushToken(token)
        await setPushThresholds(session, settings.alertThresholds)
      } catch (err) {
        console.warn('Push token registration failed:', err)
      }
    }
    if (active) void syncPush()
    return () => {
      active = false
    }
  }, [
    session,
    settings.pushEnabled,
    settings.liveNotification,
    settings.widgetRefresh,
    settings.alertThresholds,
  ])

  useEffect(() => {
    const sub = Notifications.addNotificationResponseReceivedListener(() => {
      void refresh()
    })
    return () => sub.remove()
  }, [refresh])

  const signOut = useCallback(async () => {
    stopAllLiveSurfaces()
    try {
      await mobileLogout(session)
    } catch { /* local sign-out still clears credentials */ }
    await clearSession()
    setSnapshot(null)
    setHistory([])
    setSessionExpired(true)
  }, [session])

  return {
    snapshot,
    history,
    refreshing,
    error,
    sessionExpired,
    refresh,
    signOut,
  }
}
