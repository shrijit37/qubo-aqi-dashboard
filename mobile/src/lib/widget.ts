import { Platform } from 'react-native'

import AqiWidget from '../widgets/AqiWidget'
import { toWidgetSnapshot } from './aqi'
import type { Snapshot } from '../types'
import { updateLiveActivity, endLiveActivity } from './liveActivity'

export function publishSnapshotToSurfaces(snapshot: Snapshot, liveNotification: boolean): void {
  const props = toWidgetSnapshot(snapshot)
  try {
    AqiWidget.updateSnapshot(props)
  } catch (error) {
    console.warn('Widget update failed:', error)
  }
  void updateLiveActivity(props, liveNotification && Platform.OS === 'ios')
}

export function stopLiveActivity(): void {
  void endLiveActivity()
}
