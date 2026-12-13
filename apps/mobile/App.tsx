import { Ionicons } from '@expo/vector-icons';
import * as Haptics from 'expo-haptics';
import React, { useEffect, useState } from 'react';
import { AppState, Pressable, StatusBar, StyleSheet, Text, View } from 'react-native';
import { SafeAreaProvider, SafeAreaView, useSafeAreaInsets } from 'react-native-safe-area-context';
import { hydrateServerUrl, syncOfflineQueue } from './src/api';
import ChatScreen from './src/screens/ChatScreen';
import TodayScreen from './src/screens/TodayScreen';
import TrackScreen from './src/screens/TrackScreen';
import TripsScreen from './src/screens/TripsScreen';
import { color, space } from './src/theme';

// 與 Web 雙世界＋追蹤＋助理對齊：提案（出發前） / 旅程（下單後） / 追蹤 / 助理
const TABS = [
  { key: 'today', label: '提案', icon: 'flash', screen: TodayScreen },
  { key: 'trips', label: '旅程', icon: 'briefcase', screen: TripsScreen },
  { key: 'track', label: '追蹤', icon: 'notifications', screen: TrackScreen },
  { key: 'chat', label: '助理', icon: 'sparkles', screen: ChatScreen },
] as const;

type TabKey = (typeof TABS)[number]['key'];

function Shell() {
  const [tab, setTab] = useState<TabKey>('today');
  const insets = useSafeAreaInsets();

  useEffect(() => {
    let active = true;
    hydrateServerUrl()
      .then(() => {
        if (active) return syncOfflineQueue();
      })
      .catch(() => {});

    const sub = AppState.addEventListener('change', (nextState) => {
      if (nextState === 'active') {
        hydrateServerUrl()
          .then(() => syncOfflineQueue())
          .catch(() => {});
      }
    });
    return () => {
      active = false;
      sub.remove();
    };
  }, []);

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
                  color={active ? color.primary : color.muted}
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
  iconWrap: { width: 42, height: 28, alignItems: 'center', justifyContent: 'center', borderRadius: 9 },
  iconWrapActive: { backgroundColor: color.primarySoft },
  tabLabel: { fontSize: 10.5, fontWeight: '600', color: color.muted },
  tabLabelActive: { color: color.primary, fontWeight: '700' },
});
