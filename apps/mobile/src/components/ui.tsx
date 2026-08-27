import React from 'react';
import {
  ActivityIndicator,
  Pressable,
  StyleSheet,
  Text,
  View,
  ViewStyle,
} from 'react-native';
import { color, radius, space, toneFor } from '../theme';

// ---------- 卡片 ----------
export function Card({ children, style, onPress }: {
  children: React.ReactNode;
  style?: ViewStyle | ViewStyle[];
  onPress?: () => void;
}) {
  const body = <View style={[s.card, style as ViewStyle]}>{children}</View>;
  if (!onPress) return body;
  return (
    <Pressable onPress={onPress} style={({ pressed }) => (pressed ? { opacity: 0.72 } : null)}>
      {body}
    </Pressable>
  );
}

// ---------- 頁首 ----------
export function PageHead({ eyebrow, title, copy }: { eyebrow: string; title: string; copy?: string }) {
  return (
    <View style={{ paddingHorizontal: space(5), paddingTop: space(3), paddingBottom: space(4) }}>
      <Text style={s.eyebrow}>{eyebrow}</Text>
      <Text style={s.pageTitle}>{title}</Text>
      {copy ? <Text style={s.pageCopy}>{copy}</Text> : null}
    </View>
  );
}

export function SectionTitle({ children, right }: { children: React.ReactNode; right?: React.ReactNode }) {
  return (
    <View style={s.sectionRow}>
      <Text style={s.sectionTitle}>{children}</Text>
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
          <Pressable
            key={o.key}
            onPress={() => onChange(o.key)}
            style={[s.segBtn, active && s.segBtnActive]}
          >
            <Text style={[s.segText, active && s.segTextActive]}>{o.label}</Text>
          </Pressable>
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
      <Text style={{ fontSize: 32 }}>🛰️</Text>
      <Text style={[s.centerText, { color: color.inkSoft, fontWeight: '600' }]}>連不上 Flight Claw 後端</Text>
      <Text style={s.centerSub}>{message}</Text>
      {onRetry ? (
        <Pressable onPress={onRetry} style={s.retryBtn}>
          <Text style={{ color: '#fff', fontWeight: '700' }}>重試</Text>
        </Pressable>
      ) : null}
    </View>
  );
}

export function Empty({ emoji = '🪶', title, sub }: { emoji?: string; title: string; sub?: string }) {
  return (
    <View style={s.centerBox}>
      <Text style={{ fontSize: 32 }}>{emoji}</Text>
      <Text style={[s.centerText, { color: color.inkSoft, fontWeight: '600' }]}>{title}</Text>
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
              borderRadius: 2,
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
      <Text style={[s.kvVal, strong && { color: color.ink, fontWeight: '700' }]}>{v}</Text>
    </View>
  );
}

const s = StyleSheet.create({
  card: {
    backgroundColor: color.surface,
    borderRadius: radius.card,
    borderWidth: StyleSheet.hairlineWidth,
    borderColor: color.line,
    padding: space(4),
    marginHorizontal: space(5),
    marginBottom: space(3),
    shadowColor: '#1A2432',
    shadowOpacity: 0.05,
    shadowRadius: 12,
    shadowOffset: { width: 0, height: 4 },
    elevation: 2,
  },
  eyebrow: {
    color: color.accent,
    fontSize: 12,
    fontWeight: '800',
    letterSpacing: 2.5,
  },
  pageTitle: {
    color: color.ink,
    fontSize: 28,
    fontWeight: '800',
    marginTop: 2,
    letterSpacing: 0.3,
  },
  pageCopy: { color: color.muted, fontSize: 13, marginTop: 6, lineHeight: 19 },
  sectionRow: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
    paddingHorizontal: space(5),
    marginTop: space(3),
    marginBottom: space(2.5),
  },
  sectionTitle: { color: color.ink, fontSize: 17, fontWeight: '800' },
  badge: {
    borderRadius: radius.chip,
    paddingHorizontal: 10,
    paddingVertical: 4,
    alignSelf: 'flex-start',
  },
  badgeText: { fontSize: 12, fontWeight: '800' },
  segWrap: {
    flexDirection: 'row',
    backgroundColor: '#E9EBEF',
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
    shadowColor: '#1A2432',
    shadowOpacity: 0.08,
    shadowRadius: 6,
    shadowOffset: { width: 0, height: 2 },
    elevation: 2,
  },
  segText: { color: color.muted, fontSize: 14, fontWeight: '600' },
  segTextActive: { color: color.ink, fontWeight: '800' },
  centerBox: { alignItems: 'center', paddingVertical: space(12), paddingHorizontal: space(8), gap: 8 },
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
    paddingVertical: 7,
    borderBottomWidth: StyleSheet.hairlineWidth,
    borderBottomColor: color.line,
  },
  kvKey: { color: color.muted, fontSize: 13.5 },
  kvVal: { color: color.inkSoft, fontSize: 13.5, fontWeight: '600' },
});
