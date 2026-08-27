// ================= 世界地圖 =================
// 底圖（/ui/world.js）是等距圓柱投影的 1000x500 網格，這裡的每個機場都用同一組
// 公式落點，所以圓點和陸地永遠對得上。值是 [緯度, 經度]。
// 讀 CONFIG 而不是常數：地圖在 config 載入後才渲染。
const mapOrigin = () => CONFIG.home_origin;
// 機場座標由 /api/airports 提供（來源是 airports 表）。前端不再自己維護一份 ——
// 以前新增掃描目的地要記得回來補座標，忘了就整個目的地在地圖上消失。
let MAP_COORDS = {};

const MAP_W = 1000, MAP_H = 500;
// 太平洋置中：接縫落在大西洋 30°W，台北在中央偏左、美洲在右、歐洲在左，
// 從 TPE 出發的航線就不會有一半飛出畫面外。
const MAP_CENTER_LON = 150;
const MAP_X0 = MAP_CENTER_LON / 360 * MAP_W;
// 所有航點都落在這條緯度帶裡（最北 KEF 64°N、最南 MEL 37.7°S），南極與格陵蘭北端
// 都掐掉。實際顯示的高度會依容器比例再放寬，多出來的部分是海，不是黑邊。
const MAP_LAT_TOP = 72, MAP_LAT_BOTTOM = -50;
const MAP_BASE_VIEW = {
  x: MAP_X0,
  y: (90 - MAP_LAT_TOP) / 180 * MAP_H,
  w: MAP_W,
  h: (MAP_LAT_TOP - MAP_LAT_BOTTOM) / 180 * MAP_H,
};
const MAP_BAND_CENTER_Y = (90 - (MAP_LAT_TOP + MAP_LAT_BOTTOM) / 2) / 180 * MAP_H;
let MAP_ASPECT = MAP_BASE_VIEW.w / MAP_BASE_VIEW.h;
const MAP_MIN_W = MAP_W / 9;                     // 最多放大 9 倍
// 綠→紅五級，取自這個主題的 --green/--gold/--red 家族，落在淺色底圖上才夠清楚。
const MAP_TIER_COLORS = ['#15803D', '#65A30D', '#CA8A04', '#EA580C', '#DC2626'];

let _mapView = { ...MAP_BASE_VIEW };
let _mapPoints = [];              // 有座標也有價格的目的地
let _mapDeals = new Map();        // dest -> 依總價排序的行程
let _mapBreaks = [];              // 價格分級的四個切點
let _mapShowArcs = true;
let _mapHover = null;
let _mapSkeleton = false;         // 底圖是否已畫進 DOM
let _mapPaintQueued = false;
let _mapAssetPromise = null;
let _mapCoordsPromise = null;
let _mapRawData = null;           // 最後一次 /api/vacations 的回應，座標晚到時要拿它重建
let _mapRebuildQueued = false;
let _mapMissing = new Set();

function mapX(lon) {
  let x = (lon + 180) / 360 * MAP_W;
  if (x < MAP_X0) x += MAP_W;     // 接縫左側的經度改用右邊那份世界
  return x;
}
function mapY(lat) { return (90 - lat) / 180 * MAP_H; }

// 機場座標只有 ~9KB，跟 87KB 的底圖分開抓：座標一到就能把圓點算出來，
// 底圖仍然留到第一次開地圖分頁才載。
function ensureMapCoords() {
  if (Object.keys(MAP_COORDS).length) return Promise.resolve();
  if (_mapCoordsPromise) return _mapCoordsPromise;
  _mapCoordsPromise = fetch(`${API}/api/airports`)
    .then(res => res.ok ? res.json() : Promise.reject(new Error('機場資料載入失敗')))
    .then(data => { MAP_COORDS = data.coords || {}; })
    .catch(err => { _mapCoordsPromise = null; throw err; });
  return _mapCoordsPromise;
}

