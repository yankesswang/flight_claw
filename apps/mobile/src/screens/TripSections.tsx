// 旅程詳情的三塊：住宿與訂位、花費帳本、行事曆，以及離線橫幅共用元件。
//
// 手機版的分工跟網頁版不同：住宿與訂位在出發前用電腦填（表單長、要查 Google），
// 手機只看；**帳本可以直接記** —— 吃完拉麵當下就記，回到旅館才補就會漏。
// 離線時記帳會帶 client_ref 排入本機佇列，連上網後冪等自動同步。
import { Ionicons } from '@expo/vector-icons';
import React, { useRef, useState } from 'react';
import {
  ActivityIndicator, Alert, KeyboardAvoidingView, Linking, Modal, Platform, ScrollView,
  StyleSheet, Text, TextInput, View,
} from 'react-native';
import { api, getApiBase, isNetworkError, syncOfflineQueue, useOfflineQueue } from '../api';
import { Card, KV, PressScale, SectionTitle } from '../components/ui';
import { shortDate, twd } from '../format';
import { enqueueOfflineMutation } from '../offline';
import { formatCachedAge, generateClientRef } from '../offlineLogic';
import { color, radius, space } from '../theme';

// ---------- 離線快取與同步狀態橫幅 ----------

export function OfflineBanner({
  isOffline,
  cachedAt,
  onRetry,
}: {
  isOffline?: boolean;
  cachedAt?: string | null;
  onRetry?: () => void;
}) {
  const { pendingCount, syncing, syncNow } = useOfflineQueue();
  if (!isOffline && pendingCount === 0) return null;

  const handleSync = async () => {
    const res = await syncNow();
    if (res.flushed > 0 && onRetry) {
      onRetry();
    } else if (res.remaining > 0) {
      Alert.alert('同步尚未完成', `仍有 ${res.remaining} 筆離線操作待連線後同步。`);
    }
  };

  return (
    <View style={s.offlineBanner}>
      <Ionicons
        name={isOffline ? 'cloud-offline-outline' : 'cloud-upload-outline'}
        size={16}
        color={isOffline ? color.warn : color.accent}
      />
      <View style={{ flex: 1 }}>
        <Text style={s.offlineTitle}>
          {isOffline
            ? `離線模式（顯示${formatCachedAge(cachedAt)}資料）`
            : `有 ${pendingCount} 筆離線操作待同步`}
        </Text>
        {isOffline && pendingCount > 0 ? (
          <Text style={s.offlineSub}>另有 {pendingCount} 筆待同步記帳／勾選</Text>
        ) : null}
      </View>
      {pendingCount > 0 ? (
        <PressScale onPress={handleSync} disabled={syncing} style={s.syncBtn}>
          {syncing ? (
            <ActivityIndicator size="small" color="#fff" />
          ) : (
            <Text style={s.syncBtnText}>立即同步</Text>
          )}
        </PressScale>
      ) : onRetry ? (
        <PressScale onPress={onRetry} style={s.retryChip}>
          <Text style={s.retryChipText}>重試</Text>
        </PressScale>
      ) : null}
    </View>
  );
}

// ---------- 型別（對應 /api/trips/{id} 的 stays / reservations / ledger）----------

export type Stay = {
  id: number; name: string; checkin_date: string; checkout_date: string; nights: number;
  checkin_time?: string | null; confirmation?: string | null; free_cancel_until?: string | null;
  located: boolean; price_twd?: number | null;
};

export type Reservation = {
  id: number; kind: string; kind_label: string; title: string; date?: string | null;
  time?: string | null; from_name?: string | null; to_name?: string | null;
  location?: string | null; confirmation?: string | null; status: string;
};

export type Coverage = { nights: number; covered: number; gaps: string[] } | null;

export type Expense = {
  id: number; spent_on?: string | null; category: string; category_label: string; title: string;
  amount: number; currency: string; amount_twd: number; paid_by?: string | null;
  client_ref?: string | null; pending?: boolean; pending_fx?: boolean;
};

export type Ledger = {
  total_twd: number; booked_twd: number; spent_twd: number; planned_twd?: number | null;
  plan: { key: string; label: string; planned: number; actual: number; delta: number }[];
  expenses: Expense[];
  travelers: string[];
  categories: Record<string, string>;
  settlement?: {
    transfers: { from: string; to: string; amount: number }[];
    skipped: number;
  } | null;
};

