const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function makeItinContext() {
  const escapeHtml = s => String(s ?? '')
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;');
  const elements = {};
  const context = {
    API: '',
    escapeHtml,
    icon: () => '',
    document: {
      addEventListener() {},
      getElementById: id => elements[id] || null,
      querySelector: () => null,
      querySelectorAll: () => [],
    },
    window: {},
    matchMedia: () => ({ matches: true }),
    _elements: elements,
  };
  vm.createContext(context);
  vm.runInContext(
    fs.readFileSync(require.resolve('../../flightclaw/ui/js/itinerary.js'), 'utf8'),
    context,
  );
  return context;
}

test('research spot card renders photo, dish prices, facts, cross-source consensus badge, YT timestamp link, and strips unsafe URLs', () => {
  const ctx = makeItinContext();
  const html = ctx.itinResearchSpotCardHtml({
    name: '美津の大阪燒',
    local_name: '美津の',
    category: 'food',
    area: '道頓堀',
    address: '大阪市中央區道頓堀1-4-15',
    station_hint: '難波站步行 5 分',
    hours_hint: '11:00–22:00',
    photo_url: 'https://mimigo.tw/uploads/mizuno.jpg',
    google_maps_url: 'https://www.google.com/maps/search/?api=1&query=mizuno',
    summary: '排隊必吃山藥燒',
    recommended_items: [{ name: '山藥燒', price: '¥1,650' }, { name: '蔥燒', price: '¥1,400' }],
    highlights: ['山藥燒', '蔥燒'],
    tips: ['建議下午離峰前往'],
    price_hint: '約 ¥1,600',
    tags: ['必吃'],
    mention_count: 2,
    web_mentions: 1,
    youtube_mentions: 1,
    cross_source: true,
    mentions: [
      {
        source_type: 'youtube',
        author: '綸 6Journal',
        timestamp: '03:25',
        url: 'https://www.youtube.com/watch?v=abc&t=205s',
        quote: '外酥內嫩超好吃',
      },
      {
        source_type: 'web',
        author: 'bad.example',
        url: 'javascript:alert(1)',
        quote: '不合法網址不可輸出成連結',
      },
    ],
  }, 0);

  assert.match(html, /https:\/\/mimigo\.tw\/uploads\/mizuno\.jpg/);
  assert.match(html, /山藥燒.*¥1,650/);
  assert.match(html, /價位：約 ¥1,600/);
  assert.match(html, /大阪市中央區道頓堀1-4-15/);
  assert.match(html, /文章＋YT 一致推薦（2 來源）/);
  assert.match(html, /https:\/\/www\.youtube\.com\/watch\?v=abc&amp;t=205s/);
  assert.match(html, /03:25/);
  assert.doesNotMatch(html, /javascript:alert/);
  assert.match(html, /排為午餐/);
  assert.match(html, /data-itin-action="research-add"/);
});

test('meal modal nearby card deduplicates Michelin award badge and renders photo, price, and recommended dish', () => {
  const ctx = makeItinContext();
  const html = ctx.itinMealModalNearbyCardHtml({
    name: '銀座 篝 本店',
    type: '拉麵',
    photo_url: 'https://tse2.mm.bing.net/th?q=kagari',
    price_text: '約 ¥1,000–1,800（參考）',
    recommended_dishes: ['濃厚雞白湯拉麵'],
    guide: { award: 'Bib Gourmand', signature_dish: '濃厚雞白湯拉麵', url: 'https://guide.michelin.com/kagari' },
    walk: { metres: 1200, minutes: 13 },
    lat: 35.6716,
    lon: 139.7614,
  }, 0, 'lunch');

  assert.equal((html.match(/Bib Gourmand/g) || []).length, 1);
  assert.equal((html.match(/濃厚雞白湯拉麵/g) || []).length, 1);
  assert.match(html, /https:\/\/tse2\.mm\.bing\.net\/th\?q=kagari/);
  assert.match(html, /約 ¥1,000–1,800/);
  assert.match(html, /米其林指南/);
});
