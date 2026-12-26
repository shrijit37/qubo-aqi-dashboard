import type { WidgetSnapshot } from '../types'

// Android uses the native ongoing foreground notification instead of Live Activities.
export async function updateLiveActivity(_props: WidgetSnapshot, _enabled: boolean): Promise<void> {}
export async function endLiveActivity(): Promise<void> {}
