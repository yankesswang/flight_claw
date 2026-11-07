/* 花費帳本：實際花了多少、比預估多在哪、誰該給誰多少。
 *
 * 「整趟成本」是出發前的預估；這一塊是旅行中跟回來之後的實際數字。兩個擺在一起，
 * 因為使用者要問的就是兩個的差。
 *
 * 已訂的機票、住宿、訂位不用在這裡再記一次 —— 後端直接從它們自己的列讀。這裡記的是
 * 旅途中一筆一筆的拉麵、車票、伴手禮。
 */

const EX_CURRENCIES = ['TWD', 'JPY', 'KRW', 'USD', 'EUR', 'THB', 'HKD', 'SGD', 'VND', 'CNY', 'GBP', 'AUD'];

function exLedger() {
  return (currentTrip && currentTrip.ledger) || null;
}

function exMoney(twd) {
  return typeof planMoney === 'function' ? planMoney(twd) : `NT$${Math.round(twd).toLocaleString()}`;
}

function exPlanHtml(plan) {
  if (!plan.length) return '';
  return `
    <table class="ex-plan">
      <thead><tr><th></th><th>預估</th><th>實花</th><th>差額</th></tr></thead>
      <tbody>${plan.map(p => `
        <tr>
          <td>${escapeHtml(p.label)}</td>
          <td>${p.planned ? exMoney(p.planned) : '—'}</td>
          <td>${p.actual ? exMoney(p.actual) : '—'}</td>
          <td class="${p.planned && p.actual ? (p.delta > 0 ? 'over' : p.delta < 0 ? 'under' : '') : ''}">${
            p.planned && p.actual ? (p.delta > 0 ? '+' : p.delta < 0 ? '−' : '') + exMoney(Math.abs(p.delta)) : '—'}</td>
        </tr>`).join('')}
      </tbody>
    </table>
    <div class="ex-hint">預估取「整趟成本」的中間值；「當地花費」包含吃、當地交通、門票與購物。
      實花還沒記完之前，差額只說明到目前為止。</div>`;
}

function exSettlementHtml(s) {
  if (!s) return '';
  const transfers = s.transfers.length
    ? s.transfers.map(t => `<div class="ex-xfer"><b>${escapeHtml(t.from)}</b>
        <span aria-hidden="true">→</span> <b>${escapeHtml(t.to)}</b>
        <span class="amt">${exMoney(t.amount)}</span></div>`).join('')
    : '<div class="ex-hint">目前沒有人欠誰。</div>';
  return `
    <div class="ex-sub">分帳</div>
    ${transfers}
    <div class="ex-bal">${s.balances.map(b => `
      <span>${escapeHtml(b.name)}：付 ${exMoney(b.paid)}，分攤 ${exMoney(b.share)}</span>`).join('')}</div>
    ${s.skipped ? `<div class="ex-hint">${s.skipped} 筆沒記誰付的，沒有進分帳。已訂的機票、住宿、訂位也不進 ——
      系統不知道是誰刷的卡，要分的話在這裡另外記一筆並選付款人。</div>` : ''}`;
}

function exRowHtml(e) {
  const foreign = e.currency !== 'TWD'
    ? `<span class="ex-orig">${escapeHtml(e.currency)} ${Number(e.amount).toLocaleString()}</span>` : '';
  const who = e.paid_by
    ? `${escapeHtml(e.paid_by)} 付${e.split && e.split.length ? `，${e.split.map(escapeHtml).join('、')} 分` : ''}`
    : '';
  return `
    <div class="ex-row">
      <span class="ex-date">${e.spent_on ? escapeHtml(e.spent_on.slice(5).replace('-', '/')) : '—'}</span>
      <div class="ex-main">
        <div class="ex-t"><span class="bk-kind">${escapeHtml(e.category_label)}</span>${escapeHtml(e.title)}</div>
        ${who || e.note ? `<div class="bk-d">${[who, e.note ? escapeHtml(e.note) : ''].filter(Boolean).join(' · ')}</div>` : ''}
      </div>
      <div class="ex-amt">${exMoney(e.amount_twd)}${foreign}</div>
      <div class="bk-acts">
        <button class="btn btn-ghost btn-sm" onclick="exEdit(${e.id})">編輯</button>
        <button class="x" onclick="exDelete(${e.id})" title="刪除">✕</button>
      </div>
    </div>`;
}

