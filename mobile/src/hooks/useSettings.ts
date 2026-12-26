import { useCallback, useEffect, useState, type MutableRefObject } from 'react'

import { syncBackgroundTask } from '../lib/background'
import { syncLiveSurfaces } from '../lib/live'
import { loadSettings, saveSettings, type Session } from '../lib/storage'
import { DEFAULT_SETTINGS, type Snapshot, type UserSettings } from '../types'

export function useSettings(
  session: Session,
  snapshotRef: MutableRefObject<Snapshot | null>,
) {
  const [settings, setSettings] = useState<UserSettings>({ ...DEFAULT_SETTINGS })
  const [ready, setReady] = useState(false)

  useEffect(() => {
    let active = true
    loadSettings().then((loaded) => {
      if (!active) return
      setSettings(loaded)
      setReady(true)
      void syncBackgroundTask(loaded.widgetRefresh || loaded.liveNotification)
      syncLiveSurfaces(session, loaded, snapshotRef.current)
    })
    return () => {
      active = false
    }
  }, [session, snapshotRef])

  const update = useCallback(
    (patch: Partial<UserSettings>) => {
      setSettings((prev) => {
        const next = { ...prev, ...patch }
        void saveSettings(next)
        void syncBackgroundTask(next.widgetRefresh || next.liveNotification)
        syncLiveSurfaces(session, next, snapshotRef.current)
        return next
      })
    },
    [session, snapshotRef],
  )

  return { settings, update, ready }
}