const RES_ICON: Record<string, keyof typeof Ionicons.glyphMap> = {
  flight: 'airplane-outline', train: 'train-outline', bus: 'bus-outline', ferry: 'boat-outline',
  car: 'car-outline', taxi: 'car-outline', restaurant: 'restaurant-outline', activity: 'ticket-outline',
  other: 'bookmark-outline',
};

// ---------- 住宿與訂位 ----------

export function StaysSection({ stays, coverage, reservations }: {
  stays: Stay[]; coverage: Coverage; reservations: Reservation[];
}) {
  const live = reservations.filter((r) => r.status !== 'cancelled');
  if (!stays.length && !live.length) return null;
  const gaps = coverage?.gaps ?? [];
  return (
    <>
      <SectionTitle
        right={coverage && coverage.nights ? (
          <Text style={[s.note, gaps.length > 0 && stays.length > 0 && { color: color.danger }]}>
            {coverage.covered}/{coverage.nights} 晚已訂
          </Text>
        ) : undefined}
      >
        住宿與訂位
      </SectionTitle>
      <Card style={{ paddingVertical: 4 }}>
        {stays.map((st) => (
          <View key={`s${st.id}`} style={s.row}>
            <Ionicons name="bed-outline" size={18} color={color.muted} style={s.rowIcon} />
            <View style={{ flex: 1 }}>
              <Text style={s.rowTitle}>{st.name}</Text>
              <Text style={s.note}>
                {shortDate(st.checkin_date)} → {shortDate(st.checkout_date)} · {st.nights} 晚
                {st.checkin_time ? ` · 入住 ${st.checkin_time}` : ''}
              </Text>
              {st.confirmation ? <Text style={s.note}>確認碼 {st.confirmation}</Text> : null}
              {st.free_cancel_until ? <Text style={s.note}>免費取消到 {st.free_cancel_until}</Text> : null}
            </View>
          </View>
        ))}
        {live.map((r) => (
          <View key={`r${r.id}`} style={s.row}>
            <Ionicons name={RES_ICON[r.kind] || 'bookmark-outline'} size={18} color={color.muted} style={s.rowIcon} />
            <View style={{ flex: 1 }}>
              <Text style={s.rowTitle}>
                {r.title}
                {r.status === 'pending' ? <Text style={{ color: color.danger }}>（待確認）</Text> : null}
              </Text>
              <Text style={s.note}>
                {[r.date ? `${shortDate(r.date)}${r.time ? ` ${r.time}` : ''}` : '還沒填時間',
                  r.from_name || r.to_name ? `${r.from_name || '?'} → ${r.to_name || '?'}` : r.location,
                  r.confirmation ? `確認碼 ${r.confirmation}` : null].filter(Boolean).join(' · ')}
              </Text>
            </View>
          </View>
        ))}
      </Card>
    </>
  );
}

// ---------- 花費帳本 ----------