function expensesPanelHtml(data) {
  const l = data.ledger;
  if (!l) return '';
  const travelers = l.travelers || [];
  return `
    <div class="panel" id="trip-ledger">
      <div class="panel-title-row">
        <div><div class="panel-title">花費帳本</div>
          <div class="panel-sub">實際花掉的錢。已訂的機票、住宿、訂位會自動算進來，不用再記一次。</div></div>
        <div style="display:flex;gap:6px">
          <button class="btn btn-ghost btn-sm" onclick="exEditTravelers()"
            title="填了兩個人以上就會算分帳">同行者${travelers.length ? `（${travelers.length}）` : ''}</button>
          <button class="btn btn-primary btn-sm" onclick="exEdit(null)">＋ 記一筆</button>
        </div>
      </div>
      <div class="ex-head">
        <div><div class="k">實花</div><div class="v">${exMoney(l.total_twd)}</div></div>
        <div><div class="k">已訂</div><div class="v sm">${exMoney(l.booked_twd)}</div></div>
        <div><div class="k">記帳</div><div class="v sm">${exMoney(l.spent_twd)}</div></div>
        ${l.planned_twd ? `<div><div class="k">預估</div><div class="v sm">${exMoney(l.planned_twd)}</div></div>` : ''}
      </div>
      ${exPlanHtml(l.plan || [])}
      ${exSettlementHtml(l.settlement)}
      <div class="ex-sub">記帳（${l.expenses.length}）</div>
      ${l.expenses.length ? l.expenses.map(exRowHtml).join('')
        : '<div class="plan-empty">還沒有記帳。旅途中隨手記，回來就知道錢花到哪去了。</div>'}
      ${l.booked.length ? `
        <details class="ex-booked">
          <summary>已訂的 ${l.booked.length} 項（${exMoney(l.booked_twd)}）—— 在「住宿與訂位」改</summary>
          ${l.booked.map(b => `
            <div class="ex-row">
              <span class="ex-date">${b.spent_on ? escapeHtml(b.spent_on.slice(5).replace('-', '/')) : '—'}</span>
              <div class="ex-main"><div class="ex-t"><span class="bk-kind">${escapeHtml(b.category_label)}</span>${escapeHtml(b.title)}</div></div>
              <div class="ex-amt">${exMoney(b.amount_twd)}</div><div></div>
            </div>`).join('')}
        </details>` : ''}
    </div>`;
}

/* ---------- 表單 ---------- */

/* 預設日期：旅行中就是今天，其他時候是出發日。預設幣別：上一筆用的 ——
 * 在日本記第二筆的時候，沒有人想再選一次日圓。 */
function exDefaults() {
  const t = currentTrip.trip;
  const today = new Date();
  const iso = `${today.getFullYear()}-${String(today.getMonth() + 1).padStart(2, '0')}-${String(today.getDate()).padStart(2, '0')}`;
  const within = iso >= t.depart_date && iso <= (t.return_date || t.depart_date);
  const last = (exLedger() && exLedger().expenses[0]) || null;
  return { spent_on: within ? iso : t.depart_date, currency: last ? last.currency : 'TWD' };
}

