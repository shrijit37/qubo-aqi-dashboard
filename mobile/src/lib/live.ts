import { Platform } from 'react-native'

import {
  hasLiveNotificationPermission,
  isLiveNotificationRunning,
  refreshLiveNotification,
  startLiveNotification,
  stopLiveNotification,
} from '../../modules/aqi-live-service/src'
import type { Snapshot, UserSettings } from '../types'
import type { Session } from './storage'
import { publishSnapshotToSurfaces, stopLiveActivity } from './widget'

/** Android uses an ongoing foreground service; iOS uses a Live Activity. */
export function persistentFeatureName(): string {
  return Platform.OS === 'android'
    ? 'Persistent live notification'
    : 'Live Activity (Lock Screen / Dynamic Island)'
}

export function persistentFeatureDescription(): string {
  return Platform.OS === 'android'
    ? 'An ongoing notification in the status bar that polls the live AQI, PM2.5, outdoor AQI, fan speed and trend even when the app is in the background.'
    : 'iOS does not allow an always-on notification-bar entry. A live AQI banner appears on the Lock Screen and in the Dynamic Island while enabled.'
}

export function androidLivePermissionGranted(): boolean {
  return Platform.OS === 'android' ? hasLiveNotificationPermission() : true
}

export function liveServiceRunning(): boolean {
  return Platform.OS === 'android' ? isLiveNotificationRunning() : false
}

export function syncLiveSurfaces(
  session: Session,
  settings: UserSettings,
  snapshot: Snapshot | null,
): void {
  if (snapshot) {
    publishSnapshotToSurfaces(snapshot, settings.liveNotification)
  }
  if (Platform.OS === 'android') {
    if (settings.liveNotification) {
      startLiveNotification({
        enabled: true,
        serverUrl: session.serverUrl,
        token: session.token,
        intervalMs: settings.liveIntervalMs,
        showOutdoor: settings.showOutdoor,
        showFan: settings.showFan,
        showTrend: settings.showTrend,
        showLocation: settings.showLocation,
      })
    } else {
      stopLiveNotification()
    }
  }
}

export function refreshAndroidLiveNotification(): void {
  if (Platform.OS === 'android') refreshLiveNotification()
}

export function stopAllLiveSurfaces(): void {
  if (Platform.OS === 'android') stopLiveNotification()
  stopLiveActivity()
}