// 底圖有 87KB，只在第一次開地圖時才抓。
function ensureMapAsset() {
  if (window.FLIGHTCLAW_WORLD && Object.keys(MAP_COORDS).length) return Promise.resolve();
  if (_mapAssetPromise) return _mapAssetPromise;
  const basemap = window.FLIGHTCLAW_WORLD ? Promise.resolve() : new Promise((resolve, reject) => {
    const tag = document.createElement('script');
    tag.src = `${API}/ui/world.js`;
    tag.onload = () => resolve();
    tag.onerror = () => reject(new Error('底圖載入失敗'));
    document.head.appendChild(tag);
  });
  _mapAssetPromise = Promise.all([basemap, ensureMapCoords()])
    .then(() => undefined)
    .catch(err => { _mapAssetPromise = null; throw err; });
  return _mapAssetPromise;
}

function mapGraticule() {
  const d = [];
  for (let lon = -180; lon < 180; lon += 30) {
    const x = mapX(lon).toFixed(1);
    d.push(`M${x} 0L${x} ${MAP_H}`);
    d.push(`M${(+x + MAP_W).toFixed(1)} 0L${(+x + MAP_W).toFixed(1)} ${MAP_H}`);
  }
  for (let lat = -60; lat <= 80; lat += 20) {
    const y = mapY(lat).toFixed(1);
    d.push(`M0 ${y}L${MAP_W * 2} ${y}`);
  }
  return d.join('');
}

function buildMapSkeleton() {
  if (_mapSkeleton) return;
  const world = window.FLIGHTCLAW_WORLD;
  const svg = document.getElementById('wmap-svg');
  svg.setAttribute('preserveAspectRatio', 'xMidYMid meet');
  // 一個 <path> 一塊大陸，顏色交給 CSS 的 [data-continent] 選擇器。
  const landPaths = Object.entries(world.continents || {})
    .map(([name, d]) => `<path class="wmap-land" data-continent="${name}" d="${d}"></path>`)
    .join('');
  svg.innerHTML = `
    <defs>
      <g id="wmap-land-group">${landPaths}</g>
    </defs>
    <path class="wmap-grid" d="${mapGraticule()}"></path>
    <use href="#wmap-land-group" x="0"></use>
    <use href="#wmap-land-group" x="${MAP_W}"></use>
    <g id="wmap-arc-layer"></g>
    <g id="wmap-marker-layer"></g>`;
  _mapSkeleton = true;
  attachMapInteractions();
  recalcMapAspect();
  _mapView = { ...MAP_BASE_VIEW };
  applyMapView();
}

// viewBox 的高度跟著容器比例走：與其在上下留黑邊，不如多露一點海。
function recalcMapAspect() {
  const r = document.getElementById('wmap-svg').getBoundingClientRect();
  if (!r.width || !r.height) return false;
  const aspect = r.width / r.height;
  const h = Math.min(MAP_H, MAP_W / aspect);
  if (Math.abs(h - MAP_BASE_VIEW.h) < 0.5) return false;
  const zoom = MAP_BASE_VIEW.h / _mapView.h;     // 保住目前的放大倍率
  MAP_BASE_VIEW.h = h;
  MAP_BASE_VIEW.y = Math.min(Math.max(MAP_BAND_CENTER_Y - h / 2, 0), MAP_H - h);
  MAP_ASPECT = MAP_BASE_VIEW.w / h;
  _mapView.h = h / zoom;
  _mapView.w = _mapView.h * MAP_ASPECT;
  return true;
}

function applyMapView() {
  const v = _mapView;
  document.getElementById('wmap-svg')
    .setAttribute('viewBox', `${v.x.toFixed(2)} ${v.y.toFixed(2)} ${v.w.toFixed(2)} ${v.h.toFixed(2)}`);
  queueMapPaint();
}

