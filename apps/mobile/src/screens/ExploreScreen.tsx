import { Ionicons } from '@expo/vector-icons';
import React, { useMemo, useState } from 'react';
import { Linking, RefreshControl, ScrollView, StyleSheet, Text, View } from 'react-native';
import { useFetch } from '../api';
import { Card, Empty, ErrorBox, Loading, PageHead, PressScale, SectionTitle } from '../components/ui';
import { shortDate, twd } from '../format';
import { color, space } from '../theme';

type Deal = {
  dest: string; dest_label?: string; depart: string; return: string;
  nights: number; total_twd: number; out_twd?: number; ret_twd?: number;
  out_airline?: string | null; ret_airline?: string | null; booking_url?: string | null;
};

type VacationsPayload = {
  top_deals: Deal[];
  monthly_summary: Deal[];
  meta?: Record<string, unknown>;
};

function monthKey(iso: string) {
  return iso?.slice(0, 7) ?? '';
}
function monthLabel(key: string) {
  const [y, m] = key.split('-');
  return `${y} 年 ${Number(m)} 月`;
}

function DealRow({ d, rank }: { d: Deal; rank?: number }) {
  return (
    <PressScale
      onPress={d.booking_url ? () => Linking.openURL(d.booking_url!) : undefined}
      style={s.dealRow}
    >
      {rank != null && (
        <View style={[s.rankBubble, rank <= 3 && { backgroundColor: color.accentSoft }]}>
          <Text style={[s.rankText, rank <= 3 && { color: color.accent }]}>{rank}</Text>
        </View>
      )}
      <View style={{ flex: 1 }}>
        <Text style={s.dealDest}>{d.dest_label || d.dest} <Text style={s.dealCode}>{d.dest}</Text></Text>
        <Text style={s.dealDates}>
          {shortDate(d.depart)} → {shortDate(d.return)} · {d.nights} 晚
          {d.out_airline ? ` · ${d.out_airline}` : ''}
        </Text>
      </View>
      <View style={{ alignItems: 'flex-end' }}>
        <Text style={s.dealPrice}>{twd(d.total_twd)}</Text>
        <Text style={s.dealSub}>來回</Text>
      </View>
      {d.booking_url ? <Ionicons name="chevron-forward" size={16} color={color.faint} /> : null}
    </PressScale>
  );
}

export default function ExploreScreen() {
  const { data, error, loading, refreshing, refresh } = useFetch<VacationsPayload>('/api/vacations');
  const [expandAll, setExpandAll] = useState(false);

  const byMonth = useMemo(() => {
    const groups = new Map<string, Deal[]>();
    for (const d of data?.monthly_summary ?? []) {
      const k = monthKey(d.depart);
      if (!groups.has(k)) groups.set(k, []);
      groups.get(k)!.push(d);
    }
    return [...groups.entries()].sort(([a], [b]) => a.localeCompare(b));
  }, [data]);

  if (loading && !data) return <Loading label="正在掃描一年內的低價窗口…" />;
  if (error && !data) return <ErrorBox message={error} onRetry={refresh} />;

  const top = data?.top_deals ?? [];
  const shown = expandAll ? top : top.slice(0, 10);

  return (
    <ScrollView
      style={{ flex: 1 }}
      contentContainerStyle={{ paddingBottom: space(8) }}
      refreshControl={<RefreshControl refreshing={refreshing} onRefresh={refresh} tintColor={color.accent} />}
    >
      <PageHead
        eyebrow="EXPLORE"
        title="假期探索"
        copy="全年掃描找出的最便宜出走窗口，配合連假與請假日排序。"
      />

      {top.length === 0 ? (
        <Empty icon="map-outline" title="還沒有掃描結果" sub="等下一次全年掃描完成後，這裡會列出最便宜的出走窗口。" />
      ) : (
        <>
          <SectionTitle>最超值 TOP {shown.length}</SectionTitle>
          <Card style={{ paddingVertical: 4 }}>
            {shown.map((d, i) => (
              <DealRow key={`${d.dest}-${d.depart}-${i}`} d={d} rank={i + 1} />
            ))}
            {top.length > 10 && (
              <PressScale onPress={() => setExpandAll(!expandAll)} style={s.moreBtn}>
                <Text style={s.moreText}>{expandAll ? '收合' : `展開全部 ${top.length} 筆`}</Text>
              </PressScale>
            )}
          </Card>

          {byMonth.length > 0 && (
            <>
              <SectionTitle>逐月最佳</SectionTitle>
              {byMonth.map(([k, deals]) => (
                <Card key={k} style={{ paddingVertical: 4 }}>
                  <Text style={s.monthHead}>{monthLabel(k)}</Text>
                  {deals.map((d, i) => <DealRow key={`${d.dest}-${i}`} d={d} />)}
                </Card>
              ))}
            </>
          )}
        </>
      )}
    </ScrollView>
  );
}

const s = StyleSheet.create({
  dealRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 12,
    paddingVertical: 11,
    borderBottomWidth: StyleSheet.hairlineWidth,
    borderBottomColor: color.line,
  },
  rankBubble: {
    width: 26, height: 26, borderRadius: 13,
    backgroundColor: '#EFF1F4',
    alignItems: 'center', justifyContent: 'center',
  },
  rankText: { color: color.muted, fontSize: 12.5, fontWeight: '800' },
  dealDest: { color: color.ink, fontSize: 15.5, fontWeight: '700' },
  dealCode: { color: color.faint, fontSize: 12, fontWeight: '600' },
  dealDates: { color: color.muted, fontSize: 12.5, marginTop: 2 },
  dealPrice: { color: color.ink, fontSize: 16, fontWeight: '800' },
  dealSub: { color: color.faint, fontSize: 11.5 },
  monthHead: { color: color.inkSoft, fontSize: 13, fontWeight: '800', paddingTop: 10, paddingBottom: 2, letterSpacing: 0.3 },
  moreBtn: { alignItems: 'center', paddingVertical: 12 },
  moreText: { color: color.info, fontSize: 14, fontWeight: '700' },
});