export function LedgerSection({ ledger, onAdd, onChanged }: {
  ledger: Ledger; onAdd: () => void; onChanged: () => void;
}) {
  const remove = (e: Expense) => {
    if (e.pending || e.id < 0) {
      Alert.alert('待同步項目', '這筆花費仍在離線佇列中，連線後會自動送出並取得正式編號。');
      return;
    }
    Alert.alert('刪除這筆？', `${e.title} ${twd(e.amount_twd)}`, [
      { text: '取消', style: 'cancel' },
      {
        text: '刪除', style: 'destructive',
        onPress: async () => {
          try {
            await api.del(`/api/trips/expenses/${e.id}`);
            onChanged();
          } catch (err: any) {
            Alert.alert('刪除失敗', err?.message || '連線失敗');
          }
        },
      },
    ]);
  };
  const transfers = ledger.settlement?.transfers ?? [];
  return (
    <>
      <SectionTitle right={
        <PressScale onPress={onAdd} style={s.addBtn}>
          <Ionicons name="add" size={16} color="#fff" />
          <Text style={s.addText}>記一筆</Text>
        </PressScale>
      }>
        花費帳本
      </SectionTitle>
      <Card>
        <View style={s.totals}>
          <View><Text style={s.totK}>實花</Text><Text style={s.totV}>{twd(ledger.total_twd)}</Text></View>
          <View><Text style={s.totK}>已訂</Text><Text style={s.totSmall}>{twd(ledger.booked_twd)}</Text></View>
          <View><Text style={s.totK}>記帳</Text><Text style={s.totSmall}>{twd(ledger.spent_twd)}</Text></View>
        </View>
        {ledger.plan.filter((p) => p.planned && p.actual).map((p) => (
          <KV key={p.key} k={`${p.label}（預估 ${twd(p.planned)}）`}
            v={`${twd(p.actual)}  ${p.delta > 0 ? '+' : p.delta < 0 ? '−' : ''}${twd(Math.abs(p.delta))}`} />
        ))}
        {transfers.length > 0 && (
          <View style={{ marginTop: space(2) }}>
            {transfers.map((t, i) => (
              <KV key={i} k={`${t.from} → ${t.to}`} v={twd(t.amount)} strong />
            ))}
          </View>
        )}
        {ledger.settlement && ledger.settlement.skipped > 0 ? (
          <Text style={s.note}>{ledger.settlement.skipped} 筆沒記誰付的，沒有進分帳。</Text>
        ) : null}
      </Card>
      {ledger.expenses.length > 0 && (
        <Card style={{ paddingVertical: 4 }}>
          {ledger.expenses.map((e) => (
            <PressScale key={e.client_ref || e.id} onPress={() => remove(e)} style={s.row} haptic={false}>
              <View style={{ flexDirection: 'row', gap: 10 }}>
                <Text style={s.date}>{e.spent_on ? e.spent_on.slice(5).replace('-', '/') : '—'}</Text>
                <View style={{ flex: 1 }}>
                  <View style={{ flexDirection: 'row', alignItems: 'center', gap: 6 }}>
                    <Text style={s.rowTitle}>{e.title}</Text>
                    {e.pending ? (
                      <View style={s.pendingPill}>
                        <Text style={s.pendingText}>待同步</Text>
                      </View>
                    ) : null}
                  </View>
                  <Text style={s.note}>{e.category_label}{e.paid_by ? ` · ${e.paid_by} 付` : ''}</Text>
                </View>
                <View style={{ alignItems: 'flex-end' }}>
                  <Text style={s.amount}>
                    {e.pending_fx || (e.pending && e.currency !== 'TWD') ? '待換算' : twd(e.amount_twd)}
                  </Text>
                  {e.currency !== 'TWD' ? (
                    <Text style={s.note}>{e.currency} {e.amount.toLocaleString('en-US')}</Text>
                  ) : null}
                </View>
              </View>
            </PressScale>
          ))}
          <Text style={[s.note, { paddingVertical: 8 }]}>點一筆可以刪除。離線記帳會標記「待同步」並自動送出。</Text>
        </Card>
      )}
    </>
  );
}

// ---------- 記一筆（支援離線佇列 + client_ref 冪等）----------

const QUICK_CURRENCIES = ['TWD', 'JPY', 'KRW', 'USD', 'EUR', 'THB'];
const QUICK_CATEGORIES = ['food', 'transport', 'activity', 'shopping', 'other'];

function todayIso() {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}

