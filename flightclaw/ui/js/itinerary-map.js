// ================= 當地行程・路線圖 =================
// 一份只有文字的行程讀得懂「09:30 清水寺、10:56 龍安寺」，但讀不出**這兩個點在
// 城市的兩端**。而那正是要在出發前發現的事 —— 到了現場才發現，代價是一個下午。
//
// 所以圖不是裝飾。它回答三個文字回答不了的問題：
//   這一天是在同一區繞，還是在城市裡來回穿？
//   出遠門的那天，離基地多遠？
//   十五天走過的範圍長什麼形狀（還是十五天都疊在同一個點上）？
//
// 這裡**不用 Google Maps JavaScript API**，理由跟 map.js 那張自繪世界地圖一樣：
// Dynamic Maps 按載入次數計費，掛在一個會反覆重畫的分頁上等於每看一次行程付一次
// 錢；而這張圖要回答的問題不需要街道底圖 —— 需要的是相對位置、順序、與距離感。
// 座標與線都由伺服器給（/itinerary/map），瀏覽器只負責投影跟畫。
//
// **實際路線只在快取裡已經有的時候才是實線。** 沒有的那幾段畫虛線，並且在圖上
// 寫著「虛線是直線示意」—— 一條直線看起來跟一條路一樣像一條路，不說的話這張圖
// 就在對使用者說謊。要真的路線的人按「描出實際路線」，那會花錢，所以由他按。

let _itmap = null;          // 這趟的地圖資料
let _itmapExpanded = {};    // day_index -> 展開放大
let _itmapMode = {};        // day_index -> transit | driving | walking | bicycling

const ITMAP_MODE_LABEL = {
  transit: '大眾運輸', driving: '開車', walking: '步行', bicycling: '騎車',
};

async function itmapLoad(tripId) {
  try {
    _itmap = await planGet(`/api/trips/${encodeURIComponent(tripId)}/itinerary/map`);
  } catch (e) {
    _itmap = null;
  }
  return _itmap;
}

// 其他模組（itinerary-livemap.js）要讀同一份資料。給一個取用點，
// 不要讓別人依賴一個檔案內部的變數名字。
function itmapData() {
  return _itmap;
}

function itmapDay(dayIndex) {
  if (!_itmap) return null;
  return _itmap.days.find(d => d.day_index === dayIndex) || null;
}

/* ---------- 投影 ----------
   城市尺度用等距圓柱投影就夠了（經度乘上 cos(緯度)）—— 京都到姬路 100 公里，
   Mercator 與等距的差別在這個尺度下小於一個標記的半徑。用複雜的投影只會讓
   「這張圖為什麼歪了」變成一個查不出來的問題。 */
function itmapProjector(points, width, height, pad) {
  const lats = points.map(p => p.lat);
  const lons = points.map(p => p.lon);
  const midLat = (Math.min(...lats) + Math.max(...lats)) / 2;
  const k = Math.cos(midLat * Math.PI / 180) || 1;
  const xs = lons.map(l => l * k);
  let minX = Math.min(...xs), maxX = Math.max(...xs);
  let minY = Math.min(...lats), maxY = Math.max(...lats);
  // 全部在同一個點上（一天只有一站）時，給一個最小跨度，否則除以零。
  const spanX = Math.max(maxX - minX, 0.004);
  const spanY = Math.max(maxY - minY, 0.004);
  const cx = (minX + maxX) / 2, cy = (minY + maxY) / 2;
  // 等比縮放：兩軸用同一個比例，不然距離感是假的（一天南北 2 公里、東西 20
  // 公里的行程，各自撐滿畫布會看起來像在同一區繞）。
  const scale = Math.min((width - pad * 2) / spanX, (height - pad * 2) / spanY);
  const project = (lat, lon) => [
    width / 2 + (lon * k - cx) * scale,
    height / 2 - (lat - cy) * scale,
  ];
  // 一個像素代表幾公尺，畫比例尺用。
  project.metresPerPx = 111320 / scale;
  return project;
}

function itmapDecode(encoded) {
  // Google 的 encoded polyline。自己解，因為 geometry library 要載 Maps JS API。
  if (!encoded) return [];
  const out = [];
  let index = 0, lat = 0, lon = 0;
  while (index < encoded.length) {
    for (const target of ['lat', 'lon']) {
      let shift = 0, result = 0, byte;
      do {
        byte = encoded.charCodeAt(index++) - 63;
        result |= (byte & 0x1f) << shift;
        shift += 5;
      } while (byte >= 0x20);
      const delta = (result & 1) ? ~(result >> 1) : (result >> 1);
      if (target === 'lat') lat += delta; else lon += delta;
    }
    out.push([lat / 1e5, lon / 1e5]);
  }
  return out;
}