function clampMapView() {
  const v = _mapView;
  v.w = Math.min(MAP_W, Math.max(MAP_MIN_W, v.w));
  v.h = v.w / MAP_ASPECT;
  // 世界畫了兩份（0..2000），所以在這個範圍內平移都還有陸地可看。
  v.x = Math.min(Math.max(v.x, 0), MAP_W * 2 - v.w);
  v.y = Math.min(Math.max(v.y, 0), MAP_H - v.h);
}

// viewBox 用 meet 對齊，實際畫面會留黑邊，換算座標時要把黑邊扣掉。
function mapClientToWorld(clientX, clientY) {
  const svg = document.getElementById('wmap-svg');
  const r = svg.getBoundingClientRect();
  const scale = Math.min(r.width / _mapView.w, r.height / _mapView.h) || 1;
  const padX = (r.width - _mapView.w * scale) / 2;
  const padY = (r.height - _mapView.h * scale) / 2;
  return {
    x: _mapView.x + (clientX - r.left - padX) / scale,
    y: _mapView.y + (clientY - r.top - padY) / scale,
    scale,
  };
}

// 一個 CSS 像素等於幾個世界座標單位 —— 圓點與字級靠它維持固定螢幕大小。
function mapUnit() {
  const svg = document.getElementById('wmap-svg');
  const r = svg.getBoundingClientRect();
  const scale = Math.min(r.width / _mapView.w, r.height / _mapView.h);
  return scale > 0 ? 1 / scale : _mapView.w / 1100;
}

function queueMapPaint() {
  if (_mapPaintQueued) return;
  _mapPaintQueued = true;
  requestAnimationFrame(() => { _mapPaintQueued = false; paintMapLayers(); });
}

function mapQuantileBreaks(prices) {
  const sorted = prices.slice().sort((a, b) => a - b);
  if (sorted.length < 5) return [];
  return [0.2, 0.4, 0.6, 0.8].map(q => sorted[Math.floor((sorted.length - 1) * q)]);
}

function mapTier(price) {
  if (!_mapBreaks.length) return 0;
  let t = 0;
  while (t < _mapBreaks.length && price > _mapBreaks[t]) t++;
  return t;
}

function mapMoneyShort(v) {
  if (v == null) return '—';
  return v >= 10000 ? `${(v / 10000).toFixed(1)}萬` : `${(v / 1000).toFixed(1)}千`;
}

// 一律往北弓起，看起來像實際的大圈航路。
function mapArcPath(x1, y1, x2, y2) {
  const dx = x2 - x1, dy = y2 - y1;
  const len = Math.hypot(dx, dy) || 1;
  let nx = -dy / len, ny = dx / len;
  if (ny > 0) { nx = -nx; ny = -ny; }
  const bow = Math.min(len * 0.18, 78);
  return `M${x1.toFixed(1)} ${y1.toFixed(1)}Q${(x1 + dx / 2 + nx * bow).toFixed(1)} `
       + `${(y1 + dy / 2 + ny * bow).toFixed(1)} ${x2.toFixed(1)} ${y2.toFixed(1)}`;
}

function mapLabelWidth(text, fontSize) {
  let em = 0;
  for (const ch of text) em += ch.charCodeAt(0) > 0x2e80 ? 1 : 0.56;
  return em * fontSize;
}

