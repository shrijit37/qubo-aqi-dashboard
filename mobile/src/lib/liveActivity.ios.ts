import { Platform } from 'react-native'

import AqiLiveActivity from '../widgets/AqiLiveActivity'
import type { WidgetSnapshot } from '../types'

let current: ReturnType<typeof AqiLiveActivity.start> | null = null

export async function updateLiveActivity(props: WidgetSnapshot, enabled: boolean): Promise<void> {
  try {
    if (!enabled) {
      if (current) {
        await current.end('immediate')
        current = null
      }
      return
    }
    if (Platform.OS !== 'ios') return
    if (current) {
      await current.update(props)
    } else {
      const existing = AqiLiveActivity.getInstances()
      current = existing[0] ?? AqiLiveActivity.start(props, 'quboaqi://dashboard')
      await current.update(props)
    }
  } catch (error) {
    // Live Activities require iOS 16.2+ and user permission; never crash polling.
    console.warn('Live Activity update failed:', error)
  }
}

export async function endLiveActivity(): Promise<void> {
  if (current) {
    await current.end('immediate')
    current = null
  }
}