/* ---------- 一天一張 Google 地圖 ----------
   Embed API 的 iframe：真的街廓、真的路線、**真的大眾運輸** —— 而且不計費
   （Dynamic Maps 按載入次數收錢，Embed 不收，這是能放在一個會反覆重畫的分頁上
   的唯一理由）。

   下面那個交通方式切換是免費的：換一次只是換 iframe 的網址，不經過我們的伺服器，
   也不花任何額度。它值得存在，因為京都的公車常常比開車慢，而使用者要自己看得到
   兩種走法差多少。

   **地圖上的時間跟時間軸上的時間會不一樣，所以要講。** 地圖是瀏覽器打開時
   Google 即時算的；時間軸是規劃當下用 Routes API 查的，而那個連線拿不到大眾運輸
   （遠路段給的是開車時間）。兩個都在畫面上、數字不同、沒有人解釋，使用者會得出
   「這個 App 的時間不能信」——而那個結論會把對的數字一起丟掉。 */

// 只在有 GOOGLE_MAPS_EMBED_KEY 的時候走這裡。沒有 key 的那條 keyless 網址
// （google.com/maps?saddr=…）回 X-Frame-Options: SAMEORIGIN，框起來永遠是空白，
// 所以沒有 key 的日子改走 itmapLiveDayHtml（真的街圖，不需要任何金鑰）。
function itmapEmbedHtml(day) {
  const single = !!day.embed_single;
  // 四條網址都在才給切換鈕。少了它們，按鈕會變成按了沒反應的東西 ——
  // 而「按了沒反應」比「沒有按鈕」更像壞掉。
  const swappable = day.embed_urls && Object.keys(day.embed_urls).length > 1;
  const link = day.maps_link ? `
    <a class="itmap-open" href="${day.maps_link}" target="_blank" rel="noopener">
      ${single ? '在 Google 地圖看這個地方' : '在 Google 地圖打開這一天'} ↗</a>` : '';

  if (!day.embed_url) {
    // 這裡只剩下一種情況：這一天沒有任何有座標的點。說出來，不要靜靜留白。
    return `<div class="itmap-embed-off">
      這天還沒有帶座標的地點，所以畫不出地圖。</div>`;
  }

  // **keyless 的那條網址不能放進 iframe。** `google.com/maps?saddr=…` 回的是
  // `X-Frame-Options: SAMEORIGIN`，瀏覽器直接拒絕載入 —— 畫出來是一個永遠空白
  // 的框，而它把下面那張自繪的路線圖擠成「列印用」藏起來了。
  // 於是畫面上的結果是：地圖整個不見了，而且沒有任何一句話說為什麼。
  // 只有官方 Maps Embed API（要 key）框得起來；沒有 key 的時候就老實給
  // 自繪的那張圖加一個「在 Google 地圖打開」的連結。
  const modes = day.embed_modes && day.embed_modes.length
    ? day.embed_modes : Object.keys(ITMAP_MODE_LABEL);
  let mode = _itmapMode[day.day_index] || day.embed_mode || modes[0];
  if (!modes.includes(mode)) mode = modes[0];
  // **不改字串，換整條網址。** 四種模式的網址是伺服器組好的：keyless 那條的參數
  // 叫 dirflg（值是 r/w/d/b），官方那條叫 mode（值是模式名）—— 前端做字串手術
  // 只會在其中一種設定下壞掉，而那種錯沒有人看得出來（地圖照樣出現，只是模式沒換）。
  const src = (day.embed_urls && day.embed_urls[mode]) || day.embed_url;
  return `
    <div class="itmap-embed">
      <div class="itmap-embed-bar">
        ${single ? '<span class="itmap-embed-hint">這天只排了一個地方，所以是位置圖不是路線圖。</span>'
          : !swappable ? ''
          : modes.map(m => `
          <button class="itmap-mode ${m === mode ? 'on' : ''}"
                  onclick="itmapSetMode(${day.day_index}, '${m}')">${
            ITMAP_MODE_LABEL[m]}</button>`).join('')}
        ${link}
      </div>
      <iframe src="${src}" loading="lazy" referrerpolicy="no-referrer-when-downgrade"
              allowfullscreen title="Day ${day.day_index} Google 地圖路線"></iframe>
      <div class="itmap-note ${single ? 'hidden' : ''}">
        地圖上的路線與時間是 Google 即時算的（含${itmapEsc(ITMAP_MODE_LABEL[mode])}），
        跟上面時間軸的分鐘數會不一樣 —— 時間軸是規劃當下查的，而那個連線拿不到
        大眾運輸，遠一點的路段給的是開車時間 —— <b>以地圖為準</b>。
        ${day.embed_trimmed ? `這天有 ${day.embed_trimmed} 站沒畫進地圖（Google 的
          途經點上限），時間軸上仍然完整。` : ''}
        ${(day.transit_legs || []).length ? `<div class="itmap-transit">
          <b>大眾運輸要一段一段看</b> —— Google 的多站路線只畫得出開車／步行／騎車，
          排了轉乘的多站行程它只會放圖釘、不畫線。這幾段可以直接查：
          ${day.transit_legs.map(l => `<a href="${l.url}" target="_blank" rel="noopener"
            >${itmapEsc(l.from || '出發')} → ${itmapEsc(l.to || '下一站')}</a>`).join('')}
        </div>` : ''}
      </div>
    </div>`;
}

