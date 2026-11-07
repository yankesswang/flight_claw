// ================= 當地行程・真地圖 =================
// 自繪的那張示意圖（itinerary-map.js）回答得了「這一天是在同一區繞還是在城市裡
// 來回穿」，但它回答不了「這條路中間隔著一條河嗎」「這兩個點之間有沒有車站」——
// 因為它沒有底圖。這支檔案把行程畫在**真的街圖**上：真的海岸線、真的鐵路、
// 真的街廓，可以縮放平移。
//
// 為什麼不是 Google Maps JavaScript API：Dynamic Maps 按載入次數計費，而這個分頁
// 改一個停留時間就整份重畫 —— 掛一張計費地圖在上面等於每看一次行程付一次錢。
// 圖磚走 CARTO 的 OpenStreetMap 底圖（免金鑰、亮暗兩色各一份，正好對得上這個
// app 的主題），點、順序、路線仍然是我們自己的資料。要真的 Google 那一面（即時
// 路況、大眾運輸班次），每張圖右上角都留著「在 Google 地圖打開」。
//
// 三件事是刻意的：
//   1. **滾輪預設不縮放。** 一頁十七張地圖，滑鼠滾到地圖上就被吃掉捲動，
//      那不是地圖好用，那是頁面壞掉。點一下才啟用，滑出去自動關掉。
//   2. **每天那張捲到才建。** 十七張地圖同時開等於三百多個圖磚請求。
//      IntersectionObserver 讓沒看到的那幾天完全不花流量。
//   3. **載不到要講。** Leaflet 或圖磚拿不到的時候（離線、CDN 被擋），
//      畫面上不是一個灰框，是一句話加上原本那張自繪圖 —— 一個沉默的缺席
//      跟一個壞掉的功能，從使用者那邊看起來一模一樣。

const ITLMAP_LEAFLET = {
  css: 'https://cdn.jsdelivr.net/npm/leaflet@1.9.4/dist/leaflet.css',
  cssHash: 'sha384-sHL9NAb7lN7rfvG5lfHpm643Xkcjzp4jFvuavGOndn6pjVqS6ny56CAt3nsEVT4H',
  js: 'https://cdn.jsdelivr.net/npm/leaflet@1.9.4/dist/leaflet.js',
  jsHash: 'sha384-cxOPjt7s7Iz04uaHJceBmS+qpjv2JkIHNVcuOrM+YHwZOmJGBXI00mdUXEq65HTH',
};

// OpenStreetMap 的標準圖磚：彩色 —— 公園是綠的、水是藍的、鐵路看得出來是鐵路，
// 而且**地名是當地語言**（難波駅、浪速区），這對日本行程比英文轉寫好讀得多。
// 免金鑰、不計費。
//
// 換掉原本那組去飽和的灰底圖是使用者要的：灰底圖讓行程的顏色好認，但也讓地圖
// 看起來像一張線稿 —— 而人在看地圖的時候，綠色跟藍色本身就是資訊。
// 代價是底圖變花，所以圖釘那邊補了白圈與更深的陰影（見 itinerary-view.css）。
//
// 只有一份（沒有暗色版）。暗色主題底下用一層很輕的濾鏡壓亮度，不去改色相 ——
// 把彩色地圖硬轉成暗色會變成一團看不出東西的髒污。
const ITLMAP_TILES = {
  url: 'https://tile.openstreetmap.org/{z}/{x}/{y}.png',
};
const ITLMAP_ATTRIB = '&copy; <a href="https://www.openstreetmap.org/copyright" '
  + 'target="_blank" rel="noopener">OpenStreetMap</a> contributors';
const ITLMAP_MAX_NATIVE = 19;

let _itlmapLoading = null;   // Leaflet 的載入 promise（只載一次）
let _itlmapLive = [];        // 目前活著的地圖：{ node, map, tiles }
let _itlmapObserver = null;

/* ---------- 載入 Leaflet ---------- */

function itlmapEnsureLeaflet() {
  if (window.L && window.L.map) return Promise.resolve(true);
  if (_itlmapLoading) return _itlmapLoading;
  _itlmapLoading = new Promise(resolve => {
    const css = document.createElement('link');
    css.rel = 'stylesheet';
    css.href = ITLMAP_LEAFLET.css;
    css.integrity = ITLMAP_LEAFLET.cssHash;
    css.crossOrigin = 'anonymous';
    document.head.appendChild(css);

    const js = document.createElement('script');
    js.src = ITLMAP_LEAFLET.js;
    js.integrity = ITLMAP_LEAFLET.jsHash;
    js.crossOrigin = 'anonymous';
    js.async = true;
    js.onload = () => resolve(!!(window.L && window.L.map));
    js.onerror = () => resolve(false);
    document.head.appendChild(js);
  });
  return _itlmapLoading;
}

