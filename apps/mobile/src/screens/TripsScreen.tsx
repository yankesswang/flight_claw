import { Ionicons } from '@expo/vector-icons';
import React, { useEffect, useMemo, useState } from 'react';
import {
  Modal, RefreshControl, ScrollView, StyleSheet, Text, View,
} from 'react-native';
import { api, isNetworkError, syncOfflineQueue, useFetch, useOfflineQueue } from '../api';
import { Card, Empty, ErrorBox, KV, Loading, PageHead, PressScale, SectionTitle, Segmented } from '../components/ui';
import { dateRange, shortDate, twd } from '../format';
import { enqueueOfflineMutation, writeCache } from '../offline';
import {
  applyPendingChecklist,
  applyPendingExpenses,
  extractTripOfflineSnapshot,
} from '../offlineLogic';
import { color, space } from '../theme';
import {
  AddExpenseSheet, CalendarButton, Coverage, Ledger, LedgerSection, OfflineBanner,
  Reservation, Stay, StaysSection,
} from './TripSections';

type Trip = {
  id: string; name: string; origin_label?: string; destination_label?: string;
  depart_date: string; return_date?: string | null; nights?: number; adults?: number;
  status?: string; phase?: string; days_to_go?: number | null; countdown?: string;
  airline_zh?: string | null; airline?: string | null; pnr?: string | null;
  stay_name?: string | null; booked_flight_twd?: number | null; booked_stay_twd?: number | null;
  origin?: string; destination?: string;
  outbound_dep?: string | null; outbound_arr?: string | null;
  inbound_dep?: string | null; inbound_arr?: string | null;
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

type ItineraryItem = {
  id: number;
  name: string;
  kind?: string;
  planned_start?: string | null;
  planned_end?: string | null;
  dwell_min?: number | null;
  note?: string | null;
  area_name?: string | null;
};

type ItineraryDay = {
  day_index: number;
  date?: string | null;
  weekday_zh?: string | null;
  note?: string | null;
  area?: { name?: string } | null;
  items?: ItineraryItem[];
};

type ItineraryPlan = {
  days?: ItineraryDay[];
  candidates?: ItineraryItem[];
  stats?: { day_count?: number; item_count?: number };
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
  planning: '規劃中', booked: '已訂', upcoming: '即將出發', ongoing: '旅途中',
  travelling: '旅途中', done: '已結束',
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

function flightLine(dep?: string | null, arr?: string | null, from?: string, to?: string): string {
  if (!dep) return '還沒填';
  const time = (v?: string | null) => (v && v.length >= 16 ? v.slice(11, 16) : '—');
  // 跨日抵達要標 +1：11/6 起飛、11/7 早上落地，只寫 05:35 會被讀成同一天。
  const nextDay = arr && arr.slice(0, 10) !== dep.slice(0, 10) ? ' +1' : '';
  return `${shortDate(dep.slice(0, 10))} ${time(dep)} ${from || ''} → ${time(arr)}${nextDay} ${to || ''}`;
}

// 總覽的第一張卡：這趟現在最該做的一件事。跟網頁版同一套判斷。
function NextCard({ trip, data, checklist, onAddExpense, onGo }: {
  trip?: Trip; data: TripDetail | null; checklist: ChecklistItem[]; onAddExpense: () => void;
  onGo: (k: 'overview' | 'itinerary' | 'bookings' | 'money' | 'prep') => void;
}) {
  if (!trip || !data) return null;
  const todo = checklist.filter((c) => !c.done).slice(0, 3);
  let title = trip.countdown || '';
  let lines: string[] = [];
  let action: { label: string; onPress: () => void } | null = null;
  if (trip.phase === 'done') {
    title = '這趟已經結束了';
    lines = [`實花 ${twd(data.ledger?.total_twd)}`];
    action = { label: '看帳本', onPress: () => onGo('money') };
  } else if (trip.phase === 'travelling') {
    title = '旅行中';
    lines = ['吃完、買完就記一筆，回到旅館才補通常會漏。'];
    action = { label: '記一筆', onPress: onAddExpense };
  } else if (trip.status !== 'booked') {
    title = '還沒訂票';
    lines = [trip.countdown || '', '訂好之後在電腦上按「標記為已訂」並填航班時間。'];
  } else {
    lines = todo.map((c) => `${c.label}${c.due_date ? `（${shortDate(c.due_date)} 前）` : ''}`);
    if (todo.length) action = { label: '打開清單', onPress: () => onGo('prep') };
  }
  return (
    <Card style={{ borderWidth: 1, borderColor: color.accentSoft }}>
      <Text style={s.nextTitle}>{title}</Text>
      {lines.filter(Boolean).map((l, i) => <Text key={i} style={s.nextLine}>{l}</Text>)}
      {action ? (
        <PressScale onPress={action.onPress} style={s.nextBtn}>
          <Text style={s.nextBtnText}>{action.label}</Text>
        </PressScale>
      ) : null}
    </Card>
  );
}

function TripDetailSheet({ tripId, onClose }: { tripId: string; onClose: () => void }) {
  const path = `/api/trips/${encodeURIComponent(tripId)}`;
  const itinPath = `/api/trips/${encodeURIComponent(tripId)}/itinerary`;
  const { data, error, loading, isOffline, cachedAt, refresh } = useFetch<TripDetail>(
    path, [tripId], { cacheKey: 'trip_detail', cacheId: tripId },
  );
  const itin = useFetch<ItineraryPlan>(
    itinPath, [tripId], { cacheKey: 'trip_itinerary', cacheId: tripId },
  );
  const { queue } = useOfflineQueue();
  const [busy, setBusy] = useState<number | null>(null);
  const [adding, setAdding] = useState(false);
  const [section, setSection] = useState<'overview' | 'itinerary' | 'bookings' | 'money' | 'prep'>('overview');

  // Persist combined offline snapshot (overview, itinerary, stays, reservations, PNR) when fresh data arrives.
  useEffect(() => {
    if (data?.trip?.id) {
      const snap = extractTripOfflineSnapshot(data, itin.data || null);
      writeCache('trip_snapshot', snap, data.trip.id).catch(() => {});
    }
  }, [data, itin.data]);

  const effectiveChecklist = useMemo(
    () => applyPendingChecklist(data?.checklist ?? [], queue),
    [data?.checklist, queue],
  );

  const effectiveLedger = useMemo(() => {
    if (!data?.ledger) return undefined;
    return {
      ...data.ledger,
      expenses: applyPendingExpenses(data.ledger.expenses, queue, tripId),
    };
  }, [data?.ledger, queue, tripId]);

  const toggle = async (item: ChecklistItem) => {
    setBusy(item.id);
    const nextDone = !item.done;
    try {
      await api.put(`/api/trips/checklist/${item.id}`, { done: nextDone });
      syncOfflineQueue().catch(() => {});
      await refresh();
    } catch (e: any) {
      if (isNetworkError(e)) {
        await enqueueOfflineMutation({
          kind: 'toggleChecklist',
          payload: { itemId: item.id, tripId, done: nextDone },
        });
      }
    } finally {
      setBusy(null);
    }
  };

  const t = data?.trip;
  const doneCount = effectiveChecklist.filter((c) => c.done).length;
  const totalCount = effectiveChecklist.length;
  const overdueCount = effectiveChecklist.filter((c) => !c.done && c.overdue).length;
  const days = itin.data?.days ?? [];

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
          <>
          <View style={s.segBar}>
            <Segmented
              options={[
                { key: 'overview', label: '總覽' },
                { key: 'itinerary', label: '行程' },
                { key: 'bookings', label: '訂位' },
                { key: 'money', label: '花費' },
                { key: 'prep', label: totalCount ? `準備 ${doneCount}/${totalCount}` : '準備' },
              ]}
              value={section}
              onChange={(k) => setSection(k as typeof section)}
            />
          </View>
          <ScrollView contentContainerStyle={{ paddingTop: space(2), paddingBottom: space(10) }}>
            <OfflineBanner
              isOffline={isOffline || itin.isOffline}
              cachedAt={cachedAt || itin.cachedAt}
              onRetry={() => { refresh(); itin.refresh(); }}
            />

            {section === 'overview' && (
              <>
                <NextCard
                  trip={t}
                  data={data}
                  checklist={effectiveChecklist}
                  onAddExpense={() => setAdding(true)}
                  onGo={setSection}
                />
                <Card>
                  <KV k="日期" v={dateRange(t?.depart_date, t?.return_date)} />
                  <KV k="天數" v={`${t?.nights ?? '—'} 晚`} />
                  {t?.countdown ? <KV k="倒數" v={t.countdown} strong /> : null}
                  {t?.pnr ? <KV k="訂位代號 PNR" v={t.pnr} strong /> : null}
                  {effectiveLedger ? <KV k="實花" v={twd(effectiveLedger.total_twd)} /> : null}
                  {data?.stay_coverage?.nights ? (
                    <KV k="住宿" v={`${data.stay_coverage.covered}/${data.stay_coverage.nights} 晚已登記`} />
                  ) : null}
                  {data?.weather?.summary ? (
                    <Text style={s.weatherLine}>天氣　{data.weather.summary}</Text>
                  ) : null}
                </Card>
                <CalendarButton tripId={tripId} />
              </>
            )}

            {section === 'itinerary' && (
              <>
                {days.length === 0 ? (
                  <Empty
                    icon="map-outline"
                    title="還沒有排好的每日行程"
                    sub="在網頁版或透過 AI 助理排好行程後，手機會自動離線快取每天時間軸。"
                  />
                ) : days.map((d) => (
                  <Card key={d.day_index}>
                    <View style={s.rowBetween}>
                      <Text style={s.nextTitle}>
                        Day {d.day_index}
                        {d.date ? ` · ${shortDate(d.date)}` : ''}
                        {d.weekday_zh ? `（${d.weekday_zh}）` : ''}
                      </Text>
                      {d.area?.name ? <Text style={s.phase}>{d.area.name}</Text> : null}
                    </View>
                    {d.note ? <Text style={s.subSmall}>{d.note}</Text> : null}
                    <View style={{ marginTop: space(2), gap: 8 }}>
                      {(d.items ?? []).length === 0 ? (
                        <Text style={s.subSmall}>這天還沒有安排景點</Text>
                      ) : (d.items ?? []).map((it) => (
                        <View key={it.id} style={s.itinRow}>
                          <Text style={s.itinTime}>{it.planned_start || '—'}</Text>
                          <View style={{ flex: 1 }}>
                            <Text style={s.checkLabel}>{it.name}</Text>
                            {it.note ? <Text style={s.subSmall}>{it.note}</Text> : null}
                          </View>
                        </View>
                      ))}
                    </View>
                  </Card>
                ))}
              </>
            )}

            {section === 'bookings' && (
              <>
                <SectionTitle>航班</SectionTitle>
                <Card>
                  <KV k="去程" v={flightLine(t?.outbound_dep, t?.outbound_arr, t?.origin, t?.destination)} />
                  <KV k="回程" v={flightLine(t?.inbound_dep, t?.inbound_arr, t?.destination, t?.origin)} />
                  {t?.pnr ? <KV k="訂位代號" v={t.pnr} strong /> : null}
                </Card>
                <StaysSection
                  stays={data?.stays ?? []}
                  coverage={data?.stay_coverage ?? null}
                  reservations={data?.reservations ?? []}
                />
                {!(data?.stays?.length) && !(data?.reservations?.length) ? (
                  <Text style={[s.subSmall, { paddingHorizontal: space(5) }]}>
                    還沒有住宿或訂位。在電腦上打開這趟旅程的「訂位」分頁新增。
                  </Text>
                ) : null}
              </>
            )}

            {section === 'money' && (
              <>
                {effectiveLedger ? (
                  <LedgerSection ledger={effectiveLedger} onAdd={() => setAdding(true)} onChanged={refresh} />
                ) : null}
                {data?.cost?.total?.mid != null && (
                  <>
                    <SectionTitle>出發前的預估{data.cost.style_label ? `（${data.cost.style_label}）` : ''}</SectionTitle>
                    <Card>
                      {(data.cost.lines ?? []).map((l, i) => (
                        <KV key={i} k={l.label} v={l.mid ? band(l) : (l.note || '—')} />
                      ))}
                      <KV k="總計" v={band(data.cost.total)} strong />
                      {data.cost.per_person?.mid != null ? <KV k="每人" v={band(data.cost.per_person)} /> : null}
                    </Card>
                  </>
                )}
              </>
            )}

            {section === 'prep' && (
              <>
              {effectiveChecklist.length > 0 && (
                <>
                  <SectionTitle
                    right={totalCount ? (
                      <Text style={s.subSmall}>
                        {doneCount}/{totalCount} 完成{overdueCount ? ` · ${overdueCount} 逾期` : ''}
                      </Text>
                    ) : undefined}
                  >
                    行前清單
                  </SectionTitle>
                  <Card style={{ paddingVertical: 6 }}>
                    {effectiveChecklist.map((item) => (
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
                {effectiveChecklist.length === 0 ? (
                  <Empty icon="checkmark-done-outline" title="沒有待辦" sub="行前清單都做完了。" />
                ) : null}
              </>
            )}
          </ScrollView>
          </>
        )}
      </View>
      {adding && effectiveLedger && t ? (
        <AddExpenseSheet
          tripId={tripId}
          departDate={t.depart_date}
          returnDate={t.return_date}
          ledger={effectiveLedger}
          onClose={() => setAdding(false)}
          onSaved={() => { setAdding(false); refresh(); }}
        />
      ) : null}
    </Modal>
  );
}

export default function TripsScreen() {
  // 已結束的也列（回來之後還要對帳），但分在最後一組。
  const { data, error, loading, refreshing, isOffline, cachedAt, refresh } =
    useFetch<{ trips: Trip[] }>('/api/trips?include_past=true', [], { cacheKey: 'trips_list' });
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
        <PageHead eyebrow="TRIPS" title="我的旅程" copy="每一趟的倒數、行程快取、行前清單與離線記帳。" />
        <OfflineBanner isOffline={isOffline} cachedAt={cachedAt} onRetry={refresh} />
        {trips.length === 0 ? (
          <Empty icon="briefcase-outline" title="還沒有旅程" sub="從追蹤的機票建一趟旅程，行前清單和費用預估會自動長出來。" />
        ) : (
          <>
            {trips.filter((t) => t.phase !== 'done').map((t) => (
              <TripCard key={t.id} t={t} onPress={() => setOpenId(t.id)} />
            ))}
            {trips.some((t) => t.phase === 'done') ? <SectionTitle>已結束</SectionTitle> : null}
            {trips.filter((t) => t.phase === 'done').map((t) => (
              <TripCard key={t.id} t={t} onPress={() => setOpenId(t.id)} />
            ))}
          </>
        )}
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
  itinRow: {
    flexDirection: 'row', gap: 10, paddingVertical: 6,
    borderTopWidth: StyleSheet.hairlineWidth, borderTopColor: color.line,
  },
  itinTime: {
    color: color.muted, fontSize: 12.5, fontWeight: '700', width: 44,
    fontVariant: ['tabular-nums'], marginTop: 2,
  },
  segBar: {
    paddingHorizontal: space(4), paddingVertical: space(2), backgroundColor: color.surface,
    borderBottomWidth: StyleSheet.hairlineWidth, borderBottomColor: color.line,
  },
  nextTitle: { color: color.ink, fontSize: 17, fontWeight: '800' },
  weatherLine: { color: color.inkSoft, fontSize: 13.5, lineHeight: 20, marginTop: space(3) },
  nextLine: { color: color.inkSoft, fontSize: 14, marginTop: 6, lineHeight: 20 },
  nextBtn: {
    alignSelf: 'flex-start', marginTop: space(3), backgroundColor: color.accent,
    paddingHorizontal: 16, paddingVertical: 10, borderRadius: 999,
  },
  nextBtnText: { color: '#fff', fontSize: 14, fontWeight: '800' },
});
