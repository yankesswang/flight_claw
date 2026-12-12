import { Ionicons } from '@expo/vector-icons';
import * as Haptics from 'expo-haptics';
import React, { useRef } from 'react';
import {
  ActivityIndicator,
  Animated,
  Pressable,
  StyleProp,
  StyleSheet,
  Text,
  View,
  ViewStyle,
} from 'react-native';
import { color, radius, shadow, space, toneFor, type } from '../theme';

function tap(style: Haptics.ImpactFeedbackStyle = Haptics.ImpactFeedbackStyle.Light) {
  Haptics.impactAsync(style).catch(() => {});
}

// ---------- 按下時輕微縮放的觸控回饋（取代單純 opacity 變化）----------
export function PressScale({ children, onPress, style, disabled, haptic = true }: {
  children: React.ReactNode;
  onPress?: () => void;
  style?: StyleProp<ViewStyle>;
  disabled?: boolean;
  haptic?: boolean;
}) {
  const scale = useRef(new Animated.Value(1)).current;
  const animate = (to: number) =>
    Animated.spring(scale, { toValue: to, useNativeDriver: true, speed: 40, bounciness: 0 }).start();
  if (!onPress) return <View style={style}>{children}</View>;
  // 版面樣式（flex/padding/背景）要落在 Pressable 本身才會參與父層 flex 分配；
  // Animated.View 只負責 scale transform，不能背版面樣式，否則像 flex:1 這種會失效。
  return (
    <Pressable
      onPress={() => { if (haptic) tap(); onPress(); }}
      onPressIn={() => animate(0.97)}
      onPressOut={() => animate(1)}
      disabled={disabled}
      style={style}
    >
      <Animated.View style={[{ transform: [{ scale }] }, disabled && { opacity: 0.4 }]}>
        {children}
      </Animated.View>
    </Pressable>
  );
}

// ---------- 卡片 ----------
export function Card({ children, style, onPress }: {
  children: React.ReactNode;
  style?: StyleProp<ViewStyle>;
  onPress?: () => void;
}) {
  const body = <View style={[s.card, style]}>{children}</View>;
  if (!onPress) return body;
  return <PressScale onPress={onPress}>{body}</PressScale>;
}

// ---------- 頁首 ----------
export function PageHead({ eyebrow, title, copy, right }: {
  eyebrow: string; title: string; copy?: string; right?: React.ReactNode;
}) {
  return (
    <View style={s.headWrap}>
      <View style={{ flex: 1 }}>
        <Text style={s.eyebrow}>{eyebrow}</Text>
        <Text style={s.pageTitle}>{title}</Text>
        {copy ? <Text style={s.pageCopy}>{copy}</Text> : null}
      </View>
      {right}
    </View>
  );
}

export function SectionTitle({ children, right }: { children: React.ReactNode; right?: React.ReactNode }) {
  return (
    <View style={s.sectionRow}>
      <View style={s.sectionRowLeft}>
        <View style={s.sectionTick} />
        <Text style={s.sectionTitle}>{children}</Text>
      </View>
      {right}
    </View>
  );
}

// ---------- 訊號徽章 ----------
export function Badge({ signal, label }: { signal?: string | null; label?: string | null }) {
  if (!label) return null;
  const t = toneFor(signal);
  return (
    <View style={[s.badge, { backgroundColor: t.bg }]}>
      <Text style={[s.badgeText, { color: t.fg }]}>{label}</Text>
    </View>
  );
}

// ---------- 小圖示 + 文字（取代 emoji 前綴）----------
export function IconText({ icon, children, color: fg = color.muted, size = 13 }: {
  icon: keyof typeof Ionicons.glyphMap; children: React.ReactNode; color?: string; size?: number;
}) {
  return (
    <View style={{ flexDirection: 'row', alignItems: 'center', gap: 4 }}>
      <Ionicons name={icon} size={size + 2} color={fg} />
      <Text style={{ color: fg, fontSize: size, fontWeight: '600' }}>{children}</Text>
    </View>
  );
}

// ---------- 分段切換 ----------
export function Segmented({ options, value, onChange }: {
  options: { key: string; label: string }[];
  value: string;
  onChange: (k: string) => void;
}) {
  return (
    <View style={s.segWrap}>
      {options.map((o) => {
        const active = o.key === value;
        return (
          <PressScale key={o.key} onPress={() => onChange(o.key)} style={[s.segBtn, active && s.segBtnActive]}>
            <Text style={[s.segText, active && s.segTextActive]}>{o.label}</Text>
          </PressScale>
        );
      })}
    </View>
  );
}

// ---------- 載入 / 空 / 錯誤 ----------
export function Loading({ label = '載入中…' }: { label?: string }) {
  return (
    <View style={s.centerBox}>
      <ActivityIndicator color={color.accent} />
      <Text style={s.centerText}>{label}</Text>
    </View>
  );
}

export function ErrorBox({ message, onRetry }: { message: string; onRetry?: () => void }) {
  return (
    <View style={s.centerBox}>
      <View style={[s.iconCircle, { backgroundColor: color.dangerSoft }]}>
        <Ionicons name="cloud-offline-outline" size={26} color={color.danger} />
      </View>
      <Text style={[s.centerText, { color: color.inkSoft, fontWeight: '700' }]}>連不上 Flight Claw 後端</Text>
      <Text style={s.centerSub}>{message}</Text>
      {onRetry ? (
        <PressScale onPress={onRetry} style={s.retryBtn}>
          <Text style={{ color: '#fff', fontWeight: '700' }}>重試</Text>
        </PressScale>
      ) : null}
    </View>
  );
}

