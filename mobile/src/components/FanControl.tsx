import { useState } from 'react'
import { Pressable, Text, View } from 'react-native'

import { setControlMode, setFanSpeed } from '../lib/api'
import type { Session } from '../lib/storage'
import { COLORS } from '../theme'
import type { Snapshot } from '../types'
import { Card, SectionTitle } from './Ui'

export function FanControl({
  session,
  snapshot,
  onChanged,
}: {
  session: Session
  snapshot: Snapshot | null
  onChanged: () => void
}) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const enabled = Boolean(
    snapshot?.control_enabled && snapshot.fresh && snapshot.mqtt === 'connected',
  )
  const disabledReason = !snapshot?.control_enabled
    ? 'Fan control is disabled on the server (AQI_CONTROL_ENABLED=0).'
    : !snapshot.fresh || snapshot.mqtt !== 'connected'
      ? 'Held while the feed is stale or MQTT is offline.'
      : null

  async function run(action: () => Promise<unknown>) {
    setBusy(true)
    setError(null)
    try {
      await action()
      onChanged()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Command rejected')
    } finally {
      setBusy(false)
    }
  }

  return (
    <Card>
      <SectionTitle
        right={
          <Text style={{ color: snapshot?.control_mode === 'auto' ? COLORS.accent : COLORS.muted, fontSize: 11, fontWeight: '700' }}>
            {snapshot?.control_mode === 'auto' ? 'AUTO' : 'MANUAL'}
          </Text>
        }
      >
        FAN CONTROL
      </SectionTitle>

      <View style={{ flexDirection: 'row', gap: 8 }}>
        {[1, 2, 3].map((speed) => {
          const active = snapshot?.fan_speed === speed
          return (
            <Pressable
              key={speed}
              disabled={!enabled || busy}
              onPress={() => void run(() => setFanSpeed(session, speed))}
              style={{
                flex: 1,
                paddingVertical: 12,
                borderRadius: 12,
                borderWidth: 1,
                borderColor: active ? COLORS.accent : COLORS.border,
                backgroundColor: active ? `${COLORS.accent}22` : COLORS.cardAlt,
                opacity: enabled ? 1 : 0.45,
                alignItems: 'center',
              }}
            >
              <Text style={{ color: active ? COLORS.accent : COLORS.text, fontSize: 18, fontWeight: '700' }}>
                {speed}
              </Text>
            </Pressable>
          )
        })}
      </View>

      <View style={{ flexDirection: 'row', gap: 8, marginTop: 10 }}>
        {(['manual', 'auto'] as const).map((mode) => {
          const active = (snapshot?.control_mode || 'manual') === mode
          return (
            <Pressable
              key={mode}
              disabled={!enabled || busy}
              onPress={() => void run(() => setControlMode(session, mode))}
              style={{
                flex: 1,
                paddingVertical: 10,
                borderRadius: 12,
                borderWidth: 1,
                borderColor: active ? COLORS.accent : COLORS.border,
                backgroundColor: active ? `${COLORS.accent}18` : COLORS.cardAlt,
                opacity: enabled ? 1 : 0.45,
                alignItems: 'center',
              }}
            >
              <Text style={{ color: active ? COLORS.accent : COLORS.text, fontSize: 13, fontWeight: '700' }}>
                {mode === 'auto' ? 'Auto mode' : 'Manual mode'}
              </Text>
            </Pressable>
          )
        })}
      </View>

      {disabledReason ? (
        <Text style={{ color: COLORS.dim, fontSize: 12, marginTop: 10 }}>{disabledReason}</Text>
      ) : null}
      {error ? <Text style={{ color: COLORS.danger, fontSize: 12, marginTop: 10 }}>{error}</Text> : null}
    </Card>
  )
}
