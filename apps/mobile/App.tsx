import React, { useState } from 'react';
import { Platform, Pressable, StatusBar, StyleSheet, Text, View } from 'react-native';
import { SafeAreaView } from 'react-native';
import ChatScreen from './src/screens/ChatScreen';
import ExploreScreen from './src/screens/ExploreScreen';
import TodayScreen from './src/screens/TodayScreen';
import TrackScreen from './src/screens/TrackScreen';
import TripsScreen from './src/screens/TripsScreen';
import { color, space } from './src/theme';

const TABS = [
  { key: 'today', label: '今日', icon: '⚡', screen: TodayScreen },
  { key: 'explore', label: '探索', icon: '🧭', screen: ExploreScreen },
  { key: 'track', label: '追蹤', icon: '📈', screen: TrackScreen },
  { key: 'trips', label: '旅程', icon: '🧳', screen: TripsScreen },
  { key: 'chat', label: '助理', icon: '💬', screen: ChatScreen },
] as const;

type TabKey = (typeof TABS)[number]['key'];

export default function App() {
  const [tab, setTab] = useState<TabKey>('today');

  return (
    <View style={{ flex: 1, backgroundColor: color.bg }}>
      <StatusBar barStyle="dark-content" backgroundColor={color.bg} />
      <SafeAreaView style={{ flex: 1 }}>
        {/* 保持各分頁 mount 住：切換不重新載入、聊天輸入不會消失 */}
        {TABS.map(({ key, screen: Screen }) => (
          <View key={key} style={[styles.page, tab !== key && styles.hidden]}>
            <Screen />
          </View>
        ))}
      </SafeAreaView>
      <View style={styles.tabBar}>
        {TABS.map((t) => {
          const active = t.key === tab;
          return (
            <Pressable key={t.key} onPress={() => setTab(t.key)} style={styles.tabBtn} hitSlop={6}>
              <Text style={[styles.tabIcon, !active && { opacity: 0.35 }]}>{t.icon}</Text>
              <Text style={[styles.tabLabel, active && styles.tabLabelActive]}>{t.label}</Text>
            </Pressable>
          );
        })}
      </View>
    </View>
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
    paddingBottom: Platform.OS === 'ios' ? space(7) : space(3),
    paddingHorizontal: space(2),
  },
  tabBtn: { flex: 1, alignItems: 'center', gap: 2 },
  tabIcon: { fontSize: 21 },
  tabLabel: { fontSize: 10.5, fontWeight: '600', color: color.faint },
  tabLabelActive: { color: color.ink, fontWeight: '800' },
});