function paintMapLayers() {
  if (!_mapSkeleton) return;
  const arcLayer = document.getElementById('wmap-arc-layer');
  const markerLayer = document.getElementById('wmap-marker-layer');
  const unit = mapUnit();
  const origin = MAP_COORDS[mapOrigin()];
  const ox = mapX(origin[1]), oy = mapY(origin[0]);
  const zoom = MAP_W / _mapView.w;

  // 視野外的目的地不用畫，放大到單一區域時可以省下大半的節點。
  const pad = _mapView.w * 0.06;
  const visible = _mapPoints.filter(p =>
    p.x > _mapView.x - pad && p.x < _mapView.x + _mapView.w + pad &&
    p.y > _mapView.y - pad && p.y < _mapView.y + _mapView.h + pad);

  arcLayer.innerHTML = !_mapShowArcs ? '' : visible.map(p =>
    `<path class="wmap-arc${_mapHover === p.dest ? ' is-hot' : ''}" data-arc="${p.dest}"
           stroke="${MAP_TIER_COLORS[p.tier]}" d="${mapArcPath(ox, oy, p.x, p.y)}"></path>`
  ).join('');

  const fontSize = 11 * unit;
  const priceSize = 9.5 * unit;
  const gap = 1.5 * unit;
  const hits = (box, list) => list.filter(b =>
    box[0] - gap < b[2] && box[2] + gap > b[0] && box[1] - gap < b[3] && box[3] + gap > b[1]).length;
  const dotBoxes = visible.map(p => {
    const r = (7 - p.tier * 0.55) * unit;
    return [p.x - r, p.y - r, p.x + r, p.y + r];
  });
  // 出發地標籤是固定畫的，先佔位，其他標籤才不會壓上去。
  const originW = mapLabelWidth('台北 TPE', fontSize);
  const labelBoxes = [[ox - 12 * unit - originW, oy - fontSize, ox - 12 * unit, oy + fontSize * 0.4]];

  // 標籤試四個方位，硬條件只有「不能疊到別的標籤」；蓋到圓點是可以接受的
  // （字有描邊底），所以在同樣合法的位置裡挑蓋到最少點的那一個。
  function placeLabel(p, r) {
    const w = Math.max(mapLabelWidth(p.label, fontSize), mapLabelWidth(mapMoneyShort(p.price), priceSize));
    const off = r + 4 * unit;
    const spots = [
      { anchor: 'start',  dx: off,  cy: -1.5 * unit, x0: p.x + off },
      { anchor: 'end',    dx: -off, cy: -1.5 * unit, x0: p.x - off - w },
      { anchor: 'middle', dx: 0,    cy: -(off + priceSize * 1.5), x0: p.x - w / 2 },
      { anchor: 'middle', dx: 0,    cy: off + fontSize, x0: p.x - w / 2 },
    ];
    let best = null;
    for (const spot of spots) {
      const py = spot.cy + priceSize * 1.2;
      // cy/py 是相對圓點的位移（<text> 就是這樣定位的），碰撞要換成絕對座標比。
      const box = [spot.x0, p.y + spot.cy - fontSize, spot.x0 + w, p.y + py + priceSize * 0.3];
      if (box[0] < _mapView.x || box[2] > _mapView.x + _mapView.w) continue;
      if (box[1] < _mapView.y || box[3] > _mapView.y + _mapView.h) continue;
      if (hits(box, labelBoxes)) continue;
      const cost = hits(box, dotBoxes);
      if (!best || cost < best.cost) best = { ...spot, py, box, cost };
      if (cost === 0) break;
    }
    return best;
  }
  // 全球視角下同一個大洲的點會疊在一起，硬標「最便宜的前十名」只會全部落在東南亞。
  // 改成每個大洲標最便宜的那一個，標籤才散得開，也才一眼看得出各洲的水準。
  const wantLabels = new Set();
  if (zoom >= 2.2) {
    visible.slice(0, 40).forEach(p => wantLabels.add(p.dest));
  } else {
    const seen = new Set();
    for (const p of visible) {            // visible 已依價格排序
      const c = getContinent(p.dest);
      if (seen.has(c)) continue;
      seen.add(c);
      wantLabels.add(p.dest);
    }
  }

  const parts = [];
  visible.forEach(p => {
    const hot = _mapHover === p.dest;
    const r = (7 - p.tier * 0.55) * unit;
    const color = MAP_TIER_COLORS[p.tier];
    const halo = p.rank < 3 || hot
      ? `<circle class="wmap-halo" r="${(r * 2.3).toFixed(2)}" stroke="${color}"></circle>` : '';
    let label = '';
    if (hot || wantLabels.has(p.dest)) {
      const spot = placeLabel(p, r);
      if (spot) {
        labelBoxes.push(spot.box);
        label = `<text class="wmap-label" x="${spot.dx.toFixed(2)}" y="${spot.cy.toFixed(2)}"
                       text-anchor="${spot.anchor}" font-size="${fontSize.toFixed(2)}">${p.label}</text>
                 <text class="wmap-label wmap-label-price" x="${spot.dx.toFixed(2)}"
                       y="${spot.py.toFixed(2)}" text-anchor="${spot.anchor}"
                       font-size="${priceSize.toFixed(2)}">${mapMoneyShort(p.price)}</text>`;
      }
    }
    parts.push(`<g class="wmap-marker" data-dest="${p.dest}" transform="translate(${p.x.toFixed(2)} ${p.y.toFixed(2)})">
      ${halo}
      <circle class="wmap-dot" r="${(hot ? r * 1.35 : r).toFixed(2)}" fill="${color}"></circle>
      ${label}
    </g>`);
  });

  // 便宜的點畫在上面，出發地再蓋在最上層。標籤放左邊 —— TPE 右邊全是日韓的點。
  parts.reverse();
  parts.push(`<g class="wmap-origin" transform="translate(${ox.toFixed(2)} ${oy.toFixed(2)})">
    <circle class="wmap-origin-ring" r="${(9 * unit).toFixed(2)}"></circle>
    <circle class="wmap-origin-core" r="${(3.6 * unit).toFixed(2)}"></circle>
    <text class="wmap-label wmap-origin-label" x="${(-12 * unit).toFixed(2)}"
          y="${(3.6 * unit).toFixed(2)}" text-anchor="end"
          font-size="${(11 * unit).toFixed(2)}">台北 TPE</text>
  </g>`);

  markerLayer.innerHTML = parts.join('');
  const scaleEl = document.getElementById('wmap-scale');
  if (scaleEl) scaleEl.textContent = `${_mapPoints.length} 個目的地 · ×${zoom.toFixed(1)}`;
}

