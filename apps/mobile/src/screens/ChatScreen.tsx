import { Ionicons } from '@expo/vector-icons';
import React, { useEffect, useRef, useState } from 'react';
import {
  ActivityIndicator, KeyboardAvoidingView, Platform, ScrollView,
  StyleSheet, Text, TextInput, View,
} from 'react-native';
import { api } from '../api';
import { PressScale } from '../components/ui';
import { color, space } from '../theme';

type Msg = { role: 'user' | 'assistant'; content: string; actions?: { label?: string; type?: string }[] };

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

export default function ChatScreen() {
  const [msgs, setMsgs] = useState<Msg[]>([]);
  const [input, setInput] = useState('');
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const scrollRef = useRef<ScrollView>(null);

  useEffect(() => {
    api.get<Msg[]>('/api/chat/history?limit=50')
      .then((rows) => setMsgs(rows.filter((r) => r.role === 'user' || r.role === 'assistant')))
      .catch(() => {});
  }, []);

  const scrollDown = () => setTimeout(() => scrollRef.current?.scrollToEnd({ animated: true }), 80);

  const send = async (text?: string) => {
    const message = (text ?? input).trim();
    if (!message || sending) return;
    setInput('');
    setError(null);
    setMsgs((m) => [...m, { role: 'user', content: message }]);
    setSending(true);
    scrollDown();
    try {
      const res = await api.post<{ reply: string; actions?: Msg['actions'] }>('/api/chat', { message }, 120000);
      setMsgs((m) => [...m, { role: 'assistant', content: res.reply, actions: res.actions }]);
    } catch (e: any) {
      setError(e?.message || '傳送失敗，請再試一次');
      setMsgs((m) => m.slice(0, -1));
      setInput(message);
    } finally {
      setSending(false);
      scrollDown();
    }
  };

  const newSession = async () => {
    try {
      await api.post('/api/chat/session');
      setMsgs([]);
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
          <View style={[s.bubble, s.bubbleBot, { flexDirection: 'row', gap: 8, alignItems: 'center' }]}>
            <ActivityIndicator size="small" color={color.accent} />
            <Text style={{ color: color.muted, fontSize: 13 }}>思考中，可能會查價，稍等…</Text>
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
  actionsWrap: { flexDirection: 'row', flexWrap: 'wrap', gap: 6, marginTop: 8 },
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
