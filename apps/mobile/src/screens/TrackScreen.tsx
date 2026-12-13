import { Ionicons } from '@expo/vector-icons';
import React, { useEffect, useState } from 'react';
import { Linking, RefreshControl, ScrollView, StyleSheet, Text, View } from 'react-native';
import { api, useFetch } from '../api';
import { Badge, Card, Empty, ErrorBox, Loading, PageHead, Segmented, Sparkline } from '../components/ui';
import { num, relTime, shortDate, twd } from '../format';
import { color, space } from '../theme';
import { OfflineBanner } from './TripSections';

// ---------- 機票追蹤 ----------
type TrackedLeg = { price_twd?: number | null; airline?: string | null; flights?: { flight_number?: string | null }[] };

function legLine(label: string, leg?: TrackedLeg | null) {
  if (!leg) return null;
  const no = (leg.flights || []).map((x) => x.flight_number).filter(Boolean).join(' ');
  return `${label} ${twd(leg.price_twd)} ${leg.airline || ''}${no ? ` ${no}` : ''}`.trim();
}

type Tracked = {
  id: string; origin: string; destination: string; date: string; return_date?: string | null;
  target_price?: number | null; board?: string;
  current_price?: {
    best_price?: number | null; airline?: string | null; booking_url?: string | null; timestamp?: string;
    legs?: { outbound?: TrackedLeg | null; return?: TrackedLeg | null } | null;
  } | null;
  cheapest_price?: number | null;
  history: { timestamp: string; best_price?: number | null }[];
  analysis?: { action?: string; summary?: string; confidence?: string };
  freshness?: { stale?: boolean; label?: string };
  alert_summary?: string; archived?: boolean;
};

function FlightTrackCard({ f }: { f: Tracked }) {
  const prices = (f.history || []).map((h) => h.best_price).filter((p): p is number => p != null && p > 0);
  const cur = f.current_price?.best_price;
  const action = f.analysis?.action;
  return (
    <Card onPress={f.current_price?.booking_url ? () => Linking.openURL(f.current_price!.booking_url!) : undefined}>
      <View style={s.rowBetween}>
        <Text style={s.route}>{f.origin} → {f.destination}</Text>
        {action ? <Badge signal={action} label={f.analysis?.summary ? action : action} /> : null}
      </View>
      <Text style={s.sub}>
        {shortDate(f.date)}{f.return_date ? ` → ${shortDate(f.return_date)}` : ''}
        {f.board ? ` · ${f.board}` : ''}
      </Text>
      <View style={[s.rowBetween, { marginTop: 10, alignItems: 'flex-end' }]}>
        <View>
          <Text style={s.price}>{twd(cur)}</Text>
          <Text style={s.subSmall}>
            低點 {twd(f.cheapest_price)}{f.target_price != null ? ` · 目標 ${twd(f.target_price)}` : ''}
          </Text>
          {f.current_price?.legs ? (
            <Text style={s.subSmall}>
              {[legLine('去程', f.current_price.legs.outbound), legLine('回程', f.current_price.legs.return)]
                .filter(Boolean).join(' · ')}
            </Text>
          ) : null}
        </View>
        {f.current_price?.timestamp ? (
          <Text style={s.subSmall}>{relTime(f.current_price.timestamp)}</Text>
        ) : null}
      </View>
      {prices.length >= 3 && (
        <View style={{ marginTop: 12 }}>
          <Sparkline values={prices} tint={color.accent} />
        </View>
      )}
      {f.analysis?.summary ? <Text style={s.summary}>{f.analysis.summary}</Text> : null}
    </Card>
  );
}

function FlightsTab() {
  const { data, error, loading, refreshing, isOffline, cachedAt, refresh } =
    useFetch<Tracked[]>('/api/flights', [], { cacheKey: 'tracks_flights' });
  if (loading && !data) return <Loading />;
  if (error && !data) return <ErrorBox message={error} onRetry={refresh} />;
  const active = (data ?? []).filter((f) => !f.archived);
  return (
    <ScrollView
      contentContainerStyle={{ paddingBottom: space(8) }}
      refreshControl={<RefreshControl refreshing={refreshing} onRefresh={refresh} tintColor={color.accent} />}
    >
      <OfflineBanner isOffline={isOffline} cachedAt={cachedAt} onRetry={refresh} />
      {active.length === 0 ? (
        <Empty
          icon="airplane-outline"
          title="還沒有追蹤中的機票"
          sub={'到網頁版搜尋後按「追蹤」，或請 AI 助理說\n「幫我追 TPE 到東京 12 月的票」。'}
        />
      ) : active.map((f) => <FlightTrackCard key={f.id} f={f} />)}
    </ScrollView>
  );
}