/* 這一天要畫的全部東西：螢幕上的 Google 地圖 ＋ 列印用的自繪圖。
   兩個呼叫端（展示模式與編輯模式）都走這裡，所以「先畫哪一張」只有一份決定。 */
function itmapForDay(dayIndex) {
  const day = itmapDay(dayIndex);
  if (!day || !day.points.length) return '';
  // 有 key 就用 Google 的官方 Embed —— 它會即時算路線與大眾運輸班次，那是我們
  // 自己畫不出來的。沒有 key 的時候不再退回一張沒有底圖的示意圖：改畫在真的
  // 街圖上（itinerary-livemap.js），點、順序、路線仍然是這份行程的資料。
  const official = !!day.embed_url && day.embed_source !== 'keyless';
  const screen = official ? itmapEmbedHtml(day) : itmapLiveDayHtml(day);
  return screen + itmapDayHtml(dayIndex);
}

/* 沒有 Embed key 時的一天：真街圖 ＋ 那一天在 Google 地圖的連結。
   大眾運輸的分段連結留著 —— 底圖畫得出街廓，畫不出幾點幾分有車。 */
function itmapLiveDayHtml(day) {
  const link = day.maps_link ? `
    <a class="itmap-open" href="${day.maps_link}" target="_blank" rel="noopener">
      ${day.points.length > 1 ? '在 Google 地圖打開這一天' : '在 Google 地圖看這個地方'} ↗</a>` : '';
  const straight = (day.legs || []).some(leg => !leg.polyline);
  const transit = (day.transit_legs || []).length ? `
    <div class="itmap-transit"><b>大眾運輸要一段一段看</b> —— 底圖畫得出街廓，
      畫不出幾點幾分有車。這幾段可以直接查：
      ${day.transit_legs.map(l => `<a href="${l.url}" target="_blank" rel="noopener"
        >${itmapEsc(l.from || '出發')} → ${itmapEsc(l.to || '下一站')}</a>`).join('')}
    </div>` : '';
  return `
    <div class="itmap-live-wrap">
      <div class="itmap-embed-bar">
        <span class="itmap-embed-hint">${day.points.length > 1
          ? '街圖來自 OpenStreetMap；點、順序與路線是這份行程的。'
          : '這天只排了一個地方，所以是位置圖不是路線圖。'}</span>
        ${link}
      </div>
      ${typeof itlmapContainerHtml === 'function'
        ? itlmapContainerHtml('day', day.day_index, `Day ${day.day_index} 路線圖`)
        : ''}
      ${straight || transit ? `<div class="itmap-note">
        ${straight ? `虛線是兩點之間的直線示意，不是實際路線 ——
          要真的路線按上面那一天的「描出實際路線」。` : ''}${transit}
      </div>` : ''}
    </div>`;
}

function itmapSetMode(dayIndex, mode) {
  _itmapMode[dayIndex] = mode;
  renderItinerary();
}

/* ---------- 一天一張圖（自繪，示意與列印用） ---------- */