export function AddExpenseSheet({ tripId, departDate, returnDate, ledger, onClose, onSaved }: {
  tripId: string; departDate: string; returnDate?: string | null; ledger: Ledger;
  onClose: () => void; onSaved: () => void;
}) {
  // 預設幣別：上一筆用的。在日本記第二筆的時候，沒有人想再選一次日圓。
  const last = ledger.expenses[0];
  const [title, setTitle] = useState('');
  const [amount, setAmount] = useState('');
  const [currency, setCurrency] = useState(last?.currency || 'TWD');
  const [category, setCategory] = useState('food');
  const [paidBy, setPaidBy] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const clientRefRef = useRef(generateClientRef('exp'));
  const currencies = QUICK_CURRENCIES.includes(currency) ? QUICK_CURRENCIES : [currency, ...QUICK_CURRENCIES];
  const today = todayIso();
  const spentOn = today >= departDate && today <= (returnDate || departDate) ? today : departDate;

  const save = async () => {
    const value = Number(amount.replace(/,/g, ''));
    if (!title.trim() || !(value > 0)) {
      Alert.alert('還差一點', '要有名字跟大於 0 的金額。');
      return;
    }
    setSaving(true);
    const payload = {
      title: title.trim(),
      amount: value,
      currency,
      category,
      spent_on: spentOn,
      ...(paidBy ? { paid_by: paidBy } : {}),
      client_ref: clientRefRef.current,
    };
    try {
      await api.post(`/api/trips/${encodeURIComponent(tripId)}/expenses`, payload);
      syncOfflineQueue().catch(() => {});
      onSaved();
    } catch (e: any) {
      if (isNetworkError(e)) {
        await enqueueOfflineMutation({
          kind: 'addExpense',
          client_ref: clientRefRef.current,
          payload: {
            tripId,
            ...payload,
          },
        });
        Alert.alert('已暫存離線記帳', '目前連不上伺服器，已將這筆花費排入同步佇列，連線後會自動送出。');
        onSaved();
        return;
      }
      Alert.alert('存不進去', e?.message || '連線失敗');
      setSaving(false);
    }
  };

  return (
    <Modal animationType="slide" presentationStyle="pageSheet" onRequestClose={onClose}>
      <KeyboardAvoidingView style={{ flex: 1, backgroundColor: color.bg }}
        behavior={Platform.OS === 'ios' ? 'padding' : undefined}>
        <View style={s.sheetHead}>
          <PressScale onPress={onClose}><Text style={s.cancel}>取消</Text></PressScale>
          <Text style={s.sheetTitle}>記一筆</Text>
          <PressScale onPress={save} disabled={saving}><Text style={s.done}>存好</Text></PressScale>
        </View>
        <ScrollView contentContainerStyle={{ padding: space(5), gap: space(4) }}
          keyboardShouldPersistTaps="handled">
          <TextInput style={s.input} value={title} onChangeText={setTitle} autoFocus
            placeholder="花在什麼（例：一蘭拉麵）" placeholderTextColor={color.faint} returnKeyType="next" />
          <TextInput style={[s.input, s.amountInput]} value={amount} onChangeText={setAmount}
            placeholder="金額" placeholderTextColor={color.faint} keyboardType="decimal-pad" />
          <Chips options={currencies.map((c) => ({ key: c, label: c }))} value={currency} onChange={setCurrency} />
          <Chips
            options={QUICK_CATEGORIES.map((k) => ({ key: k, label: ledger.categories[k] || k }))}
            value={category} onChange={setCategory} />
          {ledger.travelers.length > 0 && (
            <>
              <Text style={s.note}>誰付的（不選＝不記，不進分帳）</Text>
              <Chips options={ledger.travelers.map((n) => ({ key: n, label: n }))}
                value={paidBy || ''} onChange={(k) => setPaidBy(k === paidBy ? null : k)} />
            </>
          )}
          <Text style={s.note}>記在 {shortDate(spentOn)}。外幣用今天的匯率換成台幣後固定下來；離線時會先存在手機裡。</Text>
        </ScrollView>
      </KeyboardAvoidingView>
    </Modal>
  );
}

function Chips({ options, value, onChange }: {
  options: { key: string; label: string }[]; value: string; onChange: (k: string) => void;
}) {
  return (
    <View style={s.chips}>
      {options.map((o) => {
        const active = o.key === value;
        return (
          <PressScale key={o.key} onPress={() => onChange(o.key)} style={[s.chip, active && s.chipActive]}>
            <Text style={[s.chipText, active && s.chipTextActive]}>{o.label}</Text>
          </PressScale>
        );
      })}
    </View>
  );
}

// ---------- 行事曆 ----------
//
// 打開 webcal:// 連結，iOS 會直接跳出「訂閱行事曆」。網址的主機是 getApiBase() ——
// 開發時是區網 IP，出國設定 Tailscale 後就是遠端主機位址。

export function CalendarButton({ tripId }: { tripId: string }) {
  const subscribe = async () => {
    const url = `${getApiBase().replace(/^https?:/, 'webcal:')}/api/trips/${encodeURIComponent(tripId)}/calendar.ics`;
    try {
      await Linking.openURL(url);
    } catch {
      Alert.alert('打不開行事曆', `請手動在行事曆加入訂閱：\n${url}`);
    }
  };
  return (
    <Card onPress={subscribe}>
      <View style={{ flexDirection: 'row', alignItems: 'center', gap: 10 }}>
        <Ionicons name="calendar-outline" size={20} color={color.accent} />
        <View style={{ flex: 1 }}>
          <Text style={s.rowTitle}>訂閱到行事曆</Text>
          <Text style={s.note}>航班、住宿、訂位、排好的行程與待辦。之後改了會自己更新。</Text>
        </View>
        <Ionicons name="chevron-forward" size={18} color={color.faint} />
      </View>
    </Card>
  );
}

