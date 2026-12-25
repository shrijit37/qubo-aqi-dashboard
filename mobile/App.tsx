import { useEffect, useRef, useState } from 'react'
import { Pressable, SafeAreaView, StyleSheet, Text, View } from 'react-native'
import { StatusBar } from 'expo-status-bar'

import { DashboardScreen } from './src/screens/DashboardScreen'
import { LoginScreen } from './src/screens/LoginScreen'
import { SettingsScreen } from './src/screens/SettingsScreen'
import { useAqiData } from './src/hooks/useAqi'
import { useSettings } from './src/hooks/useSettings'
import { clearSession, loadSession, type Session } from './src/lib/storage'
import { stopAllLiveSurfaces } from './src/lib/live'
import { syncBackgroundTask } from './src/lib/background'
import { COLORS } from './src/theme'
import type { Snapshot } from './src/types'

type Tab = 'dashboard' | 'settings'

export default function App() {
  const [session, setSession] = useState<Session | null>(null)
  const [booting, setBooting] = useState(true)

  useEffect(() => {
    let active = true
    loadSession().then((stored) => {
      if (!active) return
      setSession(stored)
      setBooting(false)
    })
    return () => {
      active = false
    }
  }, [])

  if (booting) {
    return (
      <View style={styles.boot}>
        <Text style={{ color: COLORS.accent, fontSize: 16, fontWeight: '700' }}>Qubo AQI</Text>
      </View>
    )
  }
  if (!session) {
    return <LoginScreen onSignedIn={setSession} />
  }
  return <MainApp session={session} onSignedOut={() => setSession(null)} />
}

function MainApp({ session, onSignedOut }: { session: Session; onSignedOut: () => void }) {
  const [tab, setTab] = useState<Tab>('dashboard')
  const snapshotRef = useRef<Snapshot | null>(null)
  const { settings, update, ready } = useSettings(session, snapshotRef)
  const { snapshot, history, refreshing, error, sessionExpired, refresh, signOut } = useAqiData(session, settings)
  snapshotRef.current = snapshot

  useEffect(() => {
    if (sessionExpired) {
      stopAllLiveSurfaces()
      void syncBackgroundTask(false)
      void clearSession().finally(onSignedOut)
    }
  }, [sessionExpired, onSignedOut])

  if (!ready) {
    return (
      <View style={styles.boot}>
        <Text style={{ color: COLORS.muted }}>Loading settings…</Text>
      </View>
    )
  }

  return (
    <SafeAreaView style={styles.root}>
      <StatusBar style="light" />
      {tab === 'dashboard' ? (
        <DashboardScreen
          session={session}
          snapshot={snapshot}
          history={history}
          refreshing={refreshing}
          error={error}
          onRefresh={() => void refresh()}
        />
      ) : (
        <SettingsScreen
          session={session}
          settings={settings}
          onUpdate={update}
          onRefreshNow={() => void refresh()}
          onSignOut={() => void signOut()}
        />
      )}

      <View style={styles.tabBar}>
        <TabButton label="Dashboard" active={tab === 'dashboard'} onPress={() => setTab('dashboard')} />
        <TabButton label="Alerts & Display" active={tab === 'settings'} onPress={() => setTab('settings')} />
      </View>
    </SafeAreaView>
  )
}

function TabButton({ label, active, onPress }: { label: string; active: boolean; onPress: () => void }) {
  return (
    <Pressable
      onPress={onPress}
      style={[styles.tab, active && { borderTopColor: COLORS.accent }]}
    >
      <Text style={{ color: active ? COLORS.accent : COLORS.muted, fontSize: 13, fontWeight: '700' }}>
        {label}
      </Text>
    </Pressable>
  )
}

const styles = StyleSheet.create({
  root: { flex: 1, backgroundColor: COLORS.bg },
  boot: { flex: 1, backgroundColor: COLORS.bg, alignItems: 'center', justifyContent: 'center' },
  tabBar: {
    flexDirection: 'row',
    borderTopWidth: 1,
    borderTopColor: COLORS.border,
    backgroundColor: COLORS.card,
  },
  tab: {
    flex: 1,
    alignItems: 'center',
    paddingVertical: 14,
    borderTopWidth: 2,
    borderTopColor: 'transparent',
  },
})