function paintMapChrome() {
  const legend = document.getElementById('wmap-legend');
  const chips = document.getElementById('wmap-chips');
  const focusRow = document.getElementById('wmap-focus-row');
  if (!legend) return;

  if (!_mapPoints.length) {
    legend.innerHTML = '';
    chips.innerHTML = '';
    focusRow.innerHTML = '';
    return;
  }

  legend.innerHTML = `<span>來回總價</span><div class="wmap-legend-scale">` +
    MAP_TIER_COLORS.map((c, i) => {
      const lo = _mapBreaks.length ? (i === 0 ? null : _mapBreaks[i - 1]) : null;
      const hi = _mapBreaks.length ? (i === MAP_TIER_COLORS.length - 1 ? null : _mapBreaks[i]) : null;
      const text = !_mapBreaks.length ? '' : hi == null ? `${mapMoneyShort(lo)}+`
        : lo == null ? `≤${mapMoneyShort(hi)}` : mapMoneyShort(hi);
      return `<div class="wmap-legend-step">
          <div class="wmap-legend-bar" style="background:${c}"></div>
          <span>${text}</span>
        </div>`;
    }).join('') + `</div><span>便宜 → 貴，分級依目前篩選結果的價格分佈</span>`;

  chips.innerHTML = '<span style="color:var(--muted);font-size:11px;align-self:center">最便宜</span>' +
    _mapPoints.slice(0, 6).map((p, i) => `<button type="button" class="wmap-chip"
        onmouseenter="setMapHover('${p.dest}')" onmouseleave="setMapHover(null)"
        onfocus="setMapHover('${p.dest}')" onblur="setMapHover(null)"
        onclick="showMapDest('${p.dest}')">
        <span class="wmap-chip-rank">${i + 1}</span>${p.label}
        <span class="wmap-chip-price">NT$${p.price.toLocaleString()}</span>
      </button>`).join('');

  const present = new Set(_mapPoints.map(p => getContinent(p.dest)));
  const regions = CONTINENT_ORDER.filter(c => present.has(c));
  focusRow.innerHTML = '<span style="color:var(--muted);font-size:11px;align-self:center;margin-right:2px">跳到</span>' +
    [['all', '全球'], ...regions.map(r => [r, r])].map(([key, label]) =>
      `<button type="button" class="btn btn-ghost btn-sm" onclick="focusMapRegion('${key}')">${label}</button>`
    ).join('');
}