/* ---------- 版面上的位置 ----------
   HTML 由 itinerary-map.js 產生（跟其他地圖同一個地方決定要畫什麼），
   這裡只負責把已經在 DOM 上的容器變成一張活的地圖。 */

function itlmapContainerHtml(kind, dayIndex, label) {
  const day = dayIndex == null ? '' : ` data-day="${dayIndex}"`;
  return `<div class="itlmap" data-live="${kind}"${day}>
    <div class="itlmap-canvas" role="application" aria-label="${itmapEsc(label)}"></div>
    <div class="itlmap-status"><span class="spinner"></span> 載入地圖…</div>
  </div>`;
}

/* ---------- 掛載 ---------- */

function itlmapMountAll() {
  // 上一輪 render 的地圖連同 DOM 一起被換掉了。Leaflet 的實例還活著（計時器、
  // 事件、圖磚請求都還在），所以要自己收 —— 不收的話捲一次行程就多十七個。
  _itlmapLive = _itlmapLive.filter(entry => {
    if (document.body.contains(entry.node)) return true;
    try { entry.map.remove(); } catch (_) { /* 已經死了就算了 */ }
    return false;
  });

  const nodes = [...document.querySelectorAll('.itlmap[data-live]')].filter(n => !n._itlmap);
  if (!nodes.length) return;

  itlmapEnsureLeaflet().then(ok => {
    if (!ok) { nodes.forEach(node => itlmapFail(node)); return; }
    nodes.forEach(node => {
      if (node.dataset.live === 'overview') itlmapMount(node);
      else itlmapObserve(node);
    });
  });
}

function itlmapObserve(node) {
  if (!('IntersectionObserver' in window)) { itlmapMount(node); return; }
  if (!_itlmapObserver) {
    _itlmapObserver = new IntersectionObserver(entries => {
      entries.forEach(entry => {
        if (!entry.isIntersecting) return;
        _itlmapObserver.unobserve(entry.target);
        itlmapMount(entry.target);
      });
    }, { rootMargin: '320px 0px' });
  }
  _itlmapObserver.observe(node);
}

function itlmapFail(node, message) {
  if (!node || node._itlmapFailed) return;
  node._itlmapFailed = true;
  node.classList.add('itlmap-off');
  const status = node.querySelector('.itlmap-status');
  if (status) {
    status.textContent = message
      || '載不到街圖（可能是離線，或 CDN 被擋）。下面是自己畫的示意圖。';
  }
  // 真地圖沒有的時候，把原本退成「列印用」的那張自繪圖放回畫面上。
  document.querySelectorAll('.itmap.print-only').forEach(el => el.classList.add('fallback'));
}

function itlmapMount(node) {
  if (!node || node._itlmap) return;
  const spec = node.dataset.live === 'overview'
    ? itlmapOverviewSpec() : itlmapDaySpec(Number(node.dataset.day));
  if (!spec || !spec.points.length) {
    itlmapFail(node, '這裡還沒有帶座標的地點，所以畫不出地圖。');
    return;
  }
  const canvas = node.querySelector('.itlmap-canvas');
  if (!canvas) return;

  const map = L.map(canvas, {
    // 滾輪預設不吃：一頁十七張地圖，滾到哪張就被哪張攔下來的話，這一頁沒辦法讀。
    scrollWheelZoom: false,
    // 手機上拖曳地圖 = 拖不動頁面。小螢幕改成看圖為主，要細看的人按「在 Google
    // 地圖打開」——那裡本來就比嵌在頁面裡的一小塊好操作。
    dragging: !L.Browser.mobile,
    tap: false,
    zoomControl: true,
    attributionControl: true,
  });
  node._itlmap = map;
  const tiles = itlmapAddTiles(map);
  _itlmapLive.push({ node, map, tiles });

  spec.draw(map);
  if (spec.bounds.length > 1) {
    map.fitBounds(L.latLngBounds(spec.bounds), { padding: [26, 26], maxZoom: 16 });
  } else {
    map.setView(spec.bounds[0], 15);
  }

  // 點一下才給滾輪，滑出去就收回來。這是「地圖不要偷走頁面捲動」跟「真的想看的
  // 時候縮放要順手」之間唯一不用教學的解法。
  map.on('click', () => map.scrollWheelZoom.enable());
  canvas.addEventListener('mouseleave', () => map.scrollWheelZoom.disable());

  const status = node.querySelector('.itlmap-status');
  if (status) status.remove();
  node.classList.add('is-live');
  requestAnimationFrame(() => map.invalidateSize());
}

