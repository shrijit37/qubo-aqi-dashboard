import { Column, Text } from '@expo/ui/jetpack-compose'
import {
  background,
  cornerRadius,
  fillMaxHeight,
  fillMaxWidth,
  paddingAll,
} from '@expo/ui/jetpack-compose/modifiers'
import { createWidget, type WidgetEnvironment } from 'expo-widgets'

import type { WidgetSnapshot } from '../types'

const AqiWidgetBody = (props: WidgetSnapshot, environment: WidgetEnvironment) => {
  'widget';
  const dark = environment.colorScheme !== 'light';
  const bg = dark ? '#101B2E' : '#FFFFFF';
  const ink = dark ? '#E8EFFA' : '#122036';
  const muted = dark ? '#91A6C2' : '#52657D';
  const accent = props.fresh ? props.color : '#94A3B8';

  return (
    <Column
      modifiers={[
        fillMaxWidth(),
        fillMaxHeight(),
        background(bg),
        cornerRadius(16),
        paddingAll(14),
      ]}>
      <Text color={muted} style={{ fontSize: 11, fontWeight: 'bold' }}>
        {'INDOOR AQI  ·  ' + (props.fresh ? 'LIVE' : 'CACHED')}
      </Text>
      <Text color={accent} style={{ fontSize: 44, fontWeight: 'bold' }}>
        {props.aqi}
      </Text>
      <Text color={ink} style={{ fontSize: 13, fontWeight: 'bold' }}>
        {props.category}
      </Text>
      <Text color={muted} style={{ fontSize: 12 }}>
        {'PM2.5 ' + props.pm25 + ' µg/m³  ·  Outdoor AQI ' + props.outdoorAqi}
      </Text>
      <Text color={muted} style={{ fontSize: 11 }}>
        {'Fan ' + props.fan + '  ·  ' + props.trend}
      </Text>
      <Text color={muted} style={{ fontSize: 10 }}>
        {props.location + '  ·  Updated ' + props.updated}
      </Text>
    </Column>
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