// 地圖上那層蓋板：載入中、沒資料、底圖抓不到都走這裡。
function setMapNotice(text) {
  const empty = document.getElementById('wmap-empty');
  if (!empty) return;
  empty.textContent = text || '';
  empty.style.display = text ? '' : 'none';
}

function setMapData(data) {
  _mapRawData = data;
  // 座標是開地圖分頁時才抓的，但 /api/vacations 幾乎一定更早回來。那一次每個目的地
  // 都會被判成「缺座標」而被丟掉，之後又沒有人再跑一次 —— 圓點就永遠是空的。
  // 這裡先補抓座標，回來再用「最新」的那份資料重建一次。
  if (data && !Object.keys(MAP_COORDS).length && !_mapRebuildQueued) {
    _mapRebuildQueued = true;
    ensureMapCoords()
      .then(() => { _mapRebuildQueued = false; setMapData(_mapRawData); })
      .catch(() => { _mapRebuildQueued = false; });
  }
  const grouped = new Map();
  const push = d => {
    if (!d || !d.dest) return;
    if (!grouped.has(d.dest)) grouped.set(d.dest, []);
    grouped.get(d.dest).push(d);
  };
  // monthly_summary 每個目的地每個月一筆，覆蓋率最完整；top_deals 補上真正的最低價組合。
  (data?.monthly_summary || []).forEach(push);
  (data?.top_deals || []).forEach(push);

  _mapDeals = new Map();
  _mapPoints = [];
  _mapMissing = new Set();
  grouped.forEach((list, dest) => {
    const seen = new Set();
    const deals = list
      .filter(d => {
        const k = `${d.depart}|${d.return}`;
        if (seen.has(k)) return false;
        seen.add(k);
        return true;
      })
      .sort((a, b) => a.total_twd - b.total_twd);
    _mapDeals.set(dest, deals);
    const coord = MAP_COORDS[dest];
    if (!coord) { _mapMissing.add(dest); return; }
    if (!deals.length) return;
    const best = deals[0];
    _mapPoints.push({
      dest,
      best,
      label: best.dest_label || data?.dest_labels?.[dest] || dest,
      price: best.total_twd,
      x: mapX(coord[1]),
      y: mapY(coord[0]),
      count: deals.length,
    });
  });

  // 座標還沒到的那一輪，_mapMissing 會是「全部目的地」，不是真的缺座標，別誤報。
  if (_mapMissing.size && Object.keys(MAP_COORDS).length) {
    console.warn('[world map] 缺少座標，這些目的地不會出現在地圖上：', [..._mapMissing].join(', '));
  }
  _mapPoints.sort((a, b) => a.price - b.price);
  _mapBreaks = mapQuantileBreaks(_mapPoints.map(p => p.price));
  _mapPoints.forEach((p, i) => { p.rank = i; p.tier = mapTier(p.price); });

  paintMapChrome();
  setMapNotice(mapEmptyNotice());
  if (_trendView === 'map') renderWorldMap();
}

// 座標還在路上時不能說「沒有目的地」—— 那是還沒算，不是真的沒有。
function mapEmptyNotice() {
  if (_mapPoints.length) return '';
  if (_mapRebuildQueued || !Object.keys(MAP_COORDS).length) return '正在整理各目的地最低票價…';
  return '目前條件下沒有可畫在地圖上的目的地';
}