function itlmapAddTiles(map) {
  return [L.tileLayer(ITLMAP_TILES.url, {
    maxNativeZoom: ITLMAP_MAX_NATIVE, maxZoom: 19, attribution: ITLMAP_ATTRIB,
  }).addTo(map)];
}

// 圖磚只有一份彩色的，所以主題切換不用重載 —— 暗色底下那層壓亮度的濾鏡由 CSS
// 跟著 data-theme 走（.itlmap 的規則），換主題的那一刻就已經是對的。

/* ---------- 要畫什麼：一天 ---------- */

function itlmapDaySpec(dayIndex) {
  const day = itmapDay(dayIndex);
  if (!day || !day.points.length) return null;
  const stops = day.points.filter(p => p.kind !== 'anchor');
  const anchors = day.points.filter(p => p.kind === 'anchor');
  const core = (stops.length ? stops : day.points).map(p => [p.lat, p.lon]);
  const bounds = [...core];
  // 出遠門那幾天，住宿離景點三十公里。把住宿一起框進畫面的話，那一天真正要看的
  // 六個點會縮成中央的一個小點 —— 一張「這天怎麼走」的圖就變成一張「大阪到奈良
  // 很遠」的圖。所以住宿夠近才一起框；太遠就讓它留在畫面外（它還在圖上，
  // 縮小就看得到，而那一段路本來就有上面的時間軸在講）。
  if (stops.length && anchors.length && window.L) {
    const box = L.latLngBounds(core);
    const span = box.getNorthWest().distanceTo(box.getSouthEast()) || 1000;
    anchors.forEach(a => {
      const away = box.getCenter().distanceTo(L.latLng(a.lat, a.lon));
      if (away <= Math.max(span * 1.2, 2500)) bounds.push([a.lat, a.lon]);
    });
  }
  return {
    points: day.points,
    bounds,
    draw(map) {
      itlmapDrawLegs(map, day);
      day.points.forEach(point => itlmapPin(map, point, day, true));
    },
  };
}

/* ---------- 要畫什麼：整趟 ---------- */

function itlmapOverviewSpec() {
  const data = typeof itmapData === 'function' ? itmapData() : null;
  if (!data || !data.days.length) return null;
  const days = data.days.filter(d => d.points.length);
  const points = days.flatMap(d => d.points);
  if (points.length < 2) return null;
  return {
    points,
    bounds: points.map(p => [p.lat, p.lon]),
    draw(map) {
      // 十七天共用同一個住宿，就是十七個疊在同一個座標上的房子圖示 ——
      // 畫一次就夠了。
      const seenAnchor = new Set();
      days.forEach(day => {
        itlmapDrawLegs(map, day);
        // 整趟這張不編號：一百個點上寫一百個數字只會變成噪音，順序在下面
        // 每一天那張圖上，這裡要回答的是「範圍」。
        day.points.forEach(point => {
          if (point.kind === 'anchor') {
            const key = `${point.lat.toFixed(4)},${point.lon.toFixed(4)}`;
            if (seenAnchor.has(key)) return;
            seenAnchor.add(key);
          }
          itlmapPin(map, point, day, false);
        });
      });
      itlmapAreaLabels(map, days);
    },
  };
}

/* ---------- 點與線 ---------- */

function itlmapDrawLegs(map, day) {
  (day.legs || []).forEach(leg => {
    const a = day.points.find(p => p.seq === leg.from_seq);
    const b = day.points.find(p => p.seq === leg.to_seq);
    if (!a || !b) return;
    if (leg.polyline) {
      const pts = itmapDecode(leg.polyline);
      if (pts.length > 1) {
        itlmapLine(map, pts, day.color, { weight: 4.5, opacity: .95 });
        return;
      }
    }
    // 直線示意畫虛線。一條直線看起來跟一條路一樣像一條路 —— 在真的街圖上更像，
    // 所以更要分得出來（要真的路線的人按那一天的「描出實際路線」）。
    itlmapLine(map, [[a.lat, a.lon], [b.lat, b.lon]], day.color, {
      weight: 3, opacity: .85, dashArray: '7 7',
    }).bindTooltip('直線示意，不是實際路線', { sticky: true });
  });
}