// ---------- 住宿追蹤 ----------
type StayTrack = {
  track: { id: string; city_name?: string; checkin: string; checkout: string; nights: number; paused?: boolean };
  property: { name?: string; stars?: number | null; rating?: number | null; city_name?: string };
  latest?: { price_twd?: number | null; total_twd?: number | null; refundable?: boolean | null; free_cancel_until?: string | null; fetched_at?: string } | null;
  advice?: { action?: string; action_label?: string; summary?: string; days_to_deadline?: number | null } | null;
  booking?: { price_twd?: number | null } | null;
};

function StayTrackCard({ t }: { t: StayTrack }) {
  return (
    <Card>
      <View style={s.rowBetween}>
        <View style={s.titleRow}>
          <Ionicons name="bed-outline" size={16} color={color.inkSoft} />
          <Text style={s.route} numberOfLines={2}>{t.property?.name || '住宿'}</Text>
        </View>
        {t.advice?.action ? <Badge signal={t.advice.action} label={t.advice.action_label} /> : null}
      </View>
      <View style={s.metaRow}>
        <Text style={s.sub}>
          {t.property?.city_name || t.track?.city_name} · {shortDate(t.track?.checkin)} 入住 · {t.track?.nights} 晚
        </Text>
        {t.property?.rating ? (
          <View style={s.starRow}>
            <Ionicons name="star" size={11} color={color.warn} />
            <Text style={s.sub}>{t.property.rating}</Text>
          </View>
        ) : null}
      </View>
      <View style={[s.rowBetween, { marginTop: 10, alignItems: 'flex-end' }]}>
        <View>
          <Text style={s.price}>
            {twd(t.latest?.price_twd)}<Text style={s.perNight}> /晚</Text>
          </Text>
          {t.latest?.total_twd != null ? (
            <Text style={s.subSmall}>{t.track?.nights} 晚共 {twd(t.latest.total_twd)}</Text>
          ) : null}
        </View>
        {t.latest?.fetched_at ? <Text style={s.subSmall}>{relTime(t.latest.fetched_at)}</Text> : null}
      </View>
      {t.latest?.free_cancel_until ? (
        <View style={s.deadlineRow}>
          <Ionicons name="time-outline" size={13} color={color.warn} />
          <Text style={s.deadline}>免費取消至 {shortDate(t.latest.free_cancel_until.slice(0, 10))}</Text>
        </View>
      ) : t.latest?.refundable === false ? (
        <Text style={s.subSmall}>不可退款方案</Text>
      ) : null}
      {t.advice?.summary ? <Text style={s.summary}>{t.advice.summary}</Text> : null}
    </Card>
  );
}

function StaysTab() {
  const { data, error, loading, refreshing, isOffline, cachedAt, refresh } =
    useFetch<{ tracks: StayTrack[] }>('/api/stays/tracks', [], { cacheKey: 'tracks_stays' });
  if (loading && !data) return <Loading />;
  if (error && !data) return <ErrorBox message={error} onRetry={refresh} />;
  const tracks = data?.tracks ?? [];
  return (
    <ScrollView
      contentContainerStyle={{ paddingBottom: space(8) }}
      refreshControl={<RefreshControl refreshing={refreshing} onRefresh={refresh} tintColor={color.accent} />}
    >
      <OfflineBanner isOffline={isOffline} cachedAt={cachedAt} onRetry={refresh} />
      {tracks.length === 0 ? (
        <Empty icon="bed-outline" title="還沒有追蹤中的住宿" sub="在網頁版搜尋住宿並加入追蹤後，這裡會同步顯示。" />
      ) : tracks.map((t) => <StayTrackCard key={t.track?.id} t={t} />)}
    </ScrollView>
  );
}

// ---------- 匯率追蹤 ----------
type FxItem = {
  pair: string; base: string; quote: string; label?: string; flag?: string;
  target_rate?: number | null; paused?: boolean;
  analysis?: { action?: string; verdict?: string; verdict_note?: string; rate?: number } | null;
};
type FxBoardRow = { base: string; label?: string; flag?: string; pair: string; rate?: number; as_of?: string | null };

