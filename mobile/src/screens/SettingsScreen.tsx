import { Platform, ScrollView, Text, View } from 'react-native'

import { ActionButton, Card, Pill, SectionTitle, ToggleRow } from '../components/Ui'
import { REFRESH_INTERVAL_OPTIONS } from '../config'
import {
  androidLivePermissionGranted,
  liveServiceRunning,
  persistentFeatureDescription,
  persistentFeatureName,
  refreshAndroidLiveNotification,
} from '../lib/live'
import { requestNotificationPermissions } from '../lib/notifications'
import type { Session } from '../lib/storage'
import { COLORS } from '../theme'
import type { UserSettings } from '../types'

const THRESHOLD_CHOICES = [50, 100, 150, 200]

export function SettingsScreen({
  session,
  settings,
  onUpdate,
  onRefreshNow,
  onSignOut,
}: {
  session: Session
  settings: UserSettings
  onUpdate: (patch: Partial<UserSettings>) => void
  onRefreshNow: () => void
  onSignOut: () => void
}) {
  async function toggleLive(value: boolean) {
    if (value) {
      const granted = await requestNotificationPermissions()
      if (!granted) return
      if (!androidLivePermissionGranted()) return
    }
    onUpdate({ liveNotification: value })
  }

  async function togglePush(value: boolean) {
    if (value) {
      const granted = await requestNotificationPermissions()
      if (!granted) return
    }
    onUpdate({ pushEnabled: value })
  }

  function toggleThreshold(value: number) {
    const next = settings.alertThresholds.includes(value)
      ? settings.alertThresholds.filter((t) => t !== value)
      : [...settings.alertThresholds, value].sort((a, b) => a - b)
    onUpdate({ alertThresholds: next.length ? next : [value] })
  }

  return (
    <ScrollView
      style={{ flex: 1, backgroundColor: COLORS.bg }}
      contentContainerStyle={{ padding: 16, paddingBottom: 40, gap: 14 }}
    >
      <Text style={{ color: COLORS.text, fontSize: 22, fontWeight: '800' }}>
        Alerts & Display
      </Text>

      <Card>
        <SectionTitle right={<Pill label="PUSH" color={settings.pushEnabled ? COLORS.accent : COLORS.muted} />}>
          NOTIFICATIONS
        </SectionTitle>
        <ToggleRow
          title="Air quality alerts"
          description="Push notification when indoor AQI crosses a threshold or worsens into a new EPA band."
          value={settings.pushEnabled}
          onValueChange={(v) => void togglePush(v)}
        />
        <Text style={{ color: COLORS.muted, fontSize: 12, fontWeight: '700', marginTop: 8, marginBottom: 8 }}>
          ALERT THRESHOLDS (AQI)
        </Text>
        <View style={{ flexDirection: 'row', gap: 8, flexWrap: 'wrap' }}>
          {THRESHOLD_CHOICES.map((value) => {
            const active = settings.alertThresholds.includes(value)
            return (
              <View key={value} style={{ width: '22%' }}>
                <ActionButton
                  title={String(value)}
                  onPress={() => toggleThreshold(value)}
                  secondary={!active}
                  color="#ff7e00"
                />
              </View>
            )
          })}
        </View>
      </Card>

      <Card>
        <SectionTitle
          right={
            <Pill
              label={settings.liveNotification ? 'ON' : 'OFF'}
              color={settings.liveNotification ? COLORS.accent : COLORS.muted}
            />
          }
        >
          {persistentFeatureName().toUpperCase()}
        </SectionTitle>
        <ToggleRow
          title={persistentFeatureName()}
          description={persistentFeatureDescription()}
          value={settings.liveNotification}
          onValueChange={(v) => void toggleLive(v)}
        />

        {settings.liveNotification ? (
          <View style={{ marginTop: 6 }}>
            <Text style={{ color: COLORS.muted, fontSize: 12, fontWeight: '700', marginBottom: 8 }}>
              UPDATE INTERVAL {Platform.OS === 'android' ? '(NOTIFICATION)' : ''}
            </Text>
            <View style={{ flexDirection: 'row', flexWrap: 'wrap', gap: 8 }}>
              {REFRESH_INTERVAL_OPTIONS.map((option) => {
                const active = settings.liveIntervalMs === option.ms
                return (
                  <View key={option.ms} style={{ width: '47%' }}>
                    <ActionButton
                      title={option.label}
                      onPress={() => onUpdate({ liveIntervalMs: option.ms })}
                      secondary={!active}
                      color={COLORS.accent}
                    />
                  </View>
                )
              })}
            </View>

            <View style={{ marginTop: 10 }}>
              <ToggleRow
                title="Show outdoor AQI"
                value={settings.showOutdoor}
                onValueChange={(v) => onUpdate({ showOutdoor: v })}
              />
              <ToggleRow
                title="Show fan speed & filter"
                value={settings.showFan}
                onValueChange={(v) => onUpdate({ showFan: v })}
              />
              <ToggleRow
                title="Show forecast trend"
                value={settings.showTrend}
                onValueChange={(v) => onUpdate({ showTrend: v })}
              />
              <ToggleRow
                title="Show location name"
                value={settings.showLocation}
                onValueChange={(v) => onUpdate({ showLocation: v })}
              />
            </View>

            {Platform.OS === 'android' ? (
              <Text style={{ color: COLORS.dim, fontSize: 11, marginTop: 6 }}>
                Foreground service: {liveServiceRunning() ? 'running' : 'starting…'} · Swipe-dismiss is disabled while on.
              </Text>
            ) : (
              <Text style={{ color: COLORS.dim, fontSize: 11, marginTop: 6 }}>
                Live Activities appear on the Lock Screen and in the Dynamic Island.
              </Text>
            )}
            <View style={{ marginTop: 10 }}>
              <ActionButton
                title="Refresh notification now"
                onPress={() => {
                  refreshAndroidLiveNotification()
                  onRefreshNow()
                }}
                secondary
              />
            </View>
          </View>
        ) : null}
      </Card>

      <Card>
        <SectionTitle right={<Pill label="HOME SCREEN" color={COLORS.muted} />}>
          WIDGET
        </SectionTitle>
        <ToggleRow
          title="Background widget updates"
          description="Update the Air Quality widget (AQI, PM2.5, outdoor AQI, fan speed, trend, updated time) in the background."
          value={settings.widgetRefresh}
          onValueChange={(v) => onUpdate({ widgetRefresh: v })}
        />
        <Text style={{ color: COLORS.dim, fontSize: 12, lineHeight: 18, marginTop: 6 }}>
          Add it from the home screen: long-press an empty area → Widgets → Air Quality.
          Tapping the widget or persistent notification opens this app.
        </Text>
        <View style={{ marginTop: 12 }}>
          <ActionButton title="Update widget now" onPress={onRefreshNow} secondary />
        </View>
      </Card>

      <Card>
        <SectionTitle>ACCOUNT</SectionTitle>
        <Text style={{ color: COLORS.muted, fontSize: 12, marginBottom: 12 }}>
          Signed in to {session.serverUrl}
        </Text>
        <ActionButton title="Sign out" onPress={onSignOut} color={COLORS.danger} />
      </Card>
    </ScrollView>
  )
}
