# FlightClaw 花費帳本（Trip Expenses）— 設計

**實際花了多少、比預估多在哪、誰該給誰多少。**

TREK 整合的第 2 階段（總表見 [DESIGN-bookings.md](DESIGN-bookings.md)）。規格參考 TREK 的
`budget_items` + `budget_item_members` + settlements，只參考、不搬程式碼。

## 1. 跟「整趟成本」的分工

| | 整趟成本（`trip_cost`） | 花費帳本（`trip_expenses`） |
|---|---|---|
| 時機 | 出發前 | 旅行中、回來之後 |
| 數字 | 估算（低／中／高）＋已知報價 | 實際付的錢 |
| 單位 | 一行一個成本項目 | 一筆一次付款 |

兩個刻意分開存：被收據蓋掉的預估就不再是預估，而對照的意義正是兩個數字都要留著。

## 2. 實花＝已訂＋記帳

- **已訂**：機票（`trips.booked_flight_twd` × 人數，表單填的是每人價）、每段住宿的
  `price_twd`、有填金額且沒取消的訂位。**從它們自己的列讀，不複製進帳本**；改了住宿
  金額，帳本跟著變
- **記帳**：`trip_expenses`，一筆一列
- 沒記的就是沒記，**不拿預估補**

## 3. 匯率在記帳那一刻固定

外幣記帳時用 `fx.convert` 換成台幣，連同匯率與來源存在那一列。之後**只有金額或幣別真的
改了才重算**；編輯表單每次都會把整份欄位送回來，「有送」不等於「有改」。

使用者可以直接填刷卡帳單上的台幣（`amount_twd`），那時 `fx_source = manual`，不換匯。

## 4. 預估 vs 實花的分組

預估的行跟帳本的分類不是一對一，所以對照用分組，對不上的不硬塞：

| 分組 | 預估的行 | 帳本分類 |
|---|---|---|
| 機票 | flight, baggage | flight |
| 住宿 | stay, local_tax | stay |
| 機場交通 | transfer_home, transfer_dest | transfer |
| 當地花費 | daily | transport, food, activity, shopping |
| 其他 | visa | visa, other |

訂位依類型歸類：交通類 → transport、餐廳 → food、活動 → activity。

## 5. 分帳

- 同行者名單存在 `trips.travelers_json`（跟 `adults` 分開：人數決定價格，名字只有花錢時才重要）
- 每筆依 `split`（沒指定＝全員）平分；淨額＝付的 − 該分攤的
- 轉帳：欠最多的付給被欠最多的，一輪一輪消掉
- **只算有記付款人的帳本列**。已訂的那幾項系統不知道是誰刷的卡，不替使用者猜，畫面上會講
- 帳本裡還有人用到的名字不能從同行者拿掉，不然那幾筆會靜靜變成「付款人不明」

## 6. API

```
GET    /api/trips/{id}/expenses          帳本彙整（summary）
POST   /api/trips/{id}/expenses
PATCH  /api/trips/expenses/{id}
DELETE /api/trips/expenses/{id}
PUT    /api/trips/{id}/travelers         {names: [...]}
```

`GET /api/trips/{id}`（dashboard）多帶 `ledger`，重用同一份 `cost`，不重算預估。