async function exEdit(expenseId) {
  const l = exLedger();
  const existing = expenseId == null ? null : l.expenses.find(e => e.id === expenseId);
  const travelers = l.travelers || [];
  const cats = l.categories || {};
  const splitBoxes = travelers.length >= 2 ? `
    <div class="bk-field">誰要分（不勾＝全部人平分）
      <div class="ex-split">${travelers.map((n, i) => `
        <label><input type="checkbox" id="ex-split-${i}" value="${escapeHtml(n)}"> ${escapeHtml(n)}</label>`).join('')}
      </div>
    </div>` : '';
  const pending = openModal({
    title: existing ? '編輯這筆' : '記一筆',
    bodyHtml: `<div class="bk-form">
      ${bkField('ex-title', '花在什麼', 'text', '例：一蘭拉麵')}
      <div class="bk-grid">
        ${bkField('ex-amount', '金額', 'number')}
        <label class="bk-field">幣別<select id="ex-currency">${
          EX_CURRENCIES.map(c => `<option value="${c}">${c}</option>`).join('')}</select></label>
        <label class="bk-field">分類<select id="ex-category">${
          Object.entries(cats).map(([k, v]) => `<option value="${k}">${escapeHtml(v)}</option>`).join('')}</select></label>
        ${bkField('ex-date', '日期', 'date')}
        ${travelers.length ? `<label class="bk-field">誰付的<select id="ex-paid">
          <option value="">（不記）</option>
          ${travelers.map(n => `<option value="${escapeHtml(n)}">${escapeHtml(n)}</option>`).join('')}
        </select></label>` : ''}
        ${bkField('ex-twd', '刷卡實際台幣（選填）', 'number', '不填就用今天的匯率換')}
      </div>
      ${splitBoxes}
      ${bkField('ex-note', '備註', 'text')}
    </div>`,
    confirmLabel: '存好',
    onConfirm: () => {
      const split = travelers.map((n, i) => document.getElementById(`ex-split-${i}`))
        .filter(el => el && el.checked).map(el => el.value);
      closeModal({
        title: bkRead('ex-title'), amount: bkNumber('ex-amount'),
        currency: bkRead('ex-currency'), category: bkRead('ex-category'),
        spent_on: bkRead('ex-date'), paid_by: bkRead('ex-paid'),
        split: split.length && split.length < travelers.length ? split : null,
        note: bkRead('ex-note'), amount_twd: bkNumber('ex-twd'),
      });
    },
  });
  const defaults = exDefaults();
  bkFill(existing ? {
    'ex-title': existing.title, 'ex-amount': existing.amount, 'ex-currency': existing.currency,
    'ex-category': existing.category, 'ex-date': existing.spent_on,
    'ex-paid': existing.paid_by || '', 'ex-note': existing.note,
    // 只有原本就是手填台幣的才帶回來；換匯算出來的數字不該變成「使用者填的」。
    'ex-twd': existing.fx_source === 'manual' ? existing.amount_twd : null,
  } : { 'ex-currency': defaults.currency, 'ex-date': defaults.spent_on, 'ex-category': 'food' });
  if (existing && existing.split) {
    travelers.forEach((n, i) => {
      const el = document.getElementById(`ex-split-${i}`);
      if (el) el.checked = existing.split.includes(n);
    });
  }
  const body = await pending;
  if (!body) return;
  if (!existing) for (const k of Object.keys(body)) if (body[k] == null) delete body[k];
  try {
    if (existing) {
      await bkSend('PATCH', `/api/trips/expenses/${existing.id}`, body);
    } else {
      await bkSend('POST', `/api/trips/${encodeURIComponent(bkTripId())}/expenses`, body);
    }
    toast('記好了', 'success');
    openTrip(bkTripId());
  } catch (e) { toast(`存不進去：${e.message}`, 'error'); }
}

async function exDelete(expenseId) {
  const e = exLedger().expenses.find(x => x.id === expenseId);
  const ok = await confirmModal('刪除這筆？', e ? `${e.title} ${exMoney(e.amount_twd)}` : '');
  if (!ok) return;
  try {
    await bkSend('DELETE', `/api/trips/expenses/${expenseId}`);
    openTrip(bkTripId());
  } catch (err) { toast(`刪除失敗：${err.message}`, 'error'); }
}

async function exEditTravelers() {
  const current = (exLedger() && exLedger().travelers) || [];
  const pending = openModal({
    title: '同行者',
    bodyHtml: `<div class="bk-form">
      <label class="bk-field">一行一個名字<textarea id="ex-travelers" rows="5"></textarea></label>
      <div class="bk-d">兩個人以上才會算分帳。帳本裡已經有人用到的名字不能拿掉。</div>
    </div>`,
    confirmLabel: '存好',
    onConfirm: () => closeModal((document.getElementById('ex-travelers').value || '')
      .split(/[\n,，、]/).map(s => s.trim()).filter(Boolean)),
  });
  bkFill({ 'ex-travelers': current.join('\n') });
  const names = await pending;
  if (!names) return;
  try {
    await bkSend('PUT', `/api/trips/${encodeURIComponent(bkTripId())}/travelers`, { names });
    toast('存好了', 'success');
    openTrip(bkTripId());
  } catch (e) { toast(`存不進去：${e.message}`, 'error'); }
}