export function Empty({ icon = 'sparkles-outline', title, sub }: {
  icon?: keyof typeof Ionicons.glyphMap; title: string; sub?: string;
}) {
  return (
    <View style={s.centerBox}>
      <View style={[s.iconCircle, { backgroundColor: color.lineSoft }]}>
        <Ionicons name={icon} size={26} color={color.muted} />
      </View>
      <Text style={[s.centerText, { color: color.inkSoft, fontWeight: '700' }]}>{title}</Text>
      {sub ? <Text style={s.centerSub}>{sub}</Text> : null}
    </View>
  );
}

// ---------- 迷你走勢圖（純 View 長條，零依賴）----------
export function Sparkline({ values, height = 42, tint = color.info }: {
  values: number[];
  height?: number;
  tint?: string;
}) {
  if (!values.length) return null;
  const shown = values.slice(-40);
  const min = Math.min(...shown);
  const max = Math.max(...shown);
  const span = max - min || 1;
  const lastIdx = shown.length - 1;
  return (
    <View style={{ flexDirection: 'row', alignItems: 'flex-end', height, gap: 2 }}>
      {shown.map((v, i) => {
        const h = 4 + ((v - min) / span) * (height - 6);
        const isLow = v === min;
        return (
          <View
            key={i}
            style={{
              flex: 1,
              height: h,
              borderTopLeftRadius: 2,
              borderTopRightRadius: 2,
              backgroundColor: i === lastIdx ? tint : isLow ? color.good : color.line,
            }}
          />
        );
      })}
    </View>
  );
}

// ---------- 一列 key-value ----------
export function KV({ k, v, strong }: { k: string; v: string; strong?: boolean }) {
  return (
    <View style={s.kvRow}>
      <Text style={s.kvKey}>{k}</Text>
      <Text style={[s.kvVal, strong && { color: color.ink, fontWeight: '800', fontSize: 14.5 }]}>{v}</Text>
    </View>
  );
}

// ---------- 分隔線 ----------
export function Divider({ inset = 0 }: { inset?: number }) {
  return <View style={{ height: StyleSheet.hairlineWidth, backgroundColor: color.line, marginLeft: inset }} />;
}

const s = StyleSheet.create({
  card: {
    backgroundColor: color.surface,
    borderRadius: radius.card,
    borderWidth: 1,
    borderColor: color.line,
    padding: space(4),
    marginHorizontal: space(4),
    marginBottom: space(3),
    ...shadow.card,
  },
  headWrap: {
    flexDirection: 'row',
    alignItems: 'flex-start',
    paddingHorizontal: space(4),
    paddingTop: space(3),
    paddingBottom: space(3.5),
  },
  eyebrow: {
    color: color.primary,
    ...type.eyebrow,
  },
  pageTitle: {
    color: color.ink,
    ...type.display,
    marginTop: 3,
  },
  pageCopy: { color: color.muted, ...type.caption, marginTop: 6 },
  sectionRow: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
    paddingHorizontal: space(5),
    marginTop: space(3),
    marginBottom: space(2.5),
  },
  sectionRowLeft: { flexDirection: 'row', alignItems: 'center', gap: 7 },
  sectionTick: { width: 3, height: 14, borderRadius: 2, backgroundColor: color.primary },
  sectionTitle: { color: color.ink, ...type.h2 },
  badge: {
    borderRadius: radius.chip,
    paddingHorizontal: 10,
    paddingVertical: 4,
    alignSelf: 'flex-start',
  },
  badgeText: { fontSize: 12, fontWeight: '800' },
  segWrap: {
    flexDirection: 'row',
    backgroundColor: color.lineSoft,
    borderRadius: 12,
    padding: 3,
    marginHorizontal: space(5),
    marginBottom: space(3),
  },
  segBtn: {
    flex: 1,
    paddingVertical: 7,
    borderRadius: 10,
    alignItems: 'center',
  },
  segBtnActive: {
    backgroundColor: color.surface,
    ...shadow.soft,
  },
  segText: { color: color.muted, fontSize: 14, fontWeight: '600' },
  segTextActive: { color: color.ink, fontWeight: '800' },
  centerBox: { alignItems: 'center', paddingVertical: space(12), paddingHorizontal: space(8), gap: 8 },
  iconCircle: { width: 56, height: 56, borderRadius: 28, alignItems: 'center', justifyContent: 'center', marginBottom: 4 },
  centerText: { color: color.muted, fontSize: 15 },
  centerSub: { color: color.faint, fontSize: 13, textAlign: 'center', lineHeight: 19 },
  retryBtn: {
    marginTop: 8,
    backgroundColor: color.accent,
    paddingHorizontal: 22,
    paddingVertical: 10,
    borderRadius: 999,
  },
  kvRow: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    paddingVertical: 8,
    borderBottomWidth: StyleSheet.hairlineWidth,
    borderBottomColor: color.line,
  },
  kvKey: { color: color.muted, fontSize: 13.5 },
  kvVal: { color: color.inkSoft, fontSize: 13.5, fontWeight: '600', fontVariant: ['tabular-nums'] },
});
