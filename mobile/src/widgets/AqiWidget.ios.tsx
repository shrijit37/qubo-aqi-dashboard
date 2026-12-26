import { Text, VStack } from '@expo/ui/swift-ui'
import {
  containerBackground,
  font,
  foregroundStyle,
  frame,
  padding,
} from '@expo/ui/swift-ui/modifiers'
import { createWidget, type WidgetEnvironment } from 'expo-widgets'

import type { WidgetSnapshot } from '../types'

const AqiWidgetBody = (props: WidgetSnapshot, environment: WidgetEnvironment) => {
  'widget';
  const accent = props.fresh ? props.color : '#94A3B8';
  const family = environment.widgetFamily;

  if (family === 'accessoryCircular') {
    return (
      <VStack
        alignment="center"
        spacing={0}
        modifiers={[containerBackground('#101B2E', 'widget')]}>
        <Text modifiers={[font({ weight: 'bold', size: 20 }), foregroundStyle(accent)]}>
          {props.aqi}
        </Text>
        <Text modifiers={[font({ size: 8 }), foregroundStyle('#91A6C2')]}>AQI</Text>
      </VStack>
    );
  }

  if (family === 'accessoryRectangular') {
    return (
      <VStack
        alignment="leading"
        spacing={2}
        modifiers={[containerBackground('#101B2E', 'widget')]}>
        <Text modifiers={[font({ weight: 'bold', size: 14 }), foregroundStyle(accent)]}>
          {'AQI ' + props.aqi + ' · ' + props.category}
        </Text>
        <Text modifiers={[font({ size: 11 }), foregroundStyle('#91A6C2')]}>
          {'PM2.5 ' + props.pm25 + ' µg/m³ · Outdoor ' + props.outdoorAqi}
        </Text>
      </VStack>
    );
  }

  const small = family === 'systemSmall';
  return (
    <VStack
      alignment="leading"
      spacing={4}
      modifiers={[
        containerBackground('#101B2E', 'widget'),
        frame({ maxWidth: Infinity, maxHeight: Infinity }),
        padding({ all: 14 }),
      ]}>
      <Text modifiers={[font({ weight: 'bold', size: 10 }), foregroundStyle('#91A6C2')]}>
        {'INDOOR AQI  ·  ' + (props.fresh ? 'LIVE' : 'CACHED')}
      </Text>
      <Text
        modifiers={[
          font({ weight: 'bold', size: small ? 42 : 36 }),
          foregroundStyle(accent),
        ]}>
        {props.aqi}
      </Text>
      <Text modifiers={[font({ weight: 'semibold', size: 12 }), foregroundStyle('#E8EFFA')]}>
        {props.category}
      </Text>
      <Text modifiers={[font({ size: 11 }), foregroundStyle('#91A6C2')]}>
        {'PM2.5 ' + props.pm25 + ' µg/m³  ·  Outdoor AQI ' + props.outdoorAqi}
      </Text>
      {!small ? (
        <Text modifiers={[font({ size: 11 }), foregroundStyle('#91A6C2')]}>
          {'Fan ' + props.fan + '  ·  ' + props.trend}
        </Text>
      ) : null}
      <Text modifiers={[font({ size: 10 }), foregroundStyle('#91A6C2')]}>
        {props.location + ' · ' + props.updated}
      </Text>
    </VStack>
  );
};

export default createWidget('AqiWidget', AqiWidgetBody, {
  aqi: '—',
  category: 'Waiting for data',
  color: '#94a3b8',
  pm25: '—',
  outdoorAqi: '—',
  fan: '—',
  trend: 'steady',
  updated: '—',
  fresh: false,
  location: 'Indoor',
});
