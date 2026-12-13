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
    <details class="jp-inline-help"><summary>計算方式</summary><p>預估取成本中間值；實花以已記錄金額計算。</p></details>`;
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
    ${s.skipped ? `<details class="jp-inline-help"><summary>${s.skipped} 筆未納入分帳</summary><p>缺少付款人。已訂項目需另記付款人才會納入分帳。</p></details>` : ''}`;
}

function exRowHtml(e) {
  const foreign = e.currency !== 'TWD'
    ? `<span class="ex-orig">${escapeHtml(e.currency)} ${Number(e.amount).toLocaleString()}</span>` : '';
  const who = e.paid_by
    ? `${escapeHtml(e.paid_by)} 付${e.split && e.split.length ? `，${e.split.map(escapeHtml).join('、')} 分` : ''}`
    : '';
  return `
    <div class="ex-row is-editable" role="button" tabindex="0" aria-label="編輯：${escapeHtml(e.title)}"
      onclick="exEdit(${e.id})" onkeydown="bkRowKey(event, () => exEdit(${e.id}))">
      <span class="ex-cat cat-${escapeHtml(e.category)}">${escapeHtml(e.category_label)}</span>
      <div class="ex-main">
        <div class="ex-t">${escapeHtml(e.title)}</div>
        ${who || e.note ? `<div class="bk-d">${[who, e.note ? escapeHtml(e.note) : ''].filter(Boolean).join(' · ')}</div>` : ''}
      </div>
      <div class="ex-amt">${exMoney(e.amount_twd)}${foreign}</div>
    </div>`;
}

/* 記帳依日期分組，每天一個小計 —— 「那天花了多少」比「第 17 筆是什麼」常被問。 */
function exGroupsHtml(expenses) {
  const groups = [];
  for (const e of expenses) {
    const key = e.spent_on || '';
    let g = groups.find(x => x.key === key);
    if (!g) { g = { key, items: [], total: 0 }; groups.push(g); }
    g.items.push(e);
    g.total += e.amount_twd || 0;
  }
  const WEEK = ['日', '一', '二', '三', '四', '五', '六'];
  return groups.map(g => {
    let head = '沒有日期';
    if (g.key) {
      const d = new Date(`${g.key}T00:00:00`);
      head = `${escapeHtml(g.key.slice(5).replace('-', '/'))}（${WEEK[d.getDay()]}）`;
    }
    return `<div class="bk-group"><div class="bk-group-h">${head}<small>${g.items.length} 筆</small>
      <span class="ex-day-total">${exMoney(g.total)}</span></div>
      ${g.items.map(exRowHtml).join('')}</div>`;
  }).join('');
}

/* 快速記帳列：最常做的那個動作不該藏在對話框後面。名稱、金額、幣別、分類四格，
 * Enter 就存；要填付款人、分帳、刷卡台幣的時候才按「更多欄位」開完整表單。 */
function exQuickAddHtml(l) {
  const cats = l.categories || {};
  const d = currentTrip ? exDefaults() : { currency: 'TWD' };
  return `<form class="ex-quick" id="ex-quick" onsubmit="event.preventDefault();exQuickSubmit(this)">
    <input name="title" placeholder="花在什麼（例：一蘭拉麵）" aria-label="花在什麼" maxlength="80" required>
    <input name="amount" type="number" inputmode="decimal" step="any" min="0" placeholder="金額" aria-label="金額" required>
    <select name="currency" aria-label="幣別">${EX_CURRENCIES.map(c =>
      `<option value="${c}" ${c === d.currency ? 'selected' : ''}>${c}</option>`).join('')}</select>
    <select name="category" aria-label="分類">${Object.entries(cats).map(([k, v]) =>
      `<option value="${k}" ${k === 'food' ? 'selected' : ''}>${escapeHtml(v)}</option>`).join('')}</select>
    <button class="btn btn-primary btn-sm" type="submit">${icon('plus', { size: 15 })}記一筆</button>
    <button class="ex-more-fields" type="button" onclick="exEdit(null, exQuickValues())">更多欄位</button>
  </form>`;
}

/* 在快速列打到一半按「更多欄位」：已經打的字要帶進完整表單，不能讓人重打。 */
function exQuickValues() {
  const f = document.getElementById('ex-quick');
  if (!f) return null;
  return { title: f.title.value, amount: f.amount.value, currency: f.currency.value,
           category: f.category.value };
}

