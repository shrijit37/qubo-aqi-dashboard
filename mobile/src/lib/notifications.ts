import { Platform } from 'react-native'
import Constants from 'expo-constants'
import * as Device from 'expo-device'
import * as Notifications from 'expo-notifications'

import { EAS_PROJECT_ID, PUSH_CHANNEL_ID } from '../config'

Notifications.setNotificationHandler({
  handleNotification: async () => ({
    shouldShowAlert: true,
    shouldPlaySound: true,
    shouldSetBadge: false,
    shouldShowBanner: true,
    shouldShowList: true,
  }),
})

export async function ensureNotificationChannels(): Promise<void> {
  if (Platform.OS !== 'android') return
  await Notifications.setNotificationChannelAsync(PUSH_CHANNEL_ID, {
    name: 'Air quality alerts',
    importance: Notifications.AndroidImportance.DEFAULT,
    vibrationPattern: [0, 250, 250, 250],
    lightColor: '#00e400',
    sound: 'default',
    description: 'AQI threshold and band-change alerts',
  })
  await Notifications.setNotificationChannelAsync('aqi_live', {
    name: 'Live air quality',
    importance: Notifications.AndroidImportance.LOW,
    vibrationPattern: [],
    lightColor: '#00e400',
    sound: null,
    showBadge: false,
    description: 'Ongoing live indoor AQI notification',
  })
}

export async function requestNotificationPermissions(): Promise<boolean> {
  await ensureNotificationChannels()
  if (!Device.isDevice) return false
  const current = await Notifications.getPermissionsAsync()
  let status = current.status
  if (status !== 'granted') {
    const asked = await Notifications.requestPermissionsAsync()
    status = asked.status
  }
  return status === 'granted'
}

/** Returns an Expo push token only when an EAS project ID is configured. */
export async function getExpoPushToken(): Promise<string | null> {
  if (!Device.isDevice || !EAS_PROJECT_ID) return null
  try {
    const token = await Notifications.getExpoPushTokenAsync({ projectId: EAS_PROJECT_ID })
    return token.data
  } catch (error) {
    console.warn('Expo push token unavailable:', error)
    return null
  }
}

export async function showLocalAqiAlert(
  title: string,
  body: string,
  data: Record<string, unknown> = {},
): Promise<void> {
  await Notifications.scheduleNotificationAsync({
    content: {
      title,
      body,
      data: { type: 'aqi_alert', ...data },
      sound: true,
      ...(Platform.OS === 'android' ? { channelId: PUSH_CHANNEL_ID } : {}),
    },
    trigger: null,
  })
}

export function deviceLabel(): string {
  return `${Device.modelName || 'Phone'} (${Platform.OS}) · ${Constants.expoConfig?.version || '1.0.0'}`
}
