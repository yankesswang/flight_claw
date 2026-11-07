import { Ionicons } from '@expo/vector-icons';
import React from 'react';
import { Linking, RefreshControl, ScrollView, StyleSheet, Text, View } from 'react-native';
import { useFetch } from '../api';
import { Badge, Card, Empty, ErrorBox, Loading, PageHead, SectionTitle } from '../components/ui';
import { pct, relTime, shortDate, twd } from '../format';
import { color, space, toneFor, type } from '../theme';

type FlightCard = {
  flight_id: string; origin: string; destination: string;
  date: string; return_date?: string | null; board?: string;
  price?: number; previous_price?: number | null; drop_pct?: number | null;
  all_time_low?: number | null; target_price?: number | null;
  airline?: string | null; booking_url?: string | null;
  age_text?: string; freshness?: { stale?: boolean; label?: string };
  signal?: string; signal_label?: string; summary?: string;
};

type StayCard = {
  track: { id: string; city_name?: string; checkin: string; checkout: string; nights: number };
  property: { name: string; stars?: number | null; rating?: number | null; city_name?: string };
  advice: { summary?: string; reasons?: string[]; stats?: { current?: number; total_twd?: number } };
  signal?: string; signal_label?: string;
};

type TodayPayload = {
  generated_at: string;
  headline?: { tone?: string; title?: string; detail?: string };
  top: FlightCard[]; all: FlightCard[];
  data?: { age_text?: string; tracked_routes?: number };
  last_check?: { text?: string; status?: string };
  last_scan?: { text?: string; status?: string };
  stays?: { cards: StayCard[]; total: number };
};

function HeadlineCard({ h, dataAge }: { h?: TodayPayload['headline']; dataAge?: string }) {
  if (!h?.title) return null;
  const quiet = h.tone === 'quiet';
  return (
    <Card style={{ backgroundColor: quiet ? color.surface : color.navy }}>
      <Text style={[s.hlTitle, !quiet && { color: '#fff' }]}>{h.title}</Text>
      {h.detail ? (
        <Text style={[s.hlDetail, !quiet && { color: 'rgba(255,255,255,0.75)' }]}>{h.detail}</Text>
      ) : null}
      {dataAge ? (
        <Text style={[s.hlAge, !quiet && { color: 'rgba(255,255,255,0.5)' }]}>資料更新於 {dataAge}</Text>
      ) : null}
    </Card>
  );
}

function FlightDealCard({ c }: { c: FlightCard }) {
  const t = toneFor(c.signal);
  return (
    <Card
      style={{ borderLeftWidth: 3, borderLeftColor: t.fg }}
      onPress={c.booking_url ? () => Linking.openURL(c.booking_url!) : undefined}
    >
      <View style={s.rowBetween}>
        <Text style={s.route}>{c.origin} → {c.destination}</Text>
        <Badge signal={c.signal} label={c.signal_label} />
      </View>
      <Text style={s.dates}>
        {shortDate(c.date)}{c.return_date ? ` → ${shortDate(c.return_date)}` : ''}
        {c.airline ? ` · ${c.airline}` : ''}
      </Text>
      <View style={[s.rowBetween, { marginTop: 10, alignItems: 'flex-end' }]}>
        <View>
          <Text style={s.price}>{twd(c.price)}</Text>
          {c.drop_pct != null ? (
            <Text style={[s.delta, { color: c.drop_pct < 0 ? color.good : color.muted }]}>
              {pct(c.drop_pct)} vs 上次{c.all_time_low != null ? ` · 低點 ${twd(c.all_time_low)}` : ''}
            </Text>
          ) : null}
        </View>
        {c.booking_url ? <Text style={s.bookLink}>前往訂票 ›</Text> : null}
      </View>
      {c.summary ? <Text style={s.summary}>{c.summary}</Text> : null}
      {c.freshness?.stale ? (
        <View style={s.staleRow}>
          <Ionicons name="warning-outline" size={13} color={color.warn} />
          <Text style={s.stale}>價格可能過時（{c.age_text}）</Text>
        </View>
      ) : null}
    </Card>
  );
}