async function exQuickSubmit(form) {
  const title = form.title.value.trim();
  const amount = Number(form.amount.value);
  if (!title) { form.title.focus(); return; }
  if (!(amount > 0)) { form.amount.focus(); toast('金額要大於 0', 'error'); return; }
  const d = exDefaults();
  form.querySelector('button[type="submit"]').disabled = true;
  try {
    await bkSend('POST', `/api/trips/${encodeURIComponent(bkTripId())}/expenses`, {
      title, amount, currency: form.currency.value, category: form.category.value,
      spent_on: d.spent_on,
    });
    toast(`記好了：${title}`, 'success');
    await openTrip(bkTripId());
    // 連續記帳：存完游標回到第一格，不用再點一次。
    const next = document.querySelector('#ex-quick input[name="title"]');
    if (next) next.focus();
  } catch (e) {
    toast(`存不進去：${e.message}`, 'error');
    form.querySelector('button[type="submit"]').disabled = false;
  }
}

function expensesPanelHtml(data) {
  const l = data.ledger;
  if (!l) return '';
  const travelers = l.travelers || [];
  return `
    <section class="ts-card" id="trip-ledger">
      <div class="ts-card-head"><h3>${icon('wallet', { size: 16 })}花費帳本</h3>
        <button type="button" class="ts-card-link" onclick="exEditTravelers()"
          title="填了兩個人以上就會算分帳">同行者${travelers.length ? `（${travelers.length}）` : ''}</button></div>
      <div class="ex-head">
        <div><div class="k">實花</div><div class="v">${exMoney(l.total_twd)}</div></div>
        <div><div class="k">已訂</div><div class="v sm">${exMoney(l.booked_twd)}</div></div>
        <div><div class="k">記帳</div><div class="v sm">${exMoney(l.spent_twd)}</div></div>
        ${l.planned_twd ? `<div><div class="k">預估</div><div class="v sm">${exMoney(l.planned_twd)}</div></div>` : ''}
      </div>
      ${exQuickAddHtml(l)}
      <details class="ex-fold" ${(l.plan || []).length ? 'open' : ''}>
        <summary>預估 vs 實花</summary>
        ${exPlanHtml(l.plan || [])}
      </details>
      ${exSettlementHtml(l.settlement)}
      <div class="ex-sub">記帳（${l.expenses.length} 筆・${exMoney(l.spent_twd)}）</div>
      ${l.expenses.length ? exGroupsHtml(l.expenses)
        : '<div class="ts-muted">還沒有記帳。旅途中隨手記，回來就知道錢花到哪去了。</div>'}
      ${l.booked.length ? `
        <details class="ex-booked">
          <summary>已訂的 ${l.booked.length} 項（${exMoney(l.booked_twd)}）—— 在「訂位」改</summary>
          ${l.booked.map(b => `
            <div class="ex-row">
              <span class="ex-cat cat-${escapeHtml(b.category)}">${escapeHtml(b.category_label)}</span>
              <div class="ex-main"><div class="ex-t">${escapeHtml(b.title)}</div>
                <div class="bk-d">${b.spent_on ? escapeHtml(b.spent_on.slice(5).replace('-', '/')) : ''}</div></div>
              <div class="ex-amt">${exMoney(b.amount_twd)}</div>
            </div>`).join('')}
        </details>` : ''}
    </section>
    ${exShoppingPanelHtml(data.shopping)}`;
}

/* ---------- 伴手禮與購物清單（P1-6） ---------- */