function itmapDayHtml(dayIndex, opts) {
  const day = itmapDay(dayIndex);
  // 一個點畫不出路線，但畫得出一根圖釘 —— 那一天仍然有「這個地方在哪」這個問題。
  // 原本這裡是 `< 2` 就回空字串，於是只排了一個點的那幾天整塊地圖無聲消失。
  if (!day || !day.points.length) return '';
  const big = !!_itmapExpanded[dayIndex] || (opts && opts.big);
  const W = 720, H = big ? 420 : 210, PAD = 34;
  const project = itmapProjector(day.points, W, H, PAD);

  const paths = day.legs.map(leg => {
    const a = day.points.find(p => p.seq === leg.from_seq);
    const b = day.points.find(p => p.seq === leg.to_seq);
    if (!a || !b) return '';
    if (leg.polyline) {
      const pts = itmapDecode(leg.polyline).map(([lat, lon]) => project(lat, lon));
      if (pts.length > 1) {
        return `<polyline class="itmap-route" points="${
          pts.map(([x, y]) => `${x.toFixed(1)},${y.toFixed(1)}`).join(' ')}"
          stroke="${day.color}"></polyline>`;
      }
    }
    const [x1, y1] = project(a.lat, a.lon);
    const [x2, y2] = project(b.lat, b.lon);
    return `<line class="itmap-straight" x1="${x1.toFixed(1)}" y1="${y1.toFixed(1)}"
      x2="${x2.toFixed(1)}" y2="${y2.toFixed(1)}" stroke="${day.color}"></line>`;
  }).join('');

  const markers = day.points.map(point => {
    const [x, y] = project(point.lat, point.lon);
    const anchor = point.kind === 'anchor';
    const label = anchor ? '⌂' : String(point.seq);
    return `<g class="itmap-pin">
      <circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="${anchor ? 9 : 11}"
        fill="${anchor ? 'var(--panel)' : day.color}" stroke="${day.color}"
        stroke-width="2"></circle>
      <text x="${x.toFixed(1)}" y="${(y + 4).toFixed(1)}" text-anchor="middle"
        class="${anchor ? 'itmap-anchor-t' : 'itmap-num'}">${label}</text>
      <title>${itmapEsc(point.name)}${point.planned_start
        ? `（${point.planned_start}–${point.planned_end || ''}）` : ''}</title>
    </g>`;
  }).join('');

  const straight = day.legs.some(l => !l.polyline);
  const scale = itmapScaleBar(project, W, H);
  // 有 Google 地圖的時候，自繪這張退到列印用：iframe 印不出來（瀏覽器多半印成
  // 空白框），而使用者會把行程印出來帶著走 —— 那份紙上不能沒有圖。
  //
  // 但**只有真的框得起來的那種才算數**。keyless 那條網址被 X-Frame-Options 擋掉，
  // 螢幕上什麼都沒有；這時候還把自繪這張藏起來，等於兩張圖都不見。
  // 螢幕上現在一定有一張真地圖（官方 Embed 或街圖），所以自繪這張退成列印用：
  // iframe 與圖磚印出來多半是空白或錯位，而使用者會把行程印出來帶著走。
  // 真地圖載不到的時候 itlmapFail() 會加上 .fallback 把它放回畫面上。
  const printOnly = true;
  return `
    <div class="itmap ${big ? 'big' : ''} ${printOnly ? 'print-only' : ''}">
      <svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="xMidYMid meet"
           role="img" aria-label="Day ${dayIndex} 路線圖">
        ${paths}${markers}${scale}
      </svg>
      <div class="itmap-legend">
        <span class="itmap-key" style="--c:${day.color}"></span>
        Day ${dayIndex}${day.area && day.area.name ? `・${itmapEsc(day.area.name)}` : ''}
        ${day.points.map(p => p.kind === 'anchor' ? '' :
          `<span class="itmap-stop">${p.seq}. ${itmapEsc(p.name)}</span>`).join('')}
      </div>
      ${straight ? `<div class="itmap-note">虛線是兩點之間的直線示意，不是實際路線。</div>` : ''}
    </div>`;
}

function itmapScaleBar(project, W, H) {
  // 沒有比例尺的圖，看起來一天在市區繞跟一天跑了 60 公里長得一模一樣。
  const targets = [200, 500, 1000, 2000, 5000, 10000, 20000, 50000];
  const want = 120 * project.metresPerPx;
  const metres = targets.find(t => t >= want) || targets[targets.length - 1];
  const px = metres / project.metresPerPx;
  const y = H - 14, x = 14;
  const label = metres >= 1000 ? `${metres / 1000} 公里` : `${metres} 公尺`;
  return `<g class="itmap-scale">
    <line x1="${x}" y1="${y}" x2="${x + px}" y2="${y}"></line>
    <line x1="${x}" y1="${y - 4}" x2="${x}" y2="${y + 4}"></line>
    <line x1="${x + px}" y1="${y - 4}" x2="${x + px}" y2="${y + 4}"></line>
    <text x="${x + px + 6}" y="${y + 4}">${label}</text>
  </g>`;
}

