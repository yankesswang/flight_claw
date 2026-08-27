/* Per-route notification conditions — the editor for alert_rules.
 *
 * These lived as constants in scripts/daily_check.py: one global policy for
 * every route, changeable only by editing Python. A route you are watching for
 * one specific fare wants 「低於目標價才吵我」; a speculative one wants every
 * new low. The dialog also says where the notification goes and whether that
 * channel is currently working, because a rule that fires into a dead Telegram
 * bot is worse than no rule — it feels like coverage.
 */

async function openAlertEditor(flightId) {
  let data;
  try {
    const res = await fetch(`${API}/api/flights/${encodeURIComponent(flightId)}/alerts`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    data = await res.json();
  } catch (e) {
    toast(`讀取通知設定失敗：${e.message}`, 'error');
    return;
  }

  const rule = data.rule;
  const channel = data.channel;
  const channelLine = channel.configured
    ? `<span class="alert-channel ${channel.healthy ? 'ok' : 'bad'}">
         通知送到 ${escapeHtml(channel.label)}${channel.healthy ? '' : '（最近發送失敗，請到系統狀態頁檢查）'}
       </span>`
    : `<span class="alert-channel bad">尚未設定 Telegram，通知不會送出</span>`;

  const body = `
    <div class="alert-form">
      <label class="alert-row">
        <input type="checkbox" id="ar-target" ${rule.on_target ? 'checked' : ''}>
        <span><b>低於目標價</b><i>設定了目標價才有作用</i></span>
      </label>
      <label class="alert-row">
        <input type="checkbox" id="ar-drop-on" ${rule.on_drop_pct ? 'checked' : ''}>
        <span><b>單次下降超過</b>
          <input type="number" id="ar-drop" class="alert-num" min="1" max="90" step="1"
                 value="${rule.on_drop_pct ?? 8}"> %
        </span>
      </label>
      <label class="alert-row">
        <input type="checkbox" id="ar-newlow" ${rule.on_new_low ? 'checked' : ''}>
        <span><b>創觀測期間新低</b><i>刷新歷史最低價時通知</i></span>
      </label>
      <label class="alert-row">
        <input type="checkbox" id="ar-buy" ${rule.on_buy_now ? 'checked' : ''}>
        <span><b>建議指標翻到「可買」</b><i>綜合分數跨過門檻時通知</i></span>
      </label>
      <label class="alert-row">
        <span><b>每天最多</b>
          <input type="number" id="ar-cap" class="alert-num" min="0" max="10" step="1"
                 value="${rule.max_per_day}"> 則
          <i>0 = 不限制</i>
        </span>
      </label>
      <hr class="alert-sep">
      <label class="alert-row">
        <input type="checkbox" id="ar-paused" ${rule.paused ? 'checked' : ''}>
        <span><b>暫停這條路線的通知</b><i>仍會繼續記錄價格</i></span>
      </label>
      <label class="alert-row">
        <input type="checkbox" id="ar-archive" ${rule.auto_archive ? 'checked' : ''}>
        <span><b>出發日過後自動封存</b><i>不再掃描，也不再通知</i></span>
      </label>
      <div class="alert-foot">
        ${channelLine}
        <span class="alert-sent">今天已發送 ${data.sent_today} 則 · ${escapeHtml(data.next_scan.label)}</span>
      </div>
    </div>`;

  const saved = await openModal({
    title: '通知條件',
    bodyHtml: body,
    confirmLabel: '儲存',
    onConfirm: async () => {
      const dropOn = document.getElementById('ar-drop-on').checked;
      const payload = {
        on_target: document.getElementById('ar-target').checked,
        // 0 is how the API is told to disable the condition entirely; null
        // would be indistinguishable from "leave unchanged".
        on_drop_pct: dropOn ? Number(document.getElementById('ar-drop').value) || 8 : 0,
        on_new_low: document.getElementById('ar-newlow').checked,
        on_buy_now: document.getElementById('ar-buy').checked,
        max_per_day: Number(document.getElementById('ar-cap').value) || 0,
        paused: document.getElementById('ar-paused').checked,
        auto_archive: document.getElementById('ar-archive').checked,
      };
      try {
        const res = await fetch(`${API}/api/flights/${encodeURIComponent(flightId)}/alerts`, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload),
        });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const out = await res.json();
        closeModal(out);
      } catch (e) {
        toast(`儲存失敗：${e.message}`, 'error');
      }
    },
  });

  if (saved && saved.summary) {
    toast(`已更新通知條件：${saved.summary}`, 'success');
    if (typeof loadTracked === 'function' && _trackedLoadedOnce) loadTracked();
    if (typeof loadToday === 'function') loadToday();
  }
}

/* Shown right after 加入追蹤, because "it's tracked now" answers none of the
 * questions you actually have: when does it first check, what will notify me,
 * and where does that notification go. */
function announceTracked(flight) {
  const next = flight.next_scan?.label || '每天自動更新';
  toast(
    `已加入追蹤 · ${next} · 通知條件：${flight.alert_summary || '預設'}`,
    'success',
    { timeout: 7000, action: { label: '調整通知', onClick: () => openAlertEditor(flight.id) } },
  );
}
