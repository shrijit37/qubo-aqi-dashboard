import { Text, View } from 'react-native'

import { fmtNum, timeLabel } from '../lib/aqi'
import { COLORS } from '../theme'
import type { HistoryRow, Snapshot } from '../types'
import { Card, SectionTitle } from './Ui'

function Stat({ label, value, sub, color }: { label: string; value: string; sub?: string; color?: string }) {
  return (
    <View style={{ flex: 1, minWidth: '44%' }}>
      <Text style={{ color: COLORS.muted, fontSize: 11, fontWeight: '700', letterSpacing: 0.6 }}>
        {label}
      </Text>
      <Text style={{ color: color || COLORS.text, fontSize: 24, fontWeight: '700', marginTop: 4 }}>
        {value}
      </Text>
      {sub ? <Text style={{ color: COLORS.dim, fontSize: 11, marginTop: 2 }}>{sub}</Text> : null}
    </View>
  )
}

function Sparkline({ rows }: { rows: HistoryRow[] }) {
  const points = rows.slice(-60).map((r) => r.avg_pm25 ?? r.pm25)
  if (!points.length) return null
  const max = Math.max(...points, 20)
  return (
    <View style={{ flexDirection: 'row', alignItems: 'flex-end', gap: 2, height: 46, marginTop: 12 }}>
      {points.map((value, i) => (
        <View
          key={`${i}-${value}`}
          style={{
            flex: 1,
            height: Math.max(3, (value / max) * 46),
            backgroundColor: value > 35 ? '#ff7e00' : '#00e400',
            opacity: 0.35 + 0.65 * (i / points.length),
            borderRadius: 2,
          }}
        />
      ))}
    </View>
  )
}

export function Metrics({ snapshot, history }: { snapshot: Snapshot | null; history: HistoryRow[] }) {
  const outdoorColor = snapshot?.outdoor_aqi == null ? COLORS.text : snapshot.outdoor_aqi > 100 ? '#ff7e00' : '#00e400'

  return (
    <Card>
      <SectionTitle
        right={
          <Text style={{ color: COLORS.dim, fontSize: 11 }}>
            {history.length ? `Last ${timeLabel(new Date(history[history.length - 1].minute * 1000).toISOString())}` : ''}
          </Text>
        }
      >
        READINGS
      </SectionTitle>
      <View style={{ flexDirection: 'row', flexWrap: 'wrap', rowGap: 16, columnGap: 8 }}>
        <Stat
          label="OUTDOOR AQI"
          value={fmtNum(snapshot?.outdoor_aqi)}
          color={snapshot?.fresh ? outdoorColor : COLORS.muted}
          sub={snapshot?.location_name || undefined}
        />
        <Stat label="OUTDOOR PM2.5" value={fmtNum(snapshot?.outdoor_pm25)} sub="µg/m³" />
        <Stat label="INDOOR 24H AVG" value={fmtNum(snapshot?.avg_pm25_24h)} sub="µg/m³" />
        <Stat
          label="FAN"
          value={snapshot?.fan_speed == null ? '—' : `${snapshot.fan_speed}`}
          sub={`${snapshot?.mode || '—'}${snapshot?.is_on === false ? ' · off' : ''}`}
        />
        <Stat label="FILTER LIFE" value={snapshot?.filter_life == null ? '—' : `${snapshot.filter_life}%`} />
        <Stat label="TREND" value={snapshot?.direction || '—'} sub={snapshot?.target_aqi != null ? `target AQI ${snapshot.target_aqi}` : undefined} />
      </View>
      <Sparkline rows={history} />
      <Text style={{ color: COLORS.dim, fontSize: 11, marginTop: 6 }}>
        Indoor PM2.5 · last 60 minutes
      </Text>
    </Card>
  )
}
