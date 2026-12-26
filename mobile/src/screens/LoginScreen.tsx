import { useState } from 'react'
import { KeyboardAvoidingView, Platform, ScrollView, Text, TextInput, View } from 'react-native'
import { StatusBar } from 'expo-status-bar'

import { ApiError, mobileLogin } from '../lib/api'
import { saveSession, type Session } from '../lib/storage'
import { COLORS, RADIUS } from '../theme'
import { ActionButton } from '../components/Ui'
import { DEFAULT_API_BASE_URL } from '../config'

export function LoginScreen({ onSignedIn }: { onSignedIn: (session: Session) => void }) {
  const [serverUrl, setServerUrl] = useState(DEFAULT_API_BASE_URL)
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function submit() {
    setBusy(true)
    setError(null)
    const session: Session = { token: '', serverUrl: serverUrl.trim().replace(/\/+$/, '') || DEFAULT_API_BASE_URL }
    try {
      const result = await mobileLogin(session.serverUrl, username.trim(), password)
      if (!result.token) {
        setError('This server has authentication disabled; check the server URL.')
        return
      }
      const next = { token: result.token, serverUrl: session.serverUrl }
      await saveSession(next)
      onSignedIn(next)
    } catch (err) {
      if (err instanceof ApiError && err.status === 401 && err.code === 'invalid_credentials') {
        setError('Incorrect username or password.')
      } else if (err instanceof ApiError && err.status === 401) {
        setError(
          'Server rejected the sign-in request. This dashboard does not support the mobile app API yet, or its URL is wrong.',
        )
      } else if (err instanceof ApiError && err.status === 403) {
        setError(
          'This server URL is not allowed. Ask the admin to add it to AQI_ALLOWED_ORIGINS.',
        )
      } else if (err instanceof ApiError && err.status === 429) {
        setError('Too many attempts — try again in a few minutes.')
      } else {
        setError(err instanceof Error ? err.message : 'Could not reach the AQI server')
      }
    } finally {
      setBusy(false)
    }
  }

  return (
    <KeyboardAvoidingView
      style={{ flex: 1, backgroundColor: COLORS.bg }}
      behavior={Platform.OS === 'ios' ? 'padding' : undefined}
    >
      <StatusBar style="light" />
      <ScrollView contentContainerStyle={{ flexGrow: 1, justifyContent: 'center', padding: 24 }}>
        <View style={{ alignItems: 'center', marginBottom: 32 }}>
          <View
            style={{
              width: 84,
              height: 84,
              borderRadius: 42,
              backgroundColor: '#00e40022',
              borderWidth: 2,
              borderColor: '#00e40088',
              alignItems: 'center',
              justifyContent: 'center',
            }}
          >
            <Text style={{ color: '#00e400', fontSize: 26, fontWeight: '800' }}>AQI</Text>
          </View>
          <Text style={{ color: COLORS.text, fontSize: 28, fontWeight: '800', marginTop: 18 }}>
            Qubo AQI
          </Text>
          <Text style={{ color: COLORS.muted, fontSize: 14, marginTop: 6, textAlign: 'center' }}>
            Live indoor air quality, alerts, notification and widget
          </Text>
        </View>

        <Text style={{ color: COLORS.muted, fontSize: 12, fontWeight: '700', marginBottom: 6 }}>
          DASHBOARD URL
        </Text>
        <TextInput
          value={serverUrl}
          onChangeText={setServerUrl}
          autoCapitalize="none"
          autoCorrect={false}
          keyboardType="url"
          style={inputStyle}
          placeholder="https://aqi.shrijit.tech"
          placeholderTextColor={COLORS.dim}
        />

        <Text style={{ color: COLORS.muted, fontSize: 12, fontWeight: '700', marginTop: 16, marginBottom: 6 }}>
          USERNAME
        </Text>
        <TextInput
          value={username}
          onChangeText={setUsername}
          autoCapitalize="none"
          autoCorrect={false}
          style={inputStyle}
          placeholder="Username"
          placeholderTextColor={COLORS.dim}
        />

        <Text style={{ color: COLORS.muted, fontSize: 12, fontWeight: '700', marginTop: 16, marginBottom: 6 }}>
          PASSWORD
        </Text>
        <TextInput
          value={password}
          onChangeText={setPassword}
          secureTextEntry
          style={inputStyle}
          placeholder="Password"
          placeholderTextColor={COLORS.dim}
          onSubmitEditing={() => void submit()}
        />

        {error ? (
          <Text style={{ color: COLORS.danger, fontSize: 13, marginTop: 14 }}>{error}</Text>
        ) : null}

        <View style={{ marginTop: 24 }}>
          <ActionButton title="Sign in" onPress={() => void submit()} loading={busy} />
        </View>

        <Text style={{ color: COLORS.dim, fontSize: 11, marginTop: 18, lineHeight: 16 }}>
          The server must list this URL in AQI_ALLOWED_ORIGINS so native sign-in
          passes its same-origin check.
        </Text>
      </ScrollView>
    </KeyboardAvoidingView>
  )
}

const inputStyle = {
  backgroundColor: COLORS.card,
  borderColor: COLORS.border,
  borderWidth: 1,
  borderRadius: RADIUS,
  color: COLORS.text,
  paddingHorizontal: 14,
  paddingVertical: 13,
  fontSize: 15,
}
