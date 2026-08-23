# FlightClaw Telegram 推送規則

## 每日排程

| 任務 | 時間 | 說明 |
|------|------|------|
| `daily_check.py` | 每天 09:00 | 更新手動追蹤航班價格，發 Telegram 日報 |
| `scan_fullyear.py` | 每天 03:00 | 掃描 TPE ↔ NRT/HND/KIX/ICN 全年來回價格 |

由 launchd 管理（非 cron），設定檔位於：
- `~/Library/LaunchAgents/com.flightclaw.checkprices.plist`
- `~/Library/LaunchAgents/com.flightclaw.scanfullyear.plist`

---

## Telegram 日報格式

每次 `daily_check.py` 執行完畢，**只發一則**彙整訊息。

### 有提醒時

```
✈️ FlightClaw 每日報告 05/20
更新 185 筆 ｜ 2 則提醒

台北(TPE) → 東京成田(NRT)
  去 2027-02-04 回 2027-02-09
  🕐 去 08:30→13:45  回 18:00→22:15
  41,614 TWD • GK
  📉 跌 12%（47,200→41,614 TWD）
  🔥 BUY NOW（68分）
  Google Flights

台北(TPE) → 大阪(KIX)
  去 2027-02-04 回 2027-02-09
  🕐 去 07:15→11:00  回 16:30→20:45
  36,710 TWD • GK
  🎯 達目標價 40,000 TWD
  Google Flights
```

### 無提醒時

```
✈️ FlightClaw 每日報告 05/20
已更新 185 筆，3 查無結果，0 錯誤
今日無特別提醒。
```

---

## 提醒觸發條件

每筆航班獨立計算，符合以下**任一條件**即列入日報：

### 1. 📉 價格下跌 ≥ 8%
- 比較對象：資料庫最新一筆歷史價格（上次 daily_check 記錄的值）
- 公式：`(前次價格 - 當前價格) / 前次價格 × 100 ≥ 8`
- 顯示：跌幅百分比 + 前後價格對比

### 2. 🎯 達到目標價
- 追蹤時設定的 `target_price`
- 條件：`當前價格 ≤ target_price`
- 若未設定目標價則不觸發此條件

### 3. 🔥 BUY NOW 建議
- 由 `advice.py` 的 `build_price_advice()` 計算評分
- 條件：`score ≥ 65`（滿分 100）
- 評分計算依據：
  - 距歷史低點的百分比（+30 分最高）
  - 近期價格趨勢（下降 +20，上升 -10）
  - 距目標價差距（+25 分最高）
  - 出發日接近程度（14 天內 +15，30 天內 +10）

---

## 訊息數量上限

- 每則日報最多顯示 **5 筆**提醒航班
- 超過 5 筆時，顯示「…及另外 N 則（詳見 check.log）」
- 完整記錄存於 `logs/check.log`

---

## 價格說明

- **手動追蹤航班**（183 筆來回、2 筆單趟）：價格為去程＋回程**合計**
- **全年掃描資料**（`-OW` 結尾）：單趟價格，供 portal 假期分析使用

---

## 設定參數

位於 `scripts/daily_check.py`：

| 參數 | 預設值 | 說明 |
|------|--------|------|
| `_DROP_THRESHOLD_PCT` | `8.0` | 觸發價格下跌提醒的跌幅門檻（%） |
| `_MAX_ALERTS` | `5` | 單則日報最多顯示的提醒數量 |

---

## Telegram 設定

從 `flight_claw/.env` 讀取（真實環境變數優先）：

```
TELEGRAM_TOKEN=<bot token>
ADMIN_ID=<chat id>
```

本機的值放在上層共用的 `Arthur_App/.env`，`flight_claw/.env` 只有一行指標：

```
FLIGHTCLAW_ENV_FILE=../.env
```

以前這個上層路徑是寫死的（`env_config.APP_ROOT`），意思是別人 clone 到其他目錄結構下
就完全讀不到設定。現在預設只讀 `flight_claw/.env`，要用別的位置才需要指過去。

---