function exShoppingPanelHtml(shopping) {
  const s = shopping || { items: [], summary: {} };
  const items = s.items || [];
  const sum = s.summary || {};
  const bundles = sum.tax_free_bundles || [];
  const reminders = sum.district_reminders || [];
  const bag = sum.baggage || {};

  const bundleHtml = bundles.length ? `
    <div class="bk-d" style="margin:6px 0">
      <b>日本 ¥5,000 免稅湊單：</b>
      ${bundles.map(b => b.meets_threshold
        ? `<span>${escapeHtml(b.group)} ¥${Number(b.bundle_jpy).toLocaleString()} ✓ 已達門檻（省約 ¥${Number(b.est_tax_saved_jpy).toLocaleString()}）</span>`
        : `<span>${escapeHtml(b.group)} ¥${Number(b.bundle_jpy).toLocaleString()}（還差 ¥${Number(b.shortfall_jpy).toLocaleString()}）</span>`
      ).join(' · ')}
    </div>` : '';

  const reminderHtml = reminders.length ? `
    <div class="bk-d" style="margin:6px 0">
      <b>順路商圈提醒：</b>${reminders.map(r => escapeHtml(r.message)).join('；')}
    </div>` : '';

  const bagHtml = bag.shopping_weight_kg ? `
    <div class="bk-d ${bag.overweight ? 'warn' : ''}" style="margin:6px 0">
      購物預估重量：<b>${bag.shopping_weight_kg} kg</b>
      ${bag.warning ? ` · ${escapeHtml(bag.warning)}` : ''}
    </div>` : '';

  return `
    <section class="ts-card" id="trip-shopping" style="margin-top:12px">
      <div class="ts-card-head">
        <h3>${icon('tag', { size: 16 })}必買伴手禮與購物清單</h3>
        <span class="bk-d">${sum.bought_count || 0}/${sum.total_count || 0} 已買 · 預估 ${exMoney(sum.est_twd_total || 0)}</span>
      </div>
      <form class="ex-quick" id="ex-shop-quick" onsubmit="event.preventDefault();exShoppingAdd(this)">
        <input name="title" placeholder="必買品項（例：白色戀人）" aria-label="必買品項" maxlength="80" required>
        <input name="area_name" placeholder="商圈／店名（例：新宿）" aria-label="商圈或店名" maxlength="60">
        <input name="est_jpy" type="number" min="0" step="100" placeholder="預估日幣 ¥" aria-label="預估日幣">
        <input name="weight_kg" type="number" min="0" step="0.1" placeholder="重量 kg" aria-label="重量" style="width:76px">
        <label style="font-size:12px;display:flex;align-items:center;gap:4px">
          <input name="tax_free" type="checkbox" style="width:auto;min-height:0"> 免稅
        </label>
        <button class="btn btn-primary btn-sm" type="submit">${icon('plus', { size: 15 })}加入清單</button>
      </form>
      ${bundleHtml}
      ${reminderHtml}
      ${bagHtml}
      ${items.length ? items.map(item => `
        <div class="ex-row ${item.bought ? 'cancelled' : ''}">
          <label style="display:flex;align-items:center;gap:6px;cursor:pointer">
            <input type="checkbox" ${item.bought ? 'checked' : ''} style="width:auto;min-height:0"
              onchange="exShoppingToggle(${item.id}, this.checked)">
          </label>
          <div class="ex-main">
            <div class="ex-t">${escapeHtml(item.title)}
              ${item.tax_free_eligible ? '<span class="bk-pill">免稅</span>' : ''}
              ${item.recipient ? `<small>給 ${escapeHtml(item.recipient)}</small>` : ''}
            </div>
            <div class="bk-d">${[
              item.area_name ? escapeHtml(item.area_name) : null,
              item.store_name ? escapeHtml(item.store_name) : null,
              item.est_jpy != null ? `¥${Number(item.est_jpy).toLocaleString()}` : null,
              item.weight_kg != null ? `${item.weight_kg} kg` : null,
            ].filter(Boolean).join(' · ')}</div>
          </div>
          <div class="ex-amt">${item.est_twd != null ? exMoney(item.est_twd) : '—'}</div>
          <button type="button" class="btn btn-ghost btn-sm" aria-label="刪除購物項目"
            onclick="exShoppingDelete(${item.id})">✕</button>
        </div>`).join('')
        : '<div class="ts-muted">還沒有購物清單。先記下伴手禮、區域與重量，自動幫你算免稅湊單與行李限重。</div>'}
    </section>`;
}

async function exShoppingAdd(form) {
  const title = form.title.value.trim();
  if (!title) { form.title.focus(); return; }
  const area = form.area_name.value.trim() || null;
  const estJpy = form.est_jpy.value ? Number(form.est_jpy.value) : null;
  const weightKg = form.weight_kg.value ? Number(form.weight_kg.value) : null;
  const taxFree = !!form.tax_free.checked;
  try {
    await bkSend('POST', `/api/trips/${encodeURIComponent(bkTripId())}/shopping`, {
      title, area_name: area, est_jpy: estJpy, weight_kg: weightKg, tax_free_eligible: taxFree,
    });
    toast(`已加入購物清單：${title}`, 'success');
    await openTrip(bkTripId());
  } catch (e) { toast(`加入失敗：${e.message}`, 'error'); }
}

async function exShoppingToggle(itemId, bought) {
  try {
    await bkSend('PATCH', `/api/trips/shopping/${itemId}`, { bought: !!bought });
    await openTrip(bkTripId());
  } catch (e) { toast(`更新失敗：${e.message}`, 'error'); }
}

async function exShoppingDelete(itemId) {
  try {
    await bkSend('DELETE', `/api/trips/shopping/${itemId}`);
    await openTrip(bkTripId());
  } catch (e) { toast(`刪除失敗：${e.message}`, 'error'); }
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

async function exEdit(expenseId, prefill = null) {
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
      ${existing ? `<button type="button" class="bk-delete"
        onclick="closeModal(null);exDelete(${existing.id})">${icon('trash', { size: 14 })}刪除這筆</button>` : ''}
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
  } : {
    'ex-currency': (prefill && prefill.currency) || defaults.currency, 'ex-date': defaults.spent_on,
    'ex-category': (prefill && prefill.category) || 'food',
    'ex-title': prefill && prefill.title ? prefill.title : null,
    'ex-amount': prefill && prefill.amount ? prefill.amount : null,
  });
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