const s = StyleSheet.create({
  offlineBanner: {
    flexDirection: 'row', alignItems: 'center', gap: 10,
    marginHorizontal: space(4), marginBottom: space(3),
    paddingHorizontal: space(3.5), paddingVertical: space(2.5),
    borderRadius: radius.inner, backgroundColor: color.warnSoft,
    borderWidth: 1, borderColor: '#FDE68A',
  },
  offlineTitle: { color: color.ink, fontSize: 12.5, fontWeight: '700' },
  offlineSub: { color: color.muted, fontSize: 11.5, marginTop: 1 },
  syncBtn: {
    backgroundColor: color.accent, borderRadius: radius.chip,
    paddingHorizontal: 12, paddingVertical: 6, minWidth: 68, alignItems: 'center',
  },
  syncBtnText: { color: '#fff', fontSize: 12, fontWeight: '800' },
  retryChip: {
    backgroundColor: color.surface, borderRadius: radius.chip,
    borderWidth: StyleSheet.hairlineWidth, borderColor: color.line,
    paddingHorizontal: 10, paddingVertical: 5,
  },
  retryChipText: { color: color.ink, fontSize: 12, fontWeight: '700' },
  pendingPill: {
    backgroundColor: color.warnSoft, borderRadius: 6,
    paddingHorizontal: 6, paddingVertical: 2,
  },
  pendingText: { color: color.warn, fontSize: 10.5, fontWeight: '800' },
  row: { paddingVertical: 10, flexDirection: 'row', gap: 10 },
  rowIcon: { marginTop: 1 },
  rowTitle: { color: color.ink, fontSize: 14.5, fontWeight: '700', lineHeight: 20 },
  note: { color: color.faint, fontSize: 12, marginTop: 3, lineHeight: 17 },
  date: { color: color.muted, fontSize: 12, fontWeight: '700', width: 40, marginTop: 2 },
  amount: { color: color.ink, fontSize: 14.5, fontWeight: '800' },
  totals: { flexDirection: 'row', gap: space(5), alignItems: 'flex-end', marginBottom: space(2) },
  totK: { color: color.faint, fontSize: 11.5, fontWeight: '700' },
  totV: { color: color.ink, fontSize: 22, fontWeight: '800', marginTop: 2 },
  totSmall: { color: color.muted, fontSize: 14, fontWeight: '700', marginTop: 2 },
  addBtn: {
    flexDirection: 'row', alignItems: 'center', gap: 2, backgroundColor: color.accent,
    borderRadius: radius.chip, paddingHorizontal: 12, paddingVertical: 6,
  },
  addText: { color: '#fff', fontSize: 13, fontWeight: '800' },
  sheetHead: {
    flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center',
    paddingHorizontal: space(5), paddingVertical: space(4),
    borderBottomWidth: StyleSheet.hairlineWidth, borderBottomColor: color.line,
    backgroundColor: color.surface,
  },
  sheetTitle: { color: color.ink, fontSize: 17, fontWeight: '800' },
  cancel: { color: color.muted, fontSize: 16, fontWeight: '600' },
  done: { color: color.accent, fontSize: 16, fontWeight: '800' },
  input: {
    backgroundColor: color.surface, borderRadius: radius.inner,
    borderWidth: StyleSheet.hairlineWidth, borderColor: color.line,
    paddingHorizontal: 16, paddingVertical: 12, color: color.ink, fontSize: 16,
  },
  amountInput: { fontSize: 24, fontWeight: '800' },
  chips: { flexDirection: 'row', flexWrap: 'wrap', gap: 8 },
  chip: {
    paddingHorizontal: 14, paddingVertical: 8, borderRadius: radius.chip,
    backgroundColor: color.surface, borderWidth: StyleSheet.hairlineWidth, borderColor: color.line,
  },
  chipActive: { backgroundColor: color.navy, borderColor: color.navy },
  chipText: { color: color.inkSoft, fontSize: 14, fontWeight: '700' },
  chipTextActive: { color: '#fff' },
});