# 爬蟲抗限流架構

## 為什麼需要

Google 對 `GetShoppingResults` RPC 端點的限流是**逐 IP + 逐端點**的，而且被限流時
**不回 429，改成每個請求都回空結果** —— 跟「這條航線還沒開賣」長得一模一樣。

實測（2026-08-23 03:38，`scan_fullyear` 剛在 03:06 跑完全球掃描）：

| 路徑 | 端點 | 結果 |
|------|------|------|
| fli RPC（直連） | `GetShoppingResults` | 全空（TPE→NRT、LAX→JFK 都一樣） |
| fli RPC（Playwright 真瀏覽器） | 同上 | 全空 |
| fli 價格圖 `SearchDates` | `GetCalendarPicker` | 0 筆 |
| **fast-flights** | `/travel/flights` 公開頁 | **正常回價（TPE→NRT NT$5,364）** |

同一個 IP、同一分鐘：**換瀏覽器沒用，換端點有用**。這就是整套設計的依據。

## 三層機制

```
search_utils._raw_search()
        │
        ├─ FetcherChain ──► DirectFetcher   (curl-cffi + 輪替 proxy)
        │       │           PlaywrightFetcher (真瀏覽器 cookie，慢，備援)
        │       └─ 被軟限流 → bench 該 fetcher/proxy，換下一個「立刻重試」
        │                    （沒有替代出口時才退回原本的 sleep 冷卻）
        │
scan_fullyear.fetch_cheapest()
        └─ fli 查無結果 → oneway_sources (fast-flights，公開頁端點) 再問一次
```

| 層 | 檔案 | 開關 | 解決什麼 |
|----|------|------|----------|
| Proxy 輪替 | `flightclaw/scripts/proxy_pool.py` | `FLIGHTCLAW_PROXIES` | 換 IP 而不是睡 90s；可拉高 `WORKERS` |
| 可插拔 fetcher | `flightclaw/scripts/fetchers.py` | `FLIGHTCLAW_FETCHERS` | 換傳輸方式；`test_playwright.py` 正式化 |
| 第二來源 | `flightclaw/scripts/oneway_sources.py` | `FLIGHTCLAW_ONEWAY_FALLBACK` | **換端點**，唯一實測有效的解法 |

設定項全部列在 `.env.example`，**預設全關 = 行為與改動前完全相同**。

## 為什麼 fast-flights 只用在單程

`fast-flights`（AWeirdDev/flights）不能拿來取代 fli，兩個硬限制：

1. **沒有 booking token** —— portal 和 Telegram 日報的「Google Flights」深連結
   靠 `_extract_booking_token()` 從 RPC 回應 `item[8]` 挖出的 `tfs` protobuf。
   fast-flights 的 `Flights` model 沒有這個欄位。
2. **來回票只做一次查詢** —— 回傳的是去程清單，價格是「這個去程能配到的最便宜
   總價」，不是特定去程+回程配對的實際總價，也沒有回程起降時間。這正是
   `search_utils.offer_total()` docstring 記錄的 double-count 陷阱。

所以追蹤的 183 筆來回票必須留在 fli 的兩段式流程，fast-flights 只補
全年掃描的 `-OW` 單程列 —— 那裡只存「每天最低價」，剛好不需要上面兩樣東西。

**價格圖（`SearchDates`）沒有 fallback**：fast-flights 沒有對應的日期區間 API，
逐日問會從每條航線 6 次請求變成 365 次。這條路只能靠 proxy。

## ⚠️ 套件命名陷阱

PyPI 上的 `flights` 是 **punitarani/fli**（`import fli`），
**不是** AWeirdDev/flights —— 後者叫 **`fast-flights`**。兩個無關的專案撞名。
`pyproject.toml` 已加註解標明。

## 建議開啟順序

1. `FLIGHTCLAW_ONEWAY_FALLBACK=1` —— 零成本、實測直接有效
2. 有 proxy 再設 `FLIGHTCLAW_PROXIES`，同時把 `FLIGHTCLAW_SCAN_WORKERS` 拉到 3×池大小
3. `FLIGHTCLAW_FETCHERS=direct,playwright` —— 目前實測幫助有限，
   只有在搭配 proxy（換 IP）時才值得開

