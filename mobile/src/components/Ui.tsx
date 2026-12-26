import type { ReactNode } from 'react'
import {
  ActivityIndicator,
  Pressable,
  Switch,
  Text,
  View,
  type StyleProp,
  type ViewStyle,
} from 'react-native'

import { COLORS, RADIUS } from '../theme'

export function Card({
  children,
  style,
  accent,
}: {
  children: ReactNode
  style?: StyleProp<ViewStyle>
  accent?: string
}) {
  return (
    <View
      style={[
        {
          backgroundColor: COLORS.card,
          borderRadius: RADIUS,
          borderWidth: 1,
          borderColor: accent ? `${accent}55` : COLORS.border,
          padding: 16,
        },
        style,
      ]}
    >
      {children}
    </View>
  )
}

export function SectionTitle({ children, right }: { children: ReactNode; right?: ReactNode }) {
  return (
    <View style={{ flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10 }}>
      <Text style={{ color: COLORS.muted, fontSize: 12, fontWeight: '700', letterSpacing: 1 }}>
        {children}
      </Text>
      {right}
    </View>
  )
}

export function Pill({
  label,
  color = COLORS.muted,
}: {
  label: string
  color?: string
}) {
  return (
    <View
      style={{
        backgroundColor: `${color}22`,
        borderColor: `${color}66`,
        borderWidth: 1,
        borderRadius: 999,
        paddingHorizontal: 10,
        paddingVertical: 4,
      }}
    >
      <Text style={{ color, fontSize: 11, fontWeight: '700' }}>{label}</Text>
    </View>
  )
}

export function ToggleRow({
  title,
  description,
  value,
  onValueChange,
  disabled,
}: {
  title: string
  description?: string
  value: boolean
  onValueChange: (v: boolean) => void
  disabled?: boolean
}) {
  return (
    <View style={{ flexDirection: 'row', alignItems: 'center', gap: 12, paddingVertical: 10 }}>
      <View style={{ flex: 1 }}>
        <Text style={{ color: COLORS.text, fontSize: 15, fontWeight: '600' }}>{title}</Text>
        {description ? (
          <Text style={{ color: COLORS.muted, fontSize: 12, marginTop: 4, lineHeight: 17 }}>
            {description}
          </Text>
        ) : null}
      </View>
      <Switch
        value={value}
        onValueChange={onValueChange}
        disabled={disabled}
        trackColor={{ false: COLORS.border, true: `${COLORS.accent}88` }}
        thumbColor={value ? COLORS.accent : COLORS.muted}
      />
    </View>
  )
}

export function ActionButton({
  title,
  onPress,
  color = COLORS.accent,
  disabled,
  loading,
  secondary,
}: {
  title: string
  onPress: () => void
  color?: string
  disabled?: boolean
  loading?: boolean
  secondary?: boolean
}) {
  return (
    <Pressable
      onPress={onPress}
      disabled={disabled || loading}
      style={({ pressed }) => ({
        backgroundColor: secondary ? COLORS.cardAlt : `${color}22`,
        borderColor: secondary ? COLORS.border : `${color}88`,
        borderWidth: 1,
        borderRadius: 12,
        paddingVertical: 13,
        paddingHorizontal: 16,
        alignItems: 'center',
        opacity: disabled ? 0.45 : pressed ? 0.8 : 1,
      })}
    >
      {loading ? (
        <ActivityIndicator color={secondary ? COLORS.text : color} />
      ) : (
        <Text style={{ color: secondary ? COLORS.text : color, fontSize: 14, fontWeight: '700' }}>
          {title}
        </Text>
      )}
    </Pressable>
  )
}
