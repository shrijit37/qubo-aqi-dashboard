import * as BackgroundTask from 'expo-background-task'
import * as TaskManager from 'expo-task-manager'

import { BACKGROUND_FETCH_TASK } from '../config'
import { getSnapshot } from './api'
import { publishSnapshotToSurfaces } from './widget'
import { loadCachedSnapshot, loadSession, loadSettings, saveCachedSnapshot } from './storage'

/**
 * Background refresh keeps the home-screen widget and iOS Live Activity in sync
 * when the app is suspended. On Android the foreground service handles the
 * high-frequency live notification; this task is the cross-platform fallback.
 */
TaskManager.defineTask(BACKGROUND_FETCH_TASK, async () => {
  try {
    const [session, settings] = await Promise.all([loadSession(), loadSettings()])
    if (!session || (!settings.widgetRefresh && !settings.liveNotification)) {
      return BackgroundTask.BackgroundTaskResult.Success
    }
    const snapshot = await getSnapshot(session)
    await saveCachedSnapshot(snapshot)
    publishSnapshotToSurfaces(snapshot, settings.liveNotification)
    return BackgroundTask.BackgroundTaskResult.Success
  } catch (error) {
    console.warn('Background AQI refresh failed:', error)
    // Keep the last cached reading on the widget instead of blanking it.
    const cached = await loadCachedSnapshot()
    if (cached) publishSnapshotToSurfaces(cached, false)
    return BackgroundTask.BackgroundTaskResult.Failed
  }
})

export async function syncBackgroundTask(enabled: boolean): Promise<void> {
  const registered = await TaskManager.isTaskRegisteredAsync(BACKGROUND_FETCH_TASK)
  if (!enabled) {
    if (registered) await BackgroundTask.unregisterTaskAsync(BACKGROUND_FETCH_TASK)
    return
  }
  if (!registered) {
    await BackgroundTask.registerTaskAsync(BACKGROUND_FETCH_TASK, {
      minimumInterval: 15,
    })
  }
}