/* ---------- 整趟一張圖 ----------
   這張圖回答的是「我這十五天到底走了多大的範圍」。十五天疊在同一個點上，
   在這張圖上看得出來 —— 那正是原本那個 bug 的樣子。

   底下的 D1…D17 圖例拿掉了：它跟區域清單講的是同一件事，而十七個色塊排成三行
   之後，沒有人會去對顏色。顏色的解釋交給區域清單裡的日次徽章（itvAreaHtml），
   一份就好。 */

/* 區域名字要黏在自己那一團點上，但大阪市中心六個區的重心相差不到十個像素 ——
   照重心直接畫，六個名字疊成一塊黑漬，這張圖就從「這趟走多遠」變成一個排版錯誤。
   所以名字先照重心放，疊到的往外推，推遠了就補一條細線指回自己那一團。 */

function itmapDayColor(dayIndex) {
  const day = itmapDay(dayIndex);
  const color = (day && day.color) || '';
  // 這個值會被塞進 style 屬性，所以只放行 hex —— 其他一律當作沒有顏色。
  return /^#[0-9a-fA-F]{3,8}$/.test(color) ? color : '';
}

function itmapLabelWidth(text) {
  // 12px 的字：全形一個字約一個字寬，半形約 0.55 個。量不到真的寬度（還沒進
  // DOM），但估得夠準，足以判斷兩個名字會不會撞在一起。
  let w = 0;
  for (const ch of String(text)) {
    w += /[\u2e80-\u9fff\uff00-\uffef\u3000-\u303f]/.test(ch) ? 12 : 6.8;
  }
  return w;
}

function itmapPlaceLabels(items, W, H) {
  const placed = [];
  const hits = box => placed.some(b =>
    !(box.x2 < b.x1 - 3 || box.x1 > b.x2 + 3 || box.y2 < b.y1 - 3 || box.y1 > b.y2 + 3));
  return items.map(item => {
    const w = itmapLabelWidth(item.name);
    let spot = null;
    for (let ring = 0; ring < 12 && !spot; ring++) {
      const d = ring * 13;
      const offsets = ring === 0 ? [[0, -13]] : [
        [0, -13 - d], [0, 17 + d],
        [w / 2 + 14 + d, -4], [-(w / 2 + 14 + d), -4],
        [w / 2 + 12 + d * 0.7, -12 - d * 0.7], [-(w / 2 + 12 + d * 0.7), -12 - d * 0.7],
        [w / 2 + 12 + d * 0.7, 16 + d * 0.7], [-(w / 2 + 12 + d * 0.7), 16 + d * 0.7],
      ];
      for (const [dx, dy] of offsets) {
        const cx = item.x + dx, cy = item.y + dy;
        const box = { x1: cx - w / 2, x2: cx + w / 2, y1: cy - 11, y2: cy + 4 };
        // 比例尺在左下角，名字不要壓在它上面。
        if (box.x1 < 6 || box.x2 > W - 6 || box.y1 < 6 || box.y2 > H - 26) continue;
        if (hits(box)) continue;
        spot = { cx, cy, box };
        break;
      }
    }
    // 真的擠不下就照重心放。疊在一起仍然難看，但比一個名字整個消失好 ——
    // 消失的那個區域，使用者不會知道它曾經在圖上。
    if (!spot) {
      const cx = item.x, cy = item.y - 13;
      spot = { cx, cy, box: { x1: cx - w / 2, x2: cx + w / 2, y1: cy - 11, y2: cy + 4 } };
    }
    placed.push(spot.box);
    return { name: item.name, x: item.x, y: item.y, cx: spot.cx, cy: spot.cy, box: spot.box };
  });
}

