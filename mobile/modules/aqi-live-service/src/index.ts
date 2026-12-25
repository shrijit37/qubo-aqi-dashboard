import { requireOptionalNativeModule } from 'expo-modules-core'

export type LiveNotificationConfig = {
  enabled: boolean
  serverUrl: string
  token: string
  intervalMs: number
  showOutdoor: boolean
  showFan: boolean
  showTrend: boolean
  showLocation: boolean
}

export type AqiLiveServiceInterface = {
  start(configJson: string): boolean
  stop(): void
  refresh(): void
  isRunning(): boolean
  hasPermission(): boolean
}

const native = requireOptionalNativeModule<AqiLiveServiceInterface>('AqiLiveService')

export const AqiLiveService: AqiLiveServiceInterface | null = native

export function startLiveNotification(config: LiveNotificationConfig): boolean {
  if (!native) return false
  return native.start(JSON.stringify(config))
}

export function stopLiveNotification(): void {
  native?.stop()
}

export function refreshLiveNotification(): void {
  native?.refresh()
}

export function isLiveNotificationRunning(): boolean {
  return native?.isRunning() ?? false
}

export function hasLiveNotificationPermission(): boolean {
  return native?.hasPermission() ?? false
}
