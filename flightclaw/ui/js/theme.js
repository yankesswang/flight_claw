/* 亮／暗主題切換。

機制照抄 alpha_note 的 theme.js（同一個人維護的另一個 app，見那份檔案）——
localStorage 存一個三態偏好（light / dark / system），點一下循環，
`system` 用 `prefers-color-scheme` 解析成當下實際要用哪一色。維持同一套機制
是刻意的：使用者在兩個 app 之間切換時，不用重新學一次「點這顆會怎樣」。

跟 alpha_note 不一樣的地方只有 icon 的來源 —— 這裡走這個專案既有的 icon()
系統（icons.js 的 24×24 stroke SVG），不是另外塞一份 SVG 字串，理由是
icons.js 自己就寫著「用 currentColor 是為了跟著 light/dark tokens 走」，
再造一份等於違背那句話。

**這支檔案要在 `<head>` 裡同步載入、在畫面畫出來之前就跑完 `apply(read())`**——
不然使用者存的是暗色，畫面卻先閃一下亮色再變暗，那個閃爍比沒有主題切換更
讓人不舒服（`index.html` 早就為了同一個理由把入口頁帶上
`Cache-Control: no-cache`，這裡是同一個「不要讓使用者看到中間狀態」原則）。
*/
(function (global) {
  const KEY = 'flightclaw.theme';
  const DEFAULT = 'light';

  function read() {
    try {
      const v = localStorage.getItem(KEY);
      return v === 'dark' || v === 'system' ? v : DEFAULT;
    } catch (_) {
      // 私密瀏覽模式擋 localStorage 就當作沒存過，退回預設，不讓例外炸掉載入。
      return DEFAULT;
    }
  }

  function write(pref) {
    try { localStorage.setItem(KEY, pref); } catch (_) { /* 存不了就算了 */ }
  }

  function resolve(pref) {
    if (pref === 'system') {
      return (global.matchMedia && global.matchMedia('(prefers-color-scheme: dark)').matches)
        ? 'dark' : 'light';
    }
    return pref;
  }

  function apply(pref) {
    const actual = resolve(pref);
    const root = document.documentElement;
    root.setAttribute('data-theme', actual);
    root.style.colorScheme = actual;
    // 手機瀏覽器網址列跟著主題換色，跟 index.html 的狀態列顏色是同一件事。
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute('content', actual === 'dark' ? '#0A0A0B' : '#FFFFFF');
    // CSS 的顏色靠 token 自己跟著換，但畫布類的東西（地圖圖磚）換不了 ——
    // 它們要自己重畫一次。廣播出去，誰需要誰接。
    try {
      global.dispatchEvent(new CustomEvent('flightclaw:themechange', { detail: actual }));
    } catch (_) { /* 老瀏覽器沒有 CustomEvent 建構式，主題照樣會換 */ }
    return actual;
  }

  const LABEL = { light: '亮色', dark: '暗色', system: '跟隨系統' };
  const ICON_OF = { light: 'sun', dark: 'moon', system: 'monitor' };
  const NEXT = { light: 'dark', dark: 'system', system: 'light' };

  const Theme = {
    get: read,
    label: () => LABEL[read()],
    // 開頁當下就套用一次，避免 body 還沒套上屬性就先畫了一次錯的顏色。
    apply: () => apply(read()),
    set(pref) { write(pref); return apply(pref); },
    cycle() { return Theme.set(NEXT[read()]); },
    // 綁在按鈕上：畫圖示、掛點擊循環、跨分頁同步（另一個分頁按了，這頁也要換）。
    bindButton(el) {
      if (!el) return;
      const paint = () => {
        const pref = read();
        const svg = typeof icon === 'function' ? icon(ICON_OF[pref], { size: 15 }) : '';
        el.innerHTML = `${svg}<span>${LABEL[pref]}</span>`;
        el.title = `主題：${LABEL[pref]}（點擊切換）`;
      };
      el.addEventListener('click', () => { Theme.cycle(); paint(); });
      global.addEventListener('storage', e => {
        if (e.key === KEY) { apply(read()); paint(); }
      });
      // system 偏好本身變了（作業系統切換日夜模式）也要跟著動，但只在使用者
      // 目前選的就是「跟隨系統」時才生效 —— 明確選了亮或暗的話，系統怎麼變
      // 都不該覆蓋使用者自己的選擇。
      const mq = global.matchMedia && global.matchMedia('(prefers-color-scheme: dark)');
      if (mq && mq.addEventListener) {
        mq.addEventListener('change', () => { if (read() === 'system') { apply('system'); paint(); } });
      }
      paint();
    },
  };

  apply(read());
  global.FlightClawTheme = Theme;
})(window);
