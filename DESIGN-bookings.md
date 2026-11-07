# FlightClaw 住宿與訂位（Trip Bookings）— 設計

**一趟旅程訂好了什麼：住哪幾晚、搭哪班車、幾點有訂位。**

功能範圍參考自 TREK（`trek-local/`，自架旅遊規劃器）的 `day_accommodations` 與
`reservations`。**只參考規格，不搬程式碼** —— TREK 是 AGPL，而且它是 NestJS +
SQLite raw SQL，FlightClaw 是 FastAPI + SQLAlchemy，照抄只會多一層翻譯。

這是「把 TREK 的行程規劃整合進 FlightClaw」的第 1 階段，後面幾個階段：

| 階段 | 內容 | 狀態 |
|---|---|---|
| 1 | 多段住宿＋訂位，每天起點／終點跟著住宿走 | ✅ 本文件 |
| 2 | 實際花費帳本（分類記帳、預估 vs 實花、可選分帳） | ✅ [DESIGN-expenses.md](DESIGN-expenses.md) |
| 3 | ICS 匯出（行程＋訂位＋住宿，可訂閱到行事曆） | ✅ [DESIGN-calendar.md](DESIGN-calendar.md) |
| 4 | iOS App（`apps/mobile`）跟上：住宿與訂位、帳本（可記帳）、行事曆訂閱 | ✅ `apps/mobile/src/screens/TripSections.tsx` |

---

## 1. 為什麼要拆成多段

`trips` 一列只有一個 `stay_name`。這對「大阪四晚」是對的，對「大阪三晚 → 京都兩晚」
就是錯的，而且錯得看不出來：

- 排程器每天的第一段路從 `itinerary_days.start_anchor` 畫出去
- 只有一間飯店時，**京都那兩天每天早上都從大阪出門**
- 畫面上每一段都有分鐘數、每一天都排得滿滿的 —— 看起來完全正常

TREK 的做法是住宿掛在「天的範圍」上（`start_day_id` / `end_day_id`）。FlightClaw
改掛在**日期**上（`checkin_date` / `checkout_date`），因為這裡的天數會隨旅程日期
重建（`itinerary.rebuild_days`），掛在 day id 上的住宿會在改日期時跟著錯位。

## 2. 資料

```
trip_stays          一段住宿：[checkin_date, checkout_date) 這幾晚住這裡
  name, checkin/checkout_date, checkin/checkout_time,
  address, lat, lon, place_id, confirmation, platform,
  price_twd（整段總額）, free_cancel_until, notes, source(manual|legacy)

trip_reservations   其他有固定時間的訂位
  kind(flight|train|bus|ferry|car|restaurant|activity|other), title,
  start_at, end_at（當地時間字串）, from_name, to_name, location, lat, lon,
  confirmation, provider, price_twd, status(pending|confirmed|cancelled), notes

itinerary_days      新增 end_anchor_name / lat / lon（換飯店那天晚上回的地方）
```

晚數是半開區間，跟訂房網站一樣：15 號退房代表 15 號晚上不住那裡。

主航班**不搬**進 `trip_reservations`：它是整個 App 的核心，有自己的價格歷史與欄位
（`trips.outbound_dep` …）。時間軸上它由 `trip_bookings.day_bookings` 從 `trips` 讀出來。

### 舊欄位

`trips.stay_name` / `stay_free_cancel_until` / `booked_stay_twd` 留著，變成**摘要**，
由 `trip_bookings._mirror` 在每次住宿變動後回寫：

- 名字用「→」串起來（`大阪飯店 → 京都旅館`）
- 免費取消取最近一個還沒過期的期限
- 金額只有任何一段填了才加總，全部沒填就留空（不是 0）

iOS App 跟訊號只認得舊欄位，它們繼續讀到真的東西。

舊客戶端 PATCH 了 `stay_name` 時（`trip_bookings.absorb_legacy_fields`）：
沒有住宿 → 建一段蓋住整趟；剛好一段 → 改那一段；超過一段 → **不猜是哪一段**，
摘要照多段的事實重寫。