// 彩色底圖上一條細線會消失在道路裡（OSM 的幹道本來就是紅的、橘的）。
// 所以每條線都先鋪一層白色的外框再畫顏色 —— 這是地圖學裡畫道路的老作法，
// 目的一樣：讓線在任何底色上都還是同一條線。
function itlmapLine(map, latlngs, color, opts) {
  L.polyline(latlngs, {
    color: '#fff', weight: (opts.weight || 3) + 3.5, opacity: .55,
    dashArray: opts.dashArray, lineCap: 'round', lineJoin: 'round', interactive: false,
  }).addTo(map);
  return L.polyline(latlngs, {
    color: itlmapColor(color), lineCap: 'round', lineJoin: 'round', ...opts,
  }).addTo(map);
}

function itlmapPin(map, point, day, numbered) {
  const anchor = point.kind === 'anchor';
  const label = anchor ? '⌂' : (numbered ? String(point.seq) : '');
  const size = anchor ? 22 : (numbered ? 26 : 14);
  const marker = L.marker([point.lat, point.lon], {
    icon: L.divIcon({
      className: `itlmap-pin ${anchor ? 'anchor' : ''} ${numbered ? '' : 'plain'}`,
      html: `<span style="--c:${itlmapColor(day.color)}">${itmapEsc(label)}</span>`,
      iconSize: [size, size], iconAnchor: [size / 2, size / 2],
    }),
    keyboard: false,
    riseOnHover: true,
  }).addTo(map);

  const when = point.planned_start
    ? `<div class="itlmap-pop-when">${itmapEsc(point.planned_start)}–${
        itmapEsc(point.planned_end || '')}</div>` : '';
  const link = `https://www.google.com/maps/search/?api=1&query=${point.lat},${point.lon}`;
  marker.bindPopup(`<div class="itlmap-pop">
    <div class="itlmap-pop-day" style="--c:${itlmapColor(day.color)}">Day ${day.day_index}${
      day.area && day.area.name ? `・${itmapEsc(day.area.name)}` : ''}</div>
    <b>${itmapEsc(point.name)}</b>${when}
    <a href="${link}" target="_blank" rel="noopener">在 Google 地圖打開 ↗</a>
  </div>`);
  marker.bindTooltip(`${anchor ? '' : `${point.seq}. `}${itmapEsc(point.name)}`,
    { direction: 'top', offset: [0, -size / 2] });
  return marker;
}

// 顏色是伺服器給的，而它會被寫進 style 屬性 —— 只放行 hex。
function itlmapColor(color) {
  return /^#[0-9a-fA-F]{3,8}$/.test(color || '') ? color : '#888888';
}

/* ---------- 區域名字 ----------
   Leaflet 不會替標籤避讓：十三個區域名在大阪市中心那個縮放層級會疊成一團。
   所以每次縮放／平移後自己量一次（量的是真的 DOM 方框，不是估的），
   點多的區先留，疊到的先藏起來 —— 放大之後它們自己會回來。 */

function itlmapAreaLabels(map, days) {
  const groups = new Map();
  days.forEach(day => {
    const name = (day.area && day.area.name) || null;
    if (!name) return;
    day.points.filter(p => p.kind !== 'anchor').forEach(p => {
      const rows = groups.get(name) || [];
      rows.push(p);
      groups.set(name, rows);
    });
  });
  if (!groups.size) return;

  const labels = [...groups.entries()].map(([name, points]) => {
    const lat = points.reduce((s, p) => s + p.lat, 0) / points.length;
    const lon = points.reduce((s, p) => s + p.lon, 0) / points.length;
    const marker = L.marker([lat, lon], {
      // 外面那層由 Leaflet 定位（它會寫 transform），所以置中與上移交給裡面
      // 這個 span —— 兩個 transform 疊在同一個元素上，後寫的會蓋掉定位。
      icon: L.divIcon({
        className: 'itlmap-area', html: `<span>${itmapEsc(name)}</span>`, iconSize: null,
      }),
      interactive: false, keyboard: false,
    }).addTo(map);
    return { marker, weight: points.length };
  }).sort((a, b) => b.weight - a.weight);

  const update = () => {
    const kept = [];
    // 先全部顯示再量，量完才決定藏誰 —— 邊量邊藏會讓後面的方框量到已經改過的版面。
    labels.forEach(l => l.marker.getElement() && l.marker.getElement().classList.remove('is-hidden'));
    labels.forEach(l => {
      const el = l.marker.getElement();
      const text = el && el.firstElementChild;
      if (!text) return;
      const box = text.getBoundingClientRect();
      const clash = kept.some(b => !(box.right < b.left - 4 || box.left > b.right + 4
        || box.bottom < b.top - 4 || box.top > b.bottom + 4));
      if (clash) el.classList.add('is-hidden');
      else kept.push(box);
    });
  };
  map.on('zoomend moveend', update);
  requestAnimationFrame(update);
}
