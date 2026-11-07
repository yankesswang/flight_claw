import { Ionicons } from '@expo/vector-icons';
import React, { useState } from 'react';
import {
  Modal, RefreshControl, ScrollView, StyleSheet, Text, View,
} from 'react-native';
import { api, useFetch } from '../api';
import { Card, Empty, ErrorBox, KV, Loading, PageHead, PressScale, SectionTitle } from '../components/ui';
import { dateRange, shortDate, twd } from '../format';
import { color, space } from '../theme';
import {
  AddExpenseSheet, CalendarButton, Coverage, Ledger, LedgerSection, Reservation, Stay, StaysSection,
} from './TripSections';

type Trip = {
  id: string; name: string; origin_label?: string; destination_label?: string;
  depart_date: string; return_date?: string | null; nights?: number; adults?: number;
  status?: string; phase?: string; days_to_go?: number | null; countdown?: string;
  airline_zh?: string | null; airline?: string | null; pnr?: string | null;
  stay_name?: string | null; booked_flight_twd?: number | null; booked_stay_twd?: number | null;
};

type ChecklistItem = {
  id: number; label: string; detail?: string; due_date?: string | null;
  done: boolean; overdue?: boolean; days_left?: number | null;
};

type CostBand = { low?: number; mid?: number; high?: number } | null;

type TripDetail = {
  trip: Trip;
  checklist: ChecklistItem[];
  checklist_summary?: { total: number; done: number; overdue: number };
  cost?: {
    total?: CostBand; per_person?: CostBand; style_label?: string;
    lines?: { label: string; note?: string; low?: number; mid?: number; high?: number }[];
  } | null;
  weather?: { available?: boolean; summary?: string } | null;
  stays?: Stay[];
  stay_coverage?: Coverage;
  reservations?: Reservation[];
  ledger?: Ledger;
};

// 區間估算 → 「NT$640（384–1,024）」；沒有中位值就給 '—'
function band(b?: CostBand): string {
  if (!b || b.mid == null) return '—';
  const mid = twd(b.mid);
  if (b.low != null && b.high != null && b.high > b.low) {
    return `${mid}（${Math.round(b.low).toLocaleString('en-US')}–${Math.round(b.high).toLocaleString('en-US')}）`;
  }
  return mid;
}

const PHASE_LABEL: Record<string, string> = {
  planning: '規劃中', booked: '已訂', upcoming: '即將出發', ongoing: '旅途中', done: '已結束',
};

function TripCard({ t, onPress }: { t: Trip; onPress: () => void }) {
  const soon = t.days_to_go != null && t.days_to_go >= 0 && t.days_to_go <= 14;
  return (
    <Card onPress={onPress}>
      <View style={s.rowBetween}>
        <Text style={s.name}>{t.name}</Text>
        <Text style={[s.phase, soon && { color: color.accent }]}>
          {PHASE_LABEL[t.phase || ''] || t.phase || ''}
        </Text>
      </View>
      <Text style={s.sub}>{dateRange(t.depart_date, t.return_date)} · {t.nights} 晚 · {t.adults} 人</Text>
      {t.countdown ? (
        <Text style={[s.countdown, soon && { color: color.accent }]}>{t.countdown}</Text>
      ) : null}
      {(t.airline_zh || t.stay_name) ? (
        <Text style={s.subSmall}>
          {[t.airline_zh || t.airline, t.stay_name].filter(Boolean).join(' · ')}
        </Text>
      ) : null}
    </Card>
  );
}