function itmapOverviewHtml(opts) {
  if (!_itmap || !_itmap.days.length) return '';
  const all = _itmap.days.flatMap(d => d.points.map(p => ({ ...p, day: d })));
  if (all.length < 2) return '';
  const legend = !(opts && opts.legend === false);
  const printOnly = !!(opts && opts.printOnly);
  const W = 720, H = 340, PAD = 46;
  const project = itmapProjector(all, W, H, PAD);

  const trails = _itmap.days.map(day => {
    if (day.points.length < 2) return '';
    const pts = day.points.map(p => project(p.lat, p.lon));
    return `<polyline class="itmap-trail" points="${
      pts.map(([x, y]) => `${x.toFixed(1)},${y.toFixed(1)}`).join(' ')}"
      stroke="${day.color}"></polyline>`;
  }).join('');

  // 同一區的點會疊在一起。描一圈底色的邊，疊起來仍然數得出是幾個點，
  // 而不是一團看不出內容的色塊。
  const dots = all.map(point => {
    const [x, y] = project(point.lat, point.lon);
    return `<circle class="itmap-dot" cx="${x.toFixed(1)}" cy="${y.toFixed(1)}"
      r="${point.kind === 'anchor' ? 3.5 : 5.5}" fill="${point.day.color}">
      <title>Day ${point.day.day_index} ${itmapEsc(point.name)}</title></circle>`;
  }).join('');

  // 區域標籤畫在那一區的重心上。名字比點重要 —— 使用者認的是「奈良」，
  // 不是一團在右下角的圓點。點多的區先挑位置：它是那張圖上比較大的一團，
  // 名字被推得離自己太遠的代價也比較大。
  const groups = {};
  _itmap.days.forEach(day => {
    const name = (day.area && day.area.name) || null;
    if (!name) return;
    day.points.filter(p => p.kind !== 'anchor').forEach(p => {
      (groups[name] = groups[name] || []).push(p);
    });
  });
  const anchors = Object.entries(groups).map(([name, points]) => {
    const lat = points.reduce((s, p) => s + p.lat, 0) / points.length;
    const lon = points.reduce((s, p) => s + p.lon, 0) / points.length;
    const [x, y] = project(lat, lon);
    return { name, x, y, weight: points.length };
  }).sort((a, b) => b.weight - a.weight);

  const labels = itmapPlaceLabels(anchors, W, H).map(l => {
    const pushed = Math.hypot(l.cx - l.x, l.cy - l.y) > 26;
    const endY = l.cy > l.y ? l.box.y1 - 2 : l.cy + 5;
    const leader = pushed ? `<line class="itmap-leader" x1="${l.x.toFixed(1)}"
      y1="${l.y.toFixed(1)}" x2="${l.cx.toFixed(1)}" y2="${endY.toFixed(1)}"></line>` : '';
    return `${leader}<text class="itmap-area" x="${l.cx.toFixed(1)}" y="${l.cy.toFixed(1)}"
      text-anchor="middle">${itmapEsc(l.name)}</text>`;
  }).join('');

  return `
    <div class="itmap overview ${printOnly ? 'print-only' : ''}">
      <svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="xMidYMid meet"
           role="img" aria-label="整趟行程範圍">
        ${trails}${dots}${labels}${itmapScaleBar(project, W, H)}
      </svg>
      ${legend ? `<div class="itmap-legend">
        ${_itmap.days.filter(d => d.points.length).map(d =>
          `<span class="itmap-daykey"><span class="itmap-key" style="--c:${d.color}"></span>
            D${d.day_index}${d.area && d.area.name ? ` ${itmapEsc(d.area.name)}` : ''}</span>`).join('')}
      </div>` : ''}
    </div>`;
}

function itmapToggle(dayIndex) {
  _itmapExpanded[dayIndex] = !_itmapExpanded[dayIndex];
  renderItinerary();
}

async function itmapTrace(dayIndex) {
  const box = document.getElementById('itin-notice');
  if (box) box.innerHTML = '<div class="notice"><span class="spinner"></span> '
    + '正在向 Google 查這一天每一段的實際路線…</div>';
  try {
    const result = await planPost(
      `/api/trips/${encodeURIComponent(_itinTrip)}/itinerary/days/${dayIndex}/trace`, {});
    _itmap = result.map || _itmap;
    renderItinerary();
    const after = document.getElementById('itin-notice');
    if (after) {
      after.innerHTML = `<div class="notice ok">Day ${dayIndex}：描出 ${result.traced} 段實際路線
        （花了 ${result.calls} 次查詢）。${(result.failed || []).length
          ? `查不到的：${result.failed.map(itmapEsc).join('；')}` : ''}</div>`;
    }
  } catch (e) {
    if (box) box.innerHTML = `<div class="notice error">${itmapEsc(e.message)}</div>`;
  }
}

function itmapEsc(text) {
  return typeof escapeHtml === 'function' ? escapeHtml(String(text ?? ''))
    : String(text ?? '');
}
