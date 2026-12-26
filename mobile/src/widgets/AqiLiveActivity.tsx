import { Text, VStack } from '@expo/ui/swift-ui'
import { font, foregroundStyle, padding } from '@expo/ui/swift-ui/modifiers'
import { createLiveActivity, type LiveActivityEnvironment } from 'expo-widgets'

import type { WidgetSnapshot } from '../types'

/**
 * iOS equivalent of the Android persistent notification: a live AQI banner on
 * the Lock Screen and in the Dynamic Island. iOS does not allow an always-on
 * notification-bar entry, so Live Activities are the closest supported surface.
 */
const AqiLiveActivityBody = (props: WidgetSnapshot, environment: LiveActivityEnvironment) => {
  'widget';
  const accent = props.fresh ? props.color : '#94A3B8';
  return {
    banner: (
      <VStack
        alignment="leading"
        spacing={3}
        modifiers={[padding({ all: 12 })]}>
        <Text modifiers={[font({ weight: 'bold', size: 12 }), foregroundStyle('#91A6C2')]}>
          {'INDOOR AQI  ·  ' + (props.fresh ? 'LIVE' : 'CACHED')}
        </Text>
        <Text modifiers={[font({ weight: 'bold', size: 32 }), foregroundStyle(accent)]}>
          {props.aqi + '  ' + props.category}
        </Text>
        <Text modifiers={[font({ size: 12 }), foregroundStyle('#E8EFFA')]}>
          {'PM2.5 ' + props.pm25 + ' µg/m³  ·  Outdoor AQI ' + props.outdoorAqi}
        </Text>
        <Text modifiers={[font({ size: 11 }), foregroundStyle('#91A6C2')]}>
          {'Fan ' + props.fan + '  ·  Updated ' + props.updated}
        </Text>
      </VStack>
    ),
    compactLeading: (
      <Text modifiers={[font({ weight: 'bold', size: 11 }), foregroundStyle(accent)]}>AQI</Text>
    ),
    compactTrailing: (
      <Text modifiers={[font({ weight: 'bold', size: 13 }), foregroundStyle(accent)]}>
        {props.aqi}
      </Text>
    ),
    minimal: (
      <Text modifiers={[font({ weight: 'bold', size: 12 }), foregroundStyle(accent)]}>
        {props.aqi}
      </Text>
    ),
    expandedLeading: (
      <VStack alignment="leading" spacing={2} modifiers={[padding({ leading: 8 })]}>
        <Text modifiers={[font({ weight: 'bold', size: 11 }), foregroundStyle('#91A6C2')]}>
          AQI
        </Text>
        <Text modifiers={[font({ weight: 'bold', size: 26 }), foregroundStyle(accent)]}>
          {props.aqi}
        </Text>
      </VStack>
    ),
    expandedTrailing: (
      <VStack alignment="trailing" spacing={2} modifiers={[padding({ trailing: 8 })]}>
        <Text modifiers={[font({ weight: 'semibold', size: 11 }), foregroundStyle('#E8EFFA')]}>
          {props.category}
        </Text>
        <Text modifiers={[font({ size: 11 }), foregroundStyle('#91A6C2')]}>
          {'PM2.5 ' + props.pm25}
        </Text>
      </VStack>
    ),
    expandedBottom: (
      <Text modifiers={[font({ size: 11 }), foregroundStyle('#91A6C2')]}>
        {'Outdoor ' + props.outdoorAqi + '  ·  Fan ' + props.fan + '  ·  ' + props.updated}
      </Text>
    ),
  };
};

export default createLiveActivity('AqiLiveActivity', AqiLiveActivityBody);