async function renderWorldMap() {
  try {
    if (!window.FLIGHTCLAW_WORLD || !Object.keys(MAP_COORDS).length) {
      setMapNotice('地圖載入中…');
    }
    await ensureMapAsset();
    buildMapSkeleton();
    if (recalcMapAspect()) { clampMapView(); applyMapView(); }
    setMapNotice(mapEmptyNotice());
    queueMapPaint();
  } catch (e) {
    setMapNotice(`地圖底圖載入失敗：${e.message}`);
  }
}

function setMapHover(dest) {
  if (_mapHover === dest) return;
  _mapHover = dest;
  queueMapPaint();
  const tip = document.getElementById('wmap-tip');
  if (!dest) {
    tip.classList.remove('open');
    tip.setAttribute('aria-hidden', 'true');
    return;
  }
  const p = _mapPoints.find(x => x.dest === dest);
  if (!p) return;
  const d = p.best;
  tip.innerHTML = `
    <div><span class="wmap-tip-city">${p.label}</span><span class="wmap-tip-code">${p.dest}</span></div>
    <div class="wmap-tip-price">NT$${p.price.toLocaleString()}</div>
    <div class="wmap-tip-meta">${d.depart} → ${d.return} · ${d.nights}晚</div>
    <div class="wmap-tip-meta">${[d.out_airline, d.ret_airline].filter(Boolean).join(' / ') || '航空公司資料待更新'}</div>
    <div class="wmap-tip-hint">點一下看這個目的地的 ${p.count} 個組合</div>`;
  positionMapTip(p);
}

function positionMapTip(p) {
  const wrap = document.getElementById('wmap-wrap');
  const svg = document.getElementById('wmap-svg');
  const tip = document.getElementById('wmap-tip');
  const r = svg.getBoundingClientRect();
  const wrapRect = wrap.getBoundingClientRect();
  const scale = Math.min(r.width / _mapView.w, r.height / _mapView.h) || 1;
  const padX = (r.width - _mapView.w * scale) / 2;
  const padY = (r.height - _mapView.h * scale) / 2;
  const left = (r.left - wrapRect.left) + padX + (p.x - _mapView.x) * scale;
  const top = (r.top - wrapRect.top) + padY + (p.y - _mapView.y) * scale;
  tip.style.left = `${Math.min(Math.max(left, 96), wrapRect.width - 96)}px`;
  tip.style.top = `${Math.max(top - 14, tip.offsetHeight + 6)}px`;
  tip.classList.add('open');
  tip.setAttribute('aria-hidden', 'false');
}

function showMapDest(dest) {
  const deals = (_mapDeals.get(dest) || []).slice(0, 12);
  if (!deals.length) return;
  const label = _mapPoints.find(p => p.dest === dest)?.label || dest;
  showDealsPopup(`台北 → ${label}`,
    `${deals.length} 個行程選擇 · 依來回總價排列`, deals);
}

function toggleMapArcs() {
  _mapShowArcs = !_mapShowArcs;
  document.getElementById('wmap-arc-toggle').textContent = _mapShowArcs ? '隱藏航線' : '顯示航線';
  queueMapPaint();
}

function focusMapRegion(key) {
  if (key === 'all' || !_mapPoints.length) {
    _mapView = { ...MAP_BASE_VIEW };
    clampMapView();
    applyMapView();
    return;
  }
  const pts = _mapPoints.filter(p => getContinent(p.dest) === key);
  if (!pts.length) return;
  const xs = pts.map(p => p.x), ys = pts.map(p => p.y);
  const cx = (Math.min(...xs) + Math.max(...xs)) / 2;
  const cy = (Math.min(...ys) + Math.max(...ys)) / 2;
  const spanX = Math.max(...xs) - Math.min(...xs);
  const spanY = Math.max(...ys) - Math.min(...ys);
  // 留白給標籤，單點區域也要有一個合理的最小範圍。
  const w = Math.max(spanX * 1.5, spanY * 1.5 * MAP_ASPECT, MAP_W / 7);
  _mapView = { x: cx - w / 2, y: cy - w / MAP_ASPECT / 2, w, h: w / MAP_ASPECT };
  clampMapView();
  applyMapView();
}