---

# 介面結構（資料範圍 × 檢視）

介面只有三個分頁：**低價地圖（預設）／搜尋航班／AI 助理**。
「我的追蹤」以前是獨立分頁，2026-08-23 併進低價地圖，成為**資料範圍**的一半。

低價地圖分頁是一個二維的組合：**選一個資料範圍，再選一種檢視**。

```
資料範圍  ─ 掃描窗口 ─ 2027 春節窗口 / 未來一年 / 自訂區間     （排程掃回來的全網票價）
          └ 追蹤看板 ─ 聖殿節追蹤 / 過年 / 秋季賞楓 / … / 全部  （自己加入追蹤的航班）
                ↓
檢視      日曆 / 世界地圖 / 趨勢圖 / 列表
```

**兩排按鈕，同一個層級、同一種樣式**：對使用者來說「秋季賞楓」和「2027 春節窗口」
都只是「我現在要看哪一批航班」。選了之後，下面四種檢視照樣可用。

| 檢視 | 掃描窗口 | 追蹤看板 |
|------|----------|----------|
| 日曆 | 每天最低來回總價 | 每天最低的追蹤價 |
| 世界地圖 | 每個目的地最低價（見下一節） | 這個看板涵蓋的目的地 |
| 趨勢圖 | 每月最低價折線（×目的地） | 每個掃描日的最低追蹤價折線（×目的地） |
| 列表 | Top 50 組合表格 | 追蹤標的表格 |

## 兩邊的「列表」是同一種東西

四個檢視的名字兩邊完全一樣，**列表尤其刻意做成同一種呈現**：一張可點欄位標題
排序的表格，同一套樣式（CSS 由 `#trends-table` 與 `#tracked-list` 共用）、同一種
三段式排序（遞增 → 遞減 → 回到預設）。差別只在欄位：

| | 欄位 |
|---|---|
| 掃描窗口 | `#` 目的地 出發 回程 天數 去程 回程 總計 vs低點 航空 **追蹤** ↗ |
| 追蹤看板 | `#` 目的地 出發 回程 天數 目前價 歷史低點 vs低點 前次 走勢 建議 目標價 航空 **移除** |

追蹤看板的表格點任一列會開詳情抽屜（完整歷史走勢＋買點理由），表格上方保留
統計摘要與新增追蹤表單。

## 看板篩選（分區與目的地）

掃描窗口有「趨勢篩選」，追蹤看板有對應的「**看板篩選**」（`#trend-board-controls`），
同一個多選選單元件，切換 scope 時兩塊面板互斥顯示。

差別在**分組粒度**：掃描窗口涵蓋 97 個遍佈全球的目的地，所以按洲分組
（`getContinent()`）；看板的目的地通常擠在一兩個洲裡，按洲分等於沒分，
所以看板改用細一級的 `getRegion()` —— 日本 北海道／日本 關東（東京）／
日本 關西（大阪）／韓國…，那才是使用者說的「分區」。

- 每個目的地標出該看板有幾筆（`_boardDestCounts`）
- 分區可整組全選；面板右上另有「全選／全不選」
- 換看板一律重新全選，不會沿用上一個看板的勾選狀態
- **篩選同時套用到四個視角**（`renderBoardViews()` 一次重畫日曆／地圖／趨勢圖／列表）——
  只改列表的話，日曆和地圖還停在全部資料上，看起來就像篩選沒生效
- 頁首的 TRACKED 會顯示 `已篩選/總數`（例如 `6/47`）；全不選時提示
  「請至少勾選一個分區或目的地」

`_trackedAllFlights` 永遠是整個看板的原始資料，`visibleBoardFlights()` 才是套過
篩選的結果 —— `renderTracked()` 收到的已經是篩選後的，不要在裡面再篩一次。

⚠️ 按鈕一律叫「**列表**」。中間一度把看板的叫「追蹤清單」，結果是「低價地圖的
列表不見了」—— 名字不一樣就等於找不到。要改名前先想清楚這件事。