舊資料（只有 `stay_name`）在第一次被 `trip_bookings.stays()` 讀到時搬成一段
`source=legacy` 的住宿。不在 migration 裡搬，理由見 `migrations._m026_trip_bookings`。

## 3. 每天的起點與終點（`sync_anchors`）

第 D 天：

- **早上**從「D 前一晚住的地方」出門；抵達日沒有前一晚，從當晚入住的那間出發
- **晚上**回「D 當晚住的地方」；只有換飯店那天會跟早上不同，那天才寫 `end_anchor`

| 起點的 kind | 同步會不會改 |
|---|---|
| `none` / `city`（暫定市中心）/ `stay`（舊流程）/ `booked` | 會 |
| `airport` / `custom` | 不會 —— 那是使用者指定的 |

沒有座標的住宿**不當起點**：只有名字的錨會讓排程以為今天沒有起點。畫面上這段
住宿會標「還沒定位」，編輯表單裡有一顆「在 Google 找這間」（走既有的
`search-places`，一次查詢）。

觸發時機：住宿增刪改、旅程日期改變（`trips.update` → `rebuild_days` 之後）。

**起點換了不自動重排。** 重排一天要查一次路線矩陣，那是錢，要由按下去的人決定花
（跟「幫我排」同一條規則）。API 回傳 `anchors_changed`，畫面講出哪幾天要按「重排」。

### 排程器的終點

`itinerary.schedule_day` 有 `end_anchor` 且跟起點不同時，把它接在矩陣最後一個節點，
「回住宿」那段（`return_min`）改量到終點。終點不進排序的點裡，只用來算最後一站回
不回得去。只有換飯店那天會多一行一列的矩陣查詢。

## 4. 給其他模組

| 誰 | 拿什麼 |
|---|---|
| 行前清單 `trips._auto_items` | 每段住宿各自的免費取消（key `stay_cancel_{id}`）、還沒訂的晚上（`stay_gap`，**已經登記過至少一段時才出現**）、待確認的訂位（`reservation_confirm_{id}`） |
| 訊號 `signals.trip_signals` | 每段住宿各自一則免費取消到期 —— 只看摘要的話，第二段要等第一段過期才輪得到 |
| 當地行程 `itinerary.plan` | 每天的 `bookings`：主航班、入住／退房、訂位（取消的不列），照時間排 |
| 旅程詳情 `trips.dashboard` | `stays` / `stay_coverage` / `reservations` / `reservation_kinds` |

## 5. API

```
GET    /api/trips/{id}/stays                 {stays, coverage}
POST   /api/trips/{id}/stays                 → {stay, anchors_changed, coverage}
PATCH  /api/trips/stays/{stay_id}            （exclude_unset：送 null 就是清掉）
DELETE /api/trips/stays/{stay_id}

GET    /api/trips/{id}/reservations          {reservations, kinds}
POST   /api/trips/{id}/reservations          → {reservation}
PATCH  /api/trips/reservations/{id}
DELETE /api/trips/reservations/{id}
```

刪除旅程時一起清掉（`trip_bookings.purge`；SQLite 沒開 foreign_keys，見 `itinerary.purge`）。

## 6. 畫面

- 旅程詳情頁：「住宿與訂位」面板在當地行程上面。晚數涵蓋一行（幾晚已登記、哪幾晚沒有、哪幾晚重疊）
- 舊的「訂位資訊」表單拿掉了住宿三欄，改指向這個面板
- 當地行程每一天：最上面一條「已經訂好的事」，標頭寫「從 A 出發，晚上住 B」，回程那行寫回 B

## 7. 還沒做

- 訂位不進排程：19:00 的餐廳訂位目前只顯示，不會讓排程器在 18:30 之前收尾。
  做法會是把有座標、有時間的訂位當成鎖定的點，但那牽涉 `_simulate` 的時間窗，另開一輪
- `itinerary_agent` 規劃整趟形狀時（`_base_point`）仍只用第一天的起點當基地；
  跨城市的行程分區會偏向第一個城市