function attachMapInteractions() {
  const wrap = document.getElementById('wmap-wrap');
  const svg = document.getElementById('wmap-svg');

  wrap.addEventListener('wheel', e => {
    e.preventDefault();
    const at = mapClientToWorld(e.clientX, e.clientY);
    const factor = Math.exp(-e.deltaY * 0.0016);
    const before = _mapView.w;
    _mapView.w = Math.min(MAP_W, Math.max(MAP_MIN_W, _mapView.w / factor));
    const k = _mapView.w / before;
    // 讓游標底下那一點維持不動
    _mapView.x = at.x - (at.x - _mapView.x) * k;
    _mapView.y = at.y - (at.y - _mapView.y) * k;
    clampMapView();
    applyMapView();
    if (_mapHover) setMapHover(null);
  }, { passive: false });

  // 縮放倍率在拖曳過程中不變，所以用畫面位移除以倍率就是要平移的世界座標。
  // 指標捕捉要等真的動起來才設 —— 一按下去就捕捉的話，click 會被重新指向 wrap，
  // 圓點就再也收不到點擊了。
  let drag = null;
  wrap.addEventListener('pointerdown', e => {
    if (e.button !== 0) return;
    drag = { id: e.pointerId, cx: e.clientX, cy: e.clientY, moved: 0, captured: false,
             ox: _mapView.x, oy: _mapView.y };
  });
  wrap.addEventListener('pointermove', e => {
    if (!drag || e.pointerId !== drag.id) return;
    const dx = e.clientX - drag.cx, dy = e.clientY - drag.cy;
    drag.moved = Math.max(drag.moved, Math.hypot(dx, dy));
    if (!drag.captured) {
      if (drag.moved <= 3) return;
      wrap.setPointerCapture(e.pointerId);
      wrap.classList.add('is-panning');
      drag.captured = true;
    }
    const r = svg.getBoundingClientRect();
    const scale = Math.min(r.width / _mapView.w, r.height / _mapView.h) || 1;
    _mapView.x = drag.ox - dx / scale;
    _mapView.y = drag.oy - dy / scale;
    clampMapView();
    applyMapView();
  });
  const endDrag = e => {
    if (!drag || (e && e.pointerId !== drag.id)) return;
    wrap.classList.remove('is-panning');
    setTimeout(() => { drag = null; }, 0);
  };
  wrap.addEventListener('pointerup', endDrag);
  wrap.addEventListener('pointercancel', endDrag);

  svg.addEventListener('pointerover', e => {
    if (e.pointerType && e.pointerType !== 'mouse') return;
    const g = e.target.closest?.('.wmap-marker');
    if (g) setMapHover(g.dataset.dest);
  });
  svg.addEventListener('pointerout', e => {
    const g = e.target.closest?.('.wmap-marker');
    if (g && !g.contains(e.relatedTarget)) setMapHover(null);
  });
  svg.addEventListener('click', e => {
    if (drag && drag.moved > 4) return;      // 拖曳結束的那一下不算點擊
    const g = e.target.closest?.('.wmap-marker');
    if (g) showMapDest(g.dataset.dest);
  });

  window.addEventListener('resize', () => {
    if (_trendView !== 'map') return;
    if (recalcMapAspect()) { clampMapView(); applyMapView(); }
    else queueMapPaint();
  });
}

// Every YYYY-MM the scope's date range touches: two for the LNY window,
// thirteen for the rolling year.