## 關鍵函式

| 函式 | 做什麼 |
|------|--------|
| `isBoardScope()` / `scopeBoardName()` | `_trendScope` 是 `'lny'\|'year'\|'custom'` 還是 `'board:<看板名>'` |
| `switchTrendScope(scope)` | 兩種範圍共用的入口；看板分支收起 `#trend-scan-controls` 並改頁首 |
| `trackedToCombos(flights)` | **接合點**：把追蹤航班轉成 `/api/vacations` 的組合形狀 |
| `applyBoardData(flights)` | 一次餵給日曆／地圖／趨勢圖／清單四個算繪函式 |
| `renderBoardScopes()` | 把看板畫成資料範圍列上的按鈕（含管理模式） |
| `renderBoardChart(flights)` | 看板專用趨勢圖：橫軸是掃描日，不是月份 |
| `renderTrackedTable()` / `TRACKED_COLUMNS` | 看板的列表，和掃描列表同一套表格與排序機制 |
| `updateBoardDestOptions()` / `renderBoardDestPicker()` | 看板的分區／目的地多選選單（按 `getRegion()` 分組） |
| `visibleBoardFlights()` / `renderBoardViews()` | 套用分區篩選，並一次重畫四個視角 |

`trackedToCombos()` 是整個設計成立的原因：追蹤航班補上 `dest`/`depart`/`return`/
`nights`/`total_twd` 這幾個欄位後，`renderCalendar()`、`setMapData()`、
`showDealsPopup()` 就能原封不動吃這份資料，四個檢視不必為了看板各寫一份。
組合上多帶一個 `_flightId`，彈窗就知道要開追蹤詳情抽屜、歷史直接讀
`/api/flights` 回應裡現成的記錄，而不是再打一次 `/api/vacations/history`。

## 為什麼要合併

兩邊本來在做同一件事，各自維護一份：

| 重複的東西 | 舊「我的追蹤」分頁 | 「低價地圖」分頁 |
|------------|--------------------|------------------|
| 低價排行 | 區間低價 Top 10（地區／目的地／艙等／週別／日期／6 種排序） | 列表檢視（Top 50，9 欄可排序） |
| 票價日曆 | 逐機場票價熱區日曆（`renderOverviewCards`） | 日曆檢視（`renderCalendar`） |
| 篩選列 | `_dealFilter*` 一組 state | `tr-*` 一組 state |

刪掉的 `renderOverview` / `renderTopDeals` / `buildAirportFilterPills` /
`OV_SORTS` / `DEAL_SORTS` 等約 600 行，換成一列四格統計摘要
（`renderTrackedSummary`）。探索一律走四個檢視，追蹤只留追蹤資料才有的東西。

## 兩邊怎麼互通

掃描資料的每個組合（日曆彈窗、地圖彈窗、列表每一列）都有 **「＋ 追蹤」**：

- 送 `POST /api/flights`，`board` 固定為 `低價地圖`、艙等 `ECONOMY`
- 建立時會跑一次即時查價，**不是瞬間完成**，按鈕會經過「追蹤中…」
- `409 Already tracking` 視為成功（同一組合會同時出現在日曆和列表）
- 已追蹤的顯示「✓ 已追蹤」並鎖住；狀態集中在 `_trackedIds`，
  新增／移除後 `syncTrackButtons()` 一次刷新全頁按鈕

追蹤資料是**懶載入**的：預設落在掃描窗口，`loadTracked()` 只在選了看板時才抓。
開頁時只有 `loadBoardCounts()`（畫看板按鈕）和 `ensureTrackedIds()`
（決定 ＋追蹤 按鈕該不該鎖）。

新增表單的「加入版面」預設**跟著目前選中的看板**（`updateBoardSelector()`）——
不然在秋季賞楓底下按「開始追蹤」會安靜地加到別的看板去。`全部` 不是真的看板，
會退回第一個真的。

---

# 世界地圖（低價地圖 → 世界地圖）

