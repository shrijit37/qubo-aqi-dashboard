import { Text, View } from 'react-native'

import { ageLabel, trendLabel } from '../lib/aqi'
import { COLORS } from '../theme'
import type { Snapshot } from '../types'
import { Card, Pill } from './Ui'

export function AqiHero({ snapshot }: { snapshot: Snapshot | null }) {
  const color = snapshot?.fresh ? snapshot.color || COLORS.muted : COLORS.muted
  const aqi = snapshot?.aqi == null ? '—' : String(snapshot.aqi)
  const pm25 = snapshot?.pm25 == null ? '—' : (snapshot.pm25 < 10 ? snapshot.pm25.toFixed(1) : String(Math.round(snapshot.pm25)))

  return (
    <Card accent={color} style={{ alignItems: 'center', paddingVertical: 26 }}>
      <View style={{ flexDirection: 'row', gap: 8, marginBottom: 12 }}>
        <Pill label="INDOOR" color={COLORS.muted} />
        <Pill
          label={snapshot?.fresh ? 'LIVE' : 'CACHED · NOT LIVE'}
          color={snapshot?.fresh ? COLORS.accent : '#ffb020'}
        />
      </View>

      <Text style={{ color: COLORS.muted, fontSize: 13, fontWeight: '700', letterSpacing: 2 }}>
        AIR QUALITY INDEX
      </Text>
      <Text style={{ color, fontSize: 84, fontWeight: '800', lineHeight: 96, marginTop: 2 }}>
        {aqi}
      </Text>
      <Text style={{ color: COLORS.text, fontSize: 19, fontWeight: '700', marginTop: 2 }}>
        {snapshot?.category || 'Waiting for data'}
      </Text>
      <Text style={{ color: COLORS.muted, fontSize: 14, marginTop: 8 }}>
        PM2.5 {pm25} µg/m³
      </Text>

      <View
        style={{
          marginTop: 16,
          paddingTop: 14,
          borderTopWidth: 1,
          borderTopColor: COLORS.border,
          width: '100%',
          alignItems: 'center',
        }}
      >
        <Text style={{ color: COLORS.text, fontSize: 13, textAlign: 'center' }}>
          {snapshot ? trendLabel(snapshot) : 'Connecting to the purifier feed…'}
        </Text>
        <Text style={{ color: COLORS.muted, fontSize: 12, marginTop: 6, textAlign: 'center', lineHeight: 18 }}>
          {snapshot?.note || ''}
        </Text>
        {snapshot?.updated_at ? (
          <Text style={{ color: COLORS.dim, fontSize: 11, marginTop: 8 }}>
            Updated {new Date(snapshot.updated_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}
            {snapshot.fresh ? '' : ` · ${ageLabel(snapshot.age_seconds)}`}
          </Text>
        ) : null}
      </View>
    </Card>
  )
}