function StayDealCard({ c }: { c: StayCard }) {
  const t = toneFor(c.signal);
  const st = c.advice?.stats;
  return (
    <Card style={{ borderLeftWidth: 3, borderLeftColor: t.fg }}>
      <View style={s.rowBetween}>
        <View style={s.titleRow}>
          <Ionicons name="bed-outline" size={16} color={color.inkSoft} />
          <Text style={s.route} numberOfLines={2}>{c.property?.name || '住宿'}</Text>
        </View>
        <Badge signal={c.signal} label={c.signal_label} />
      </View>
      <View style={s.metaRow}>
        <Text style={s.dates}>
          {c.property?.city_name || c.track?.city_name} · {shortDate(c.track?.checkin)} 入住 · {c.track?.nights} 晚
        </Text>
        {c.property?.rating ? (
          <View style={s.starRow}>
            <Ionicons name="star" size={12} color={color.warn} />
            <Text style={s.dates}>{c.property.rating}</Text>
          </View>
        ) : null}
      </View>
      {st?.current != null ? (
        <View style={[s.rowBetween, { marginTop: 10, alignItems: 'flex-end' }]}>
          <Text style={s.price}>{twd(st.current)}<Text style={s.perNight}> /晚</Text></Text>
          {st.total_twd != null ? <Text style={s.delta}>{c.track?.nights} 晚共 {twd(st.total_twd)}</Text> : null}
        </View>
      ) : null}
      {c.advice?.summary ? <Text style={s.summary}>{c.advice.summary}</Text> : null}
    </Card>
  );
}

export default function TodayScreen() {
  const { data, error, loading, refreshing, refresh } = useFetch<TodayPayload>('/api/today?limit=10');

  if (loading && !data) return <Loading label="正在整理今天值得出手的機會…" />;
  if (error && !data) return <ErrorBox message={error} onRetry={refresh} />;

  const flights = data?.top?.length ? data.top : data?.all ?? [];
  const stays = data?.stays?.cards ?? [];

  return (
    <ScrollView
      style={{ flex: 1 }}
      contentContainerStyle={{ paddingBottom: space(8) }}
      refreshControl={<RefreshControl refreshing={refreshing} onRefresh={refresh} tintColor={color.accent} />}
    >
      <PageHead
        eyebrow="TODAY"
        title="今日機會"
        copy="達到目標價、創觀測新低、免費取消将到期的，排在最前面。"
      />
      <HeadlineCard h={data?.headline} dataAge={data?.data?.age_text} />

      {stays.length > 0 && (
        <>
          <SectionTitle>住宿・會過期的先看</SectionTitle>
          {stays.map((c) => <StayDealCard key={c.track?.id} c={c} />)}
        </>
      )}

      {flights.length > 0 && (
        <>
          <SectionTitle>機票訊號</SectionTitle>
          {flights.map((c) => <FlightDealCard key={c.flight_id} c={c} />)}
        </>
      )}

      {flights.length === 0 && stays.length === 0 && (
        <Empty
          icon="checkmark-circle-outline"
          title="今天不用出手"
          sub="沒有達標、新低或即將到期的訊號。追蹤中的路線一有動靜就會出現在這裡。"
        />
      )}

      {(data?.last_check?.text || data?.last_scan?.text) && (
        <View style={s.footNote}>
          {data?.last_check?.text ? <Text style={s.footText}>· {data.last_check.text}</Text> : null}
          {data?.last_scan?.text ? <Text style={s.footText}>· {data.last_scan.text}</Text> : null}
          <Text style={s.footText}>· 產生於 {relTime(data?.generated_at)}</Text>
        </View>
      )}
    </ScrollView>
  );
}

const s = StyleSheet.create({
  rowBetween: { flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', gap: 8 },
  titleRow: { flexDirection: 'row', alignItems: 'center', gap: 6, flexShrink: 1 },
  metaRow: { flexDirection: 'row', alignItems: 'center', gap: 4, marginTop: 4, flexWrap: 'wrap' },
  starRow: { flexDirection: 'row', alignItems: 'center', gap: 2 },
  route: { color: color.ink, ...type.h1, flexShrink: 1 },
  dates: { color: color.muted, ...type.caption, marginTop: 4 },
  price: { color: color.ink, ...type.price },
  perNight: { color: color.muted, fontSize: 13, fontWeight: '600' },
  delta: { color: color.muted, fontSize: 12.5, marginTop: 2 },
  bookLink: { color: color.accent, fontSize: 14, fontWeight: '700' },
  summary: { color: color.inkSoft, ...type.caption, marginTop: 10 },
  staleRow: { flexDirection: 'row', alignItems: 'center', gap: 5, marginTop: 8 },
  stale: { color: color.warn, fontSize: 12, fontWeight: '600' },
  hlTitle: { color: color.ink, fontSize: 18, fontWeight: '800', lineHeight: 25 },
  hlDetail: { color: color.muted, fontSize: 13.5, lineHeight: 20, marginTop: 6 },
  hlAge: { color: color.faint, fontSize: 12, marginTop: 10 },
  footNote: { paddingHorizontal: space(6), paddingTop: space(3), gap: 3 },
  footText: { color: color.faint, fontSize: 12, lineHeight: 18 },
});