低價地圖的**世界地圖**視角：
把目前篩選條件下每個目的地的最低來回總價畫成地圖上的一個圓點，顏色由綠到紅
分五級（依當下結果的價格分位數切，不是固定門檻），並從 TPE 拉出航線。

| 互動 | 行為 |
|------|------|
| 滑鼠移到圓點 | 浮出最低價、日期、天數、航空公司 |
| 點圓點 | 開啟該目的地的行程抽屜（與日曆共用，含歷史價格走勢） |
| 滾輪 / 拖曳 | 縮放（最多 9×）、平移 |
| 「跳到」按鈕 | 依洲別把視角縮到該區域，日本／歐洲那種密集區靠它拆開 |
| 「最便宜」膠囊 | 滑過高亮該航線，點下去開行程 |

資料來源就是 `/api/vacations` 現成的回應：`monthly_summary` 覆蓋每個目的地
（每月最便宜一筆），`top_deals` 補上真正的最低價組合，兩者合併去重後每個目的地
取最低價那筆。**所以任何篩選（目的地、天數、月份、日期、價格區間）都會直接反映
在地圖上**，不會另外打 API。

## 底圖

`flightclaw/ui/world.js`（約 110KB / gzip 40KB，**自動產生、不要手改**）是一支純資料 JS，
只在第一次切到世界地圖分頁時才載入。內容是 Natural Earth 1:110m 的**逐洲**填色路徑
（`continents`：亞洲／歐洲／非洲／北美洲／南美洲／大洋洲／南極洲），
投影成等距圓柱的 1000×500 網格：

```
x = (lon + 180) / 360 * 1000        y = (90 - lat) / 180 * 500
```

機場座標由 `/api/airports` 提供（來源是 airports 表），前端用同一組公式落點，所以
圓點和陸地永遠對得上。地圖以**太平洋為中心**（接縫落在大西洋 30°W）：世界會並排畫
兩份，viewBox 開在中間那一段，這樣從 TPE 出發的航線不會有一半飛出畫面。

新增目的地**只要在 `flightclaw/data/airports.csv` 加一列**就會自動出現在地圖上 ——
以前要記得回頭補 `MAP_COORDS`，忘了那個目的地就整個從地圖上消失（只在 console 留一
行警告）。詳見下方「機場資料」。

## 為什麼是逐洲而不是一整塊

原本輸出的是 `land`（所有陸地合併成一條路徑）＋ `borders`（國界），
一整塊沒辦法上色。改成用 TopoJSON 的 `countries` 逐國多邊形、依 ISO 3166-1 數字碼
歸到七大洲（對應表在 `build_world_map.py` 的 `CONTINENTS`），一洲一條路徑。

描這些填色路徑同時取代了原本的 `borders` 圖層：海岸線只屬於一個國家，會被畫一次；
只有內陸共用邊界會畫兩次，所以描邊刻意用 `rgba(64,82,99,0.26)` 這種淡色。

顏色在 `index.html` 的 `.wmap-land[data-continent="…"]`。挑色有一條硬規則：
**底圖要退，資料要跳** —— 陸地一律壓在 L*85 上下、彩度遠低於 `MAP_TIER_COLORS`
那組深綠→深紅的圓點。非洲與南美洲又比其他洲更亮，因為它們拿到的圓點多半是橘色
與紅色，同色系撞在一起會讓最貴的那批目的地反而最難看見。

新增國家沒有洲別對應時，`build_world_map.py` 會直接中止並印出是哪幾個，不會默默漏掉。

重建底圖（換簡化程度或換資料版本時才需要）：

```bash
python3 scripts/build_world_map.py        # 預設 0.3 簡化 / 2 位小數 ≈ 87KB
python3 scripts/build_world_map.py 0.5 1  # 更小、海岸線更方
```


---

# 機場資料

機場的名稱、國家、洲別、座標全部來自一張表，種子資料在
**`flightclaw/data/airports.csv`（157 個機場 / 73 國 / 8 洲）**。

## 為什麼

同一批資料以前散在五個地方，而且已經對不起來：

