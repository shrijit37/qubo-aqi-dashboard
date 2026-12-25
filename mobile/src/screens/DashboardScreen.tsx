import { RefreshControl, ScrollView, Text, View } from 'react-native'

import { AqiHero } from '../components/AqiHero'
import { FanControl } from '../components/FanControl'
import { Metrics } from '../components/Metrics'
import { ActionButton } from '../components/Ui'
import { COLORS } from '../theme'
import type { Session } from '../lib/storage'
import type { HistoryRow, Snapshot } from '../types'

export function DashboardScreen({
  session,
  snapshot,
  history,
  refreshing,
  error,
  onRefresh,
}: {
  session: Session
  snapshot: Snapshot | null
  history: HistoryRow[]
  refreshing: boolean
  error: string | null
  onRefresh: () => void
}) {
  return (
    <ScrollView
      style={{ flex: 1, backgroundColor: COLORS.bg }}
      contentContainerStyle={{ padding: 16, paddingBottom: 40, gap: 14 }}
      refreshControl={
        <RefreshControl
          refreshing={refreshing}
          onRefresh={onRefresh}
          tintColor={COLORS.accent}
        />
      }
    >
      <View style={{ flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center' }}>
        <View>
          <Text style={{ color: COLORS.text, fontSize: 22, fontWeight: '800' }}>Dashboard</Text>
          <Text style={{ color: COLORS.muted, fontSize: 12, marginTop: 2 }}>
            {snapshot?.location_name || 'Qubo air purifier'}
          </Text>
        </View>
        <View style={{ width: 110 }}>
          <ActionButton title="Refresh" onPress={onRefresh} loading={refreshing} secondary />
        </View>
      </View>

      {error ? (
        <Text style={{ color: '#ffb020', fontSize: 12 }}>
          {error} — showing the last cached reading if available.
        </Text>
      ) : null}

      <AqiHero snapshot={snapshot} />
      <Metrics snapshot={snapshot} history={history} />
      <FanControl session={session} snapshot={snapshot} onChanged={onRefresh} />
    </ScrollView>
  )
}