function TripDetailSheet({ tripId, onClose }: { tripId: string; onClose: () => void }) {
  const path = `/api/trips/${encodeURIComponent(tripId)}`;
  const { data, error, loading, refresh } = useFetch<TripDetail>(path);
  const [busy, setBusy] = useState<number | null>(null);
  const [adding, setAdding] = useState(false);

  const toggle = async (item: ChecklistItem) => {
    setBusy(item.id);
    try {
      await api.put(`/api/trips/checklist/${item.id}`, { done: !item.done });
      await refresh();
    } catch {}
    setBusy(null);
  };

  const t = data?.trip;
  const cs = data?.checklist_summary;
  return (
    <Modal animationType="slide" presentationStyle="pageSheet" onRequestClose={onClose}>
      <View style={{ flex: 1, backgroundColor: color.bg }}>
        <View style={s.sheetHead}>
          <Text style={s.sheetTitle} numberOfLines={1}>{t?.name || '旅程'}</Text>
          <PressScale onPress={onClose}>
            <Text style={s.close}>完成</Text>
          </PressScale>
        </View>
        {loading && !data ? <Loading /> : error && !data ? <ErrorBox message={error} onRetry={refresh} /> : (
          <ScrollView contentContainerStyle={{ paddingTop: space(2), paddingBottom: space(10) }}>
            <Card>
              <KV k="日期" v={dateRange(t?.depart_date, t?.return_date)} />
              <KV k="天數" v={`${t?.nights ?? '—'} 晚`} />
              {t?.countdown ? <KV k="倒數" v={t.countdown} strong /> : null}
              {data?.weather?.summary ? <KV k="天氣" v={data.weather.summary} /> : null}
            </Card>

            <StaysSection
              stays={data?.stays ?? []}
              coverage={data?.stay_coverage ?? null}
              reservations={data?.reservations ?? []}
            />

            {data?.ledger ? (
              <LedgerSection ledger={data.ledger} onAdd={() => setAdding(true)} onChanged={refresh} />
            ) : null}

            {data?.cost?.total?.mid != null && (
              <>
                <SectionTitle>費用預估{data.cost.style_label ? `（${data.cost.style_label}）` : ''}</SectionTitle>
                <Card>
                  {(data.cost.lines ?? []).map((l, i) => (
                    <KV key={i} k={l.label} v={l.mid ? band(l) : (l.note || '—')} />
                  ))}
                  <KV k="總計" v={band(data.cost.total)} strong />
                  {data.cost.per_person?.mid != null ? <KV k="每人" v={band(data.cost.per_person)} /> : null}
                </Card>
              </>
            )}

            {(data?.checklist?.length ?? 0) > 0 && (
              <>
                <SectionTitle
                  right={cs ? <Text style={s.subSmall}>{cs.done}/{cs.total} 完成{cs.overdue ? ` · ${cs.overdue} 逾期` : ''}</Text> : undefined}
                >
                  行前清單
                </SectionTitle>
                <Card style={{ paddingVertical: 6 }}>
                  {data!.checklist.map((item) => (
                    <PressScale
                      key={item.id}
                      onPress={() => toggle(item)}
                      disabled={busy === item.id}
                      style={s.checkRow}
                    >
                      <Ionicons
                        name={item.done ? 'checkmark-circle' : 'ellipse-outline'}
                        size={22}
                        color={item.done ? color.good : color.faint}
                      />
                      <View style={{ flex: 1 }}>
                        <Text style={[s.checkLabel, item.done && s.checkDone]}>{item.label}</Text>
                        {item.due_date ? (
                          <Text style={[s.subSmall, item.overdue && !item.done && { color: color.danger, fontWeight: '700' }]}>
                            {item.overdue && !item.done ? '已逾期 · ' : ''}{shortDate(item.due_date)} 前
                          </Text>
                        ) : null}
                      </View>
                    </PressScale>
                  ))}
                </Card>
              </>
            )}

            <CalendarButton tripId={tripId} />
          </ScrollView>
        )}
      </View>
      {adding && data?.ledger && t ? (
        <AddExpenseSheet
          tripId={tripId}
          departDate={t.depart_date}
          returnDate={t.return_date}
          ledger={data.ledger}
          onClose={() => setAdding(false)}
          onSaved={() => { setAdding(false); refresh(); }}
        />
      ) : null}
    </Modal>
  );
}

export default function TripsScreen() {
  const { data, error, loading, refreshing, refresh } = useFetch<{ trips: Trip[] }>('/api/trips');
  const [openId, setOpenId] = useState<string | null>(null);

  if (loading && !data) return <Loading />;
  if (error && !data) return <ErrorBox message={error} onRetry={refresh} />;
  const trips = data?.trips ?? [];

  return (
    <View style={{ flex: 1 }}>
      <ScrollView
        contentContainerStyle={{ paddingBottom: space(8) }}
        refreshControl={<RefreshControl refreshing={refreshing} onRefresh={refresh} tintColor={color.accent} />}
      >
        <PageHead eyebrow="TRIPS" title="我的旅程" copy="每一趟的倒數、行前清單與費用全貌。" />
        {trips.length === 0 ? (
          <Empty icon="briefcase-outline" title="還沒有旅程" sub="從追蹤的機票建一趟旅程，行前清單和費用預估會自動長出來。" />
        ) : trips.map((t) => <TripCard key={t.id} t={t} onPress={() => setOpenId(t.id)} />)}
      </ScrollView>
      {openId ? <TripDetailSheet tripId={openId} onClose={() => setOpenId(null)} /> : null}
    </View>
  );
}

const s = StyleSheet.create({
  rowBetween: { flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', gap: 8 },
  name: { color: color.ink, fontSize: 17, fontWeight: '800', flexShrink: 1 },
  phase: { color: color.muted, fontSize: 12.5, fontWeight: '700' },
  sub: { color: color.muted, fontSize: 13, marginTop: 4 },
  subSmall: { color: color.faint, fontSize: 12, marginTop: 4 },
  countdown: { color: color.inkSoft, fontSize: 14, fontWeight: '700', marginTop: 8 },
  sheetHead: {
    flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center',
    paddingHorizontal: space(5), paddingVertical: space(4),
    borderBottomWidth: StyleSheet.hairlineWidth, borderBottomColor: color.line,
    backgroundColor: color.surface,
  },
  sheetTitle: { color: color.ink, fontSize: 17, fontWeight: '800', flexShrink: 1 },
  close: { color: color.accent, fontSize: 16, fontWeight: '700' },
  checkRow: { flexDirection: 'row', gap: 10, paddingVertical: 10, alignItems: 'flex-start' },
  checkLabel: { color: color.ink, fontSize: 14.5, fontWeight: '600', lineHeight: 20 },
  checkDone: { color: color.faint, textDecorationLine: 'line-through' },
});
