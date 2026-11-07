import { Ionicons } from '@expo/vector-icons';
import * as Haptics from 'expo-haptics';
import React, { useState } from 'react';
import { Pressable, StatusBar, StyleSheet, Text, View } from 'react-native';
import { SafeAreaProvider, SafeAreaView, useSafeAreaInsets } from 'react-native-safe-area-context';
import ChatScreen from './src/screens/ChatScreen';
import ExploreScreen from './src/screens/ExploreScreen';
import TodayScreen from './src/screens/TodayScreen';
import TrackScreen from './src/screens/TrackScreen';
import TripsScreen from './src/screens/TripsScreen';
import { color, space } from './src/theme';

const TABS = [
  { key: 'today', label: '今日', icon: 'flash', screen: TodayScreen },
  { key: 'explore', label: '探索', icon: 'compass', screen: ExploreScreen },
  { key: 'track', label: '追蹤', icon: 'trending-up', screen: TrackScreen },
  { key: 'trips', label: '旅程', icon: 'briefcase', screen: TripsScreen },
  { key: 'chat', label: '助理', icon: 'sparkles', screen: ChatScreen },
] as const;

type TabKey = (typeof TABS)[number]['key'];

function Shell() {
  const [tab, setTab] = useState<TabKey>('today');
  const insets = useSafeAreaInsets();

  return (
    <View style={{ flex: 1, backgroundColor: color.bg }}>
      <StatusBar barStyle="dark-content" backgroundColor={color.bg} />
      <SafeAreaView style={{ flex: 1 }} edges={['top', 'left', 'right']}>
        {/* 保持各分頁 mount 住：切換不重新載入、聊天輸入不會消失 */}
        {TABS.map(({ key, screen: Screen }) => (
          <View key={key} style={[styles.page, tab !== key && styles.hidden]}>
            <Screen />
          </View>
        ))}
      </SafeAreaView>
      <View style={[styles.tabBar, { paddingBottom: Math.max(insets.bottom, space(3)) }]}>
        {TABS.map((t) => {
          const active = t.key === tab;
          return (
            <Pressable
              key={t.key}
              onPress={() => { Haptics.selectionAsync().catch(() => {}); setTab(t.key); }}
              style={styles.tabBtn}
              hitSlop={6}
            >
              <View style={[styles.iconWrap, active && styles.iconWrapActive]}>
                <Ionicons
                  name={active ? (t.icon as any) : (`${t.icon}-outline` as any)}
                  size={21}
                  color={active ? color.accent : color.faint}
                />
              </View>
              <Text style={[styles.tabLabel, active && styles.tabLabelActive]}>{t.label}</Text>
            </Pressable>
          );
        })}
      </View>
    </View>
  );
}

export default function App() {
  return (
    <SafeAreaProvider>
      <Shell />
    </SafeAreaProvider>
  );
}

const styles = StyleSheet.create({
  page: { flex: 1 },
  hidden: { display: 'none' },
  tabBar: {
    flexDirection: 'row',
    backgroundColor: color.surface,
    borderTopWidth: StyleSheet.hairlineWidth,
    borderTopColor: color.line,
    paddingTop: space(2),
    paddingHorizontal: space(2),
  },
  tabBtn: { flex: 1, alignItems: 'center', gap: 3 },
  iconWrap: { width: 34, height: 26, alignItems: 'center', justifyContent: 'center', borderRadius: 10 },
  iconWrapActive: { backgroundColor: color.accentSoft },
  tabLabel: { fontSize: 10.5, fontWeight: '600', color: color.faint },
  tabLabelActive: { color: color.ink, fontWeight: '800' },
});