function FxTab() {
  const tracked = useFetch<{ home_currency: string; items: FxItem[] }>(
    '/api/fx/tracked', [], { cacheKey: 'tracks_fx' },
  );
  const board = useFetch<{ quote: string; rows: FxBoardRow[] }>(
    '/api/fx/board', [], { cacheKey: 'tracks_fx_board' },
  );
  const [histories, setHistories] = useState<Record<string, number[]>>({});

  const items = tracked.data?.items ?? [];
  useEffect(() => {
    let alive = true;
    (async () => {
      const out: Record<string, number[]> = {};
      await Promise.all(items.slice(0, 8).map(async (it) => {
        try {
          const h = await api.get<{ points: { rate: number }[] }>(`/api/fx/history/${it.base}/${it.quote}?days=60`);
          out[it.pair] = (h.points || []).map((p) => p.rate);
        } catch {}
      }));
      if (alive) setHistories(out);
    })();
    return () => { alive = false; };
  }, [items.map((i) => i.pair).join(',')]); // eslint-disable-line react-hooks/exhaustive-deps

  if (tracked.loading && !tracked.data) return <Loading />;
  if (tracked.error && !tracked.data) return <ErrorBox message={tracked.error} onRetry={tracked.refresh} />;

  const rateFor = (pair: string) => board.data?.rows?.find((r) => r.pair === pair)?.rate;

  return (
    <ScrollView
      contentContainerStyle={{ paddingBottom: space(8) }}
      refreshControl={
        <RefreshControl
          refreshing={tracked.refreshing}
          onRefresh={() => { tracked.refresh(); board.refresh(); }}
          tintColor={color.accent}
        />
      }
    >
      <OfflineBanner
        isOffline={tracked.isOffline}
        cachedAt={tracked.cachedAt}
        onRetry={() => { tracked.refresh(); board.refresh(); }}
      />
      {items.length === 0 ? (
        <Empty icon="swap-horizontal-outline" title="還沒有追蹤中的貨幣" sub="在網頁版加入要換的貨幣後，這裡會顯示現在換划不划算。" />
      ) : items.map((it) => {
        const rate = it.analysis?.rate ?? rateFor(it.pair);
        const hist = histories[it.pair] ?? [];
        const digits = rate != null && rate < 1 ? 4 : 2;
        return (
          <Card key={it.pair}>
            <View style={s.rowBetween}>
              <Text style={s.route}>{it.flag} {it.label || it.base} <Text style={s.pairCode}>{it.pair}</Text></Text>
              {it.analysis?.action ? <Badge signal={it.analysis.action} label={it.analysis.verdict || it.analysis.action} /> : null}
            </View>
            <View style={[s.rowBetween, { marginTop: 10, alignItems: 'flex-end' }]}>
              <Text style={s.price}>{num(rate, digits)}</Text>
              {it.target_rate != null ? <Text style={s.subSmall}>目標 {num(it.target_rate, digits)}</Text> : null}
            </View>
            {hist.length >= 3 && (
              <View style={{ marginTop: 12 }}>
                <Sparkline values={hist} tint={color.info} />
                <Text style={[s.subSmall, { marginTop: 4 }]}>近 60 天</Text>
              </View>
            )}
            {it.analysis?.verdict_note ? <Text style={s.summary}>{it.analysis.verdict_note}</Text> : null}
          </Card>
        );
      })}
    </ScrollView>
  );
}

// ---------- 外層 ----------
export default function TrackScreen() {
  const [seg, setSeg] = useState('flights');
  return (
    <View style={{ flex: 1 }}>
      <PageHead eyebrow="WATCHLIST" title="我的追蹤" copy="機票、住宿、匯率 — 所有追蹤中的價格與該不該行動。" />
      <Segmented
        value={seg}
        onChange={setSeg}
        options={[
          { key: 'flights', label: '機票' },
          { key: 'stays', label: '住宿' },
          { key: 'fx', label: '匯率' },
        ]}
      />
      {seg === 'flights' && <FlightsTab />}
      {seg === 'stays' && <StaysTab />}
      {seg === 'fx' && <FxTab />}
    </View>
  );
}

const s = StyleSheet.create({
  rowBetween: { flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', gap: 8 },
  titleRow: { flexDirection: 'row', alignItems: 'center', gap: 6, flexShrink: 1 },
  metaRow: { flexDirection: 'row', alignItems: 'center', gap: 4, marginTop: 4, flexWrap: 'wrap' },
  starRow: { flexDirection: 'row', alignItems: 'center', gap: 2 },
  route: { color: color.ink, fontSize: 16.5, fontWeight: '800', flexShrink: 1 },
  pairCode: { color: color.faint, fontSize: 12, fontWeight: '600' },
  sub: { color: color.muted, fontSize: 13, marginTop: 4 },
  subSmall: { color: color.faint, fontSize: 12 },
  price: { color: color.ink, fontSize: 22, fontWeight: '800' },
  perNight: { color: color.muted, fontSize: 13, fontWeight: '600' },
  summary: { color: color.inkSoft, fontSize: 13, lineHeight: 19, marginTop: 10 },
  deadlineRow: { flexDirection: 'row', alignItems: 'center', gap: 5, marginTop: 8 },
  deadline: { color: color.warn, fontSize: 12.5, fontWeight: '700' },
});
