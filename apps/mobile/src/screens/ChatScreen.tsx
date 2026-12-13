import { Ionicons } from '@expo/vector-icons';
import React, { useEffect, useRef, useState } from 'react';
import {
  ActivityIndicator, KeyboardAvoidingView, Platform, ScrollView,
  StyleSheet, Text, TextInput, View,
} from 'react-native';
import { api, getApiBase, hydrateServerUrl } from '../api';
import { PressScale } from '../components/ui';
import { readCache, writeCache } from '../offline';
import { SseEvent, parseSseBuffer } from '../offlineLogic';
import { color, space } from '../theme';

type ActionPill = { label?: string; type?: string; tool?: string };
type Msg = { role: 'user' | 'assistant'; content: string; actions?: ActionPill[] };

type StreamStep = {
  id: string;
  label: string;
  done: boolean;
};

// 後端回覆帶少量 markdown（**粗體**、`code`）；原生 Text 不解析，直接拿掉記號
function plain(text: string): string {
  return text.replace(/\*\*([^*]+)\*\*/g, '$1').replace(/`([^`]+)`/g, '$1');
}

const SUGGESTIONS = [
  '今天有什麼值得出手的？',
  '幫我追 TPE 到東京 12 月的來回票',
  '日圓現在換划算嗎？',
  '京都那趟還缺什麼沒準備？',
];

async function streamChatRequest(
  baseUrl: string,
  message: string,
  onEvent: (ev: SseEvent) => void,
): Promise<{ supported: boolean }> {
  const url = `${baseUrl}/api/chat/stream`;
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), 120000);
  try {
    const res = await fetch(url, {
      method: 'POST',
      signal: ctrl.signal,
      headers: {
        'Content-Type': 'application/json',
        Accept: 'text/event-stream',
      },
      body: JSON.stringify({ message }),
    });
    if (res.status === 404 || res.status === 405 || res.status === 501) {
      return { supported: false };
    }
    if (!res.ok) {
      let detail = `HTTP ${res.status}`;
      try {
        const body = await res.json();
        if (body?.detail) detail = String(body.detail);
      } catch {}
      throw new Error(detail);
    }

    const reader = (res as any)?.body?.getReader?.();
    if (reader) {
      const decoder = new TextDecoder();
      let buf = '';
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        const parsed = parseSseBuffer(buf);
        buf = parsed.rest;
        for (const ev of parsed.events) onEvent(ev);
      }
      if (buf.trim()) {
        const tail = parseSseBuffer(`${buf}\n\n`);
        for (const ev of tail.events) onEvent(ev);
      }
      return { supported: true };
    }

    // Fallback for environments where fetch response.body is a full text payload or XHR is needed.
    const text = await res.text();
    const parsed = parseSseBuffer(text.endsWith('\n\n') ? text : `${text}\n\n`);
    for (const ev of parsed.events) onEvent(ev);
    const ctype = res.headers?.get?.('content-type')?.toLowerCase() || '';
    return { supported: parsed.events.length > 0 || ctype.includes('text/event-stream') };
  } finally {
    clearTimeout(timer);
  }
}

export default function ChatScreen() {
  const [msgs, setMsgs] = useState<Msg[]>([]);
  const [input, setInput] = useState('');
  const [sending, setSending] = useState(false);
  const [streamStatus, setStreamStatus] = useState<string | null>(null);
  const [streamSteps, setStreamSteps] = useState<StreamStep[]>([]);
  const [streamDraft, setStreamDraft] = useState('');
  const [error, setError] = useState<string | null>(null);
  const scrollRef = useRef<ScrollView>(null);

  useEffect(() => {
    let alive = true;
    readCache<Msg[]>('chat_history').then((cached) => {
      if (alive && cached?.data?.length) {
        setMsgs((prev) => (prev.length ? prev : cached.data));
      }
    });
    api.get<Msg[]>('/api/chat/history?limit=50')
      .then((rows) => {
        const cleaned = rows.filter((r) => r.role === 'user' || r.role === 'assistant');
        if (alive) setMsgs(cleaned);
        writeCache('chat_history', cleaned).catch(() => {});
      })
      .catch(() => {});
    return () => { alive = false; };
  }, []);

  const scrollDown = () => setTimeout(() => scrollRef.current?.scrollToEnd({ animated: true }), 80);

  const send = async (text?: string) => {
    const message = (text ?? input).trim();
    if (!message || sending) return;
    setInput('');
    setError(null);
    setStreamStatus('連線中…');
    setStreamSteps([]);
    setStreamDraft('');
    setMsgs((m) => [...m, { role: 'user', content: message }]);
    setSending(true);
    scrollDown();

    try {
      await hydrateServerUrl();
      let donePayload: { reply?: string; actions?: ActionPill[] } | null = null;
      let streamError: string | null = null;
      let accumulatedDelta = '';
      const collectedActions: ActionPill[] = [];

      const handleEvent = (ev: SseEvent) => {
        const payload = (ev.data && typeof ev.data === 'object' ? ev.data : {}) as Record<string, any>;
        if (ev.event === 'status') {
          const label = String(payload.label || payload.message || payload.status || '思考中…');
          setStreamStatus(label);
          setStreamSteps((prev) => {
            if (prev.some((p) => p.label === label)) return prev;
            return [...prev, { id: `${prev.length}:${label}`, label, done: false }];
          });
        } else if (ev.event === 'tool_done') {
          const label = String(payload.label || payload.tool || '完成查詢');
          collectedActions.push({ label, type: payload.tool || payload.type });
          setStreamSteps((prev) => {
            let matched = false;
            const updated = prev.map((p) => {
              if (!matched && !p.done && (p.label === label || (payload.tool && p.label.includes(payload.tool)))) {
                matched = true;
                return { ...p, done: true };
              }
              return p;
            });
            return matched ? updated : [...updated, { id: `done:${updated.length}:${label}`, label, done: true }];
          });
        } else if (ev.event === 'delta') {
          const chunk = String(payload.text ?? payload.delta ?? payload.content ?? '');
          if (chunk) {
            accumulatedDelta += chunk;
            setStreamDraft(accumulatedDelta);
            scrollDown();
          }
        } else if (ev.event === 'done') {
          donePayload = {
            reply: String(payload.reply ?? accumulatedDelta),
            actions: Array.isArray(payload.actions) ? payload.actions : collectedActions,
          };
        } else if (ev.event === 'error') {
          streamError = String(payload.error || payload.detail || payload.message || '串流失敗');
        }
      };

      const { supported } = await streamChatRequest(getApiBase(), message, handleEvent);
      if (streamError) {
        throw new Error(streamError);
      }

      if (supported) {
        if (donePayload) {
          const dp = donePayload as { reply?: string; actions?: ActionPill[] };
          setMsgs((m) => {
            const next: Msg[] = [
              ...m,
              { role: 'assistant', content: dp.reply || accumulatedDelta, actions: dp.actions },
            ];
            writeCache('chat_history', next).catch(() => {});
            return next;
          });
        } else if (accumulatedDelta) {
          setMsgs((m) => {
            const next: Msg[] = [
              ...m,
              { role: 'assistant', content: accumulatedDelta, actions: collectedActions },
            ];
            writeCache('chat_history', next).catch(() => {});
            return next;
          });
        } else {
          throw new Error('串流意外中斷，未收到完成訊息');
        }
      } else {
        // Fallback to synchronous POST /api/chat only when SSE endpoint is absent
        const res = await api.post<{ reply: string; actions?: Msg['actions'] }>('/api/chat', { message }, 120000);
        setMsgs((m) => {
          const next: Msg[] = [...m, { role: 'assistant', content: res.reply, actions: res.actions }];
          writeCache('chat_history', next).catch(() => {});
          return next;
        });
      }
    } catch (e: any) {
      setError(e?.message || '傳送失敗，請再試一次');
      setMsgs((m) => m.slice(0, -1));
      setInput(message);
    } finally {
      setSending(false);
      setStreamStatus(null);
      setStreamSteps([]);
      setStreamDraft('');
      scrollDown();
    }
  };

  const newSession = async () => {
    try {
      await api.post('/api/chat/session');
      setMsgs([]);
      writeCache('chat_history', []).catch(() => {});
    } catch {}
  };

  return (
    <KeyboardAvoidingView
      style={{ flex: 1 }}
      behavior={Platform.OS === 'ios' ? 'padding' : undefined}
      keyboardVerticalOffset={0}
    >
      <View style={s.head}>
        <View>
          <Text style={s.eyebrow}>ASSISTANT</Text>
          <Text style={s.title}>AI 助理</Text>
        </View>
        <PressScale onPress={newSession} style={s.newChatBtn}>
          <Ionicons name="add-circle-outline" size={16} color={color.accent} />
          <Text style={s.newChat}>新對話</Text>
        </PressScale>
      </View>

      <ScrollView
        ref={scrollRef}
        style={{ flex: 1 }}
        contentContainerStyle={{ paddingVertical: space(3), paddingHorizontal: space(4), gap: 10 }}
        onContentSizeChange={() => scrollRef.current?.scrollToEnd({ animated: false })}
      >
        {msgs.length === 0 && (
          <View style={s.introBox}>
            <View style={s.introIcon}>
              <Ionicons name="sparkles" size={26} color={color.accent} />
            </View>
            <Text style={s.introTitle}>問我機票、住宿、匯率的任何事</Text>
            <Text style={s.introSub}>我可以直接幫你查價、加追蹤、看行程 — 跟網頁版共用同一套資料。</Text>
            <View style={{ gap: 8, marginTop: 14, alignSelf: 'stretch' }}>
              {SUGGESTIONS.map((q) => (
                <PressScale key={q} onPress={() => send(q)} style={s.suggest}>
                  <Text style={s.suggestText}>{q}</Text>
                </PressScale>
              ))}
            </View>
          </View>
        )}
        {msgs.map((m, i) => (
          <View key={i} style={[s.bubble, m.role === 'user' ? s.bubbleUser : s.bubbleBot]}>
            <Text style={[s.bubbleText, m.role === 'user' && { color: '#fff' }]}>{plain(m.content)}</Text>
            {m.actions?.length ? (
              <View style={s.actionsWrap}>
                {m.actions.map((a, j) => (
                  <View key={j} style={s.actionPill}>
                    <Ionicons name="flash" size={12} color={color.accent} />
                    <Text style={s.actionText}>{a.label || a.type}</Text>
                  </View>
                ))}
              </View>
            ) : null}
          </View>
        ))}
        {sending && (
          <View style={[s.bubble, s.bubbleBot, { gap: 8 }]}>
            <View style={{ flexDirection: 'row', gap: 8, alignItems: 'center' }}>
              <ActivityIndicator size="small" color={color.accent} />
              <Text style={{ color: color.muted, fontSize: 13, fontWeight: '600' }}>
                {streamStatus || '思考中，可能會查價，稍等…'}
              </Text>
            </View>
            {streamSteps.length > 0 ? (
              <View style={s.actionsWrap}>
                {streamSteps.map((st) => (
                  <View key={st.id} style={s.actionPill}>
                    <Ionicons
                      name={st.done ? 'checkmark-circle' : 'ellipsis-horizontal'}
                      size={12}
                      color={st.done ? color.good : color.accent}
                    />
                    <Text style={[s.actionText, st.done && { color: color.good }]}>{st.label}</Text>
                  </View>
                ))}
              </View>
            ) : null}
            {streamDraft ? (
              <Text style={s.bubbleText}>{plain(streamDraft)}</Text>
            ) : null}
          </View>
        )}
        {error && <Text style={s.error}>{error}</Text>}
      </ScrollView>

      <View style={s.inputBar}>
        <TextInput
          style={s.input}
          value={input}
          onChangeText={setInput}
          placeholder="例如：幫我追 TPE 到大阪 1 月的票"
          placeholderTextColor={color.faint}
          multiline
          editable={!sending}
          onSubmitEditing={() => send()}
        />
        <PressScale
          onPress={() => send()}
          disabled={sending || !input.trim()}
          style={s.sendBtn}
        >
          <Ionicons name="send" size={17} color="#fff" style={{ marginLeft: -2 }} />
        </PressScale>
      </View>
    </KeyboardAvoidingView>
  );
}

const s = StyleSheet.create({
  head: {
    flexDirection: 'row', justifyContent: 'space-between', alignItems: 'flex-end',
    paddingHorizontal: space(5), paddingTop: space(3), paddingBottom: space(3),
    borderBottomWidth: StyleSheet.hairlineWidth, borderBottomColor: color.line,
  },
  eyebrow: { color: color.muted, fontSize: 11.5, fontWeight: '800', letterSpacing: 1.6 },
  title: { color: color.ink, fontSize: 28, fontWeight: '800', marginTop: 2 },
  newChatBtn: { flexDirection: 'row', alignItems: 'center', gap: 4, paddingBottom: 6 },
  newChat: { color: color.accent, fontSize: 14, fontWeight: '700' },
  introBox: { alignItems: 'center', paddingTop: space(8), paddingHorizontal: space(4) },
  introIcon: {
    width: 56, height: 56, borderRadius: 28, backgroundColor: color.accentSoft,
    alignItems: 'center', justifyContent: 'center',
  },
  introTitle: { color: color.ink, fontSize: 17, fontWeight: '800', marginTop: 10 },
  introSub: { color: color.muted, fontSize: 13.5, textAlign: 'center', lineHeight: 20, marginTop: 6 },
  suggest: {
    backgroundColor: color.surface, borderRadius: 14, paddingVertical: 12, paddingHorizontal: 16,
    borderWidth: StyleSheet.hairlineWidth, borderColor: color.line,
  },
  suggestText: { color: color.inkSoft, fontSize: 14.5, fontWeight: '600' },
  bubble: { maxWidth: '86%', borderRadius: 18, paddingVertical: 10, paddingHorizontal: 14 },
  bubbleUser: { alignSelf: 'flex-end', backgroundColor: color.navy, borderBottomRightRadius: 6 },
  bubbleBot: {
    alignSelf: 'flex-start', backgroundColor: color.surface, borderBottomLeftRadius: 6,
    borderWidth: StyleSheet.hairlineWidth, borderColor: color.line,
  },
  bubbleText: { color: color.ink, fontSize: 15, lineHeight: 22 },
  actionsWrap: { flexDirection: 'row', flexWrap: 'wrap', gap: 6, marginTop: 4 },
  actionPill: {
    flexDirection: 'row', alignItems: 'center', gap: 4,
    backgroundColor: color.accentSoft, borderRadius: 999, paddingHorizontal: 10, paddingVertical: 5,
  },
  actionText: { color: color.accent, fontSize: 12, fontWeight: '700' },
  error: { color: color.danger, fontSize: 13, textAlign: 'center', marginTop: 6 },
  inputBar: {
    flexDirection: 'row', alignItems: 'flex-end', gap: 10,
    paddingHorizontal: space(4), paddingTop: space(2.5), paddingBottom: space(2.5),
    backgroundColor: color.surface,
    borderTopWidth: StyleSheet.hairlineWidth, borderTopColor: color.line,
  },
  input: {
    flex: 1, minHeight: 40, maxHeight: 110,
    backgroundColor: color.bg, borderRadius: 20,
    paddingHorizontal: 16, paddingTop: 10, paddingBottom: 10,
    color: color.ink, fontSize: 15,
  },
  sendBtn: {
    width: 40, height: 40, borderRadius: 20, backgroundColor: color.accent,
    alignItems: 'center', justifyContent: 'center',
  },
});