| 位置 | 內容 | 筆數 |
|------|------|------|
| `scripts/scan_fullyear.py` `REGIONS` | 掃描範圍 + 洲別 + 中文名 | 98 |
| `scripts/track_lunar_newyear.py` `REGIONS` | 過年板要建的目的地 | 48 |
| `flightclaw/api.py` `_VACATION_DEST_LABELS` | 假期分析的中文名 | 96 |
| `scripts/daily_check.py` `_AIRPORT_NAMES` | Telegram 日報的中文名 | 96 |
| `flightclaw/ui/index.html` `MAP_COORDS` | 世界地圖座標 | 132 |

聯集 157 個。加一個目的地要改到五個檔案，漏掉任何一個就是無聲的功能缺角 ——
實際上已經發生兩次：`api.py` 少了 `PUS`/`CJU`（掃描有抓，假期分析永遠看不到），
`MAP_COORDS` 是 `GMP`/`ITM` 的唯一來源（其他四份都沒有）。

## 怎麼用

```python
import airports

airports.label("NRT")                          # '東京成田(NRT)'
airports.name("NRT")                           # '東京成田'
airports.resolve("日本")                        # 該國所有機場
airports.resolve("東北亞", "泰國", "NRT")        # 洲別 / 國家 / 自訂群組 / 代碼可混用
airports.codes(scan_default=True)               # 全年掃描涵蓋的 98 個
airports.coords()                               # {code: [lat, lon]}，地圖用
airports.save_group("口袋清單", ["KIX", "FUK"])  # 使用者自訂群組
```

`resolve()` 就是之後 watch spec 寫「日本」而不是列 30 個機場代碼的機制，
也讓 `--countries` 和 `--region` 變成同一套東西而不是兩套平行邏輯。

## scan_default 是什麼

表裡有 157 個機場，但全年掃描只跑其中 98 個 —— 也就是重構前 `scan_fullyear.REGIONS`
寫死的那份清單。`scan_default=1` 就是在標記它，讓掃描範圍在重構前後**逐字不變**。

這是一個過渡欄位：等到需求驅動排程器上線（只爬有 watch 訂閱的格子），
掃描範圍改由實際訂閱決定，這個旗標就可以拿掉。

## 新增 / 修改機場

在 `airports.csv` 加一列即可，欄位是 `code,name,name_en,country,region,lat,lon,scan_default`。
`init_db()` 只會**插入資料庫裡還沒有的代碼**，不會覆蓋既有列 —— 所以本機改過的名稱不會
被下次啟動蓋掉，但反過來說，要更正已經匯入的資料得先把那列從資料庫刪掉。


---

# 這台機器是誰的（home origin 等設定）

出發地、幣別、語言、常用路線都在 `flightclaw/settings.py`，由環境變數提供，
預設值等於重構前寫死的值，所以不設定就是原本的行為。

| 變數 | 預設 | 說明 |
|------|------|------|
| `FLIGHTCLAW_HOME_ORIGIN` | `TPE` | 出發地。新安裝唯一一定要改的 |
| `FLIGHTCLAW_CURRENCY` | `TWD` | 價格幣別 |
| `FLIGHTCLAW_LOCALE` | `zh-TW` | 介面與通知語言 |
| `FLIGHTCLAW_QUICK_ROUTES` | `NRT,KIX,ICN` | 搜尋頁常用路線按鈕的目的地 |

前端透過 `GET /api/config` 拿這些值。以前 `TPE` 在 13 個檔案裡出現 31 次 ——
掃描路線、API 查詢、深連結、地圖原點、輸入框 placeholder、快速路線按鈕各寫一份，
改出發地等於改十幾個地方還要祈禱沒漏。

驗證方式（不需要改任何檔案）：

```bash
FLIGHTCLAW_HOME_ORIGIN=LHR FLIGHTCLAW_QUICK_ROUTES=CDG,JFK,DXB python3 flightclaw/api.py
```

打開網頁會看到按鈕變成 `LHR → CDG`、地圖原點移到倫敦。
