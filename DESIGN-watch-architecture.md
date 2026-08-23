# FlightClaw Watch 架構

把 FlightClaw 從「Arthur 的追蹤清單」變成「別人可以自己定義要追什麼」的應用。

> **路線已定：(A) 開源自架。** 每個人跑自己的實例、用自己的 IP、自己的 Telegram bot。
> 不做託管、不做帳號系統、不做配額與帳單。
> 這個決定砍掉了原設計裡的多租戶、magic-link 登入、方案分級、授權 API 遷移 ——
> 剩下的東西集中在一句話上：**讓別人能裝起來，並且用設定而不是 Python 定義要追什麼。**

---

## 0. 起點：一個從資料庫跳出來的事實

```
flights.db                        126 MB
tracked_flights                56,700 列
  └ id LIKE '%-OW'             56,023 列   (98.8%)  ← 爬蟲快取
  └ 真正的使用者追蹤               677 列   ( 1.2%)  ← 使用者意圖
price_history                 829,649 列
```

`TrackedFlight` 這張表同時扮演兩個角色：**使用者宣告的意圖** 和 **爬蟲的工作單位**。

在 (A) 路線下這不再是「多人重工」的問題（每個安裝只有一個人），但它仍然壞掉兩件事：

- **改一個追蹤主題就要動爬蟲邏輯** —— 因為兩者是同一張表、同一批常數。
- **爬蟲不知道自己在為誰工作** —— 所以只能全球盲掃 85 個目的地，不管有沒有人在乎。

### 硬編碼盤點

| 項目 | 位置 | 為什麼擋住別人使用 |
|---|---|---|
| 機場名稱／區域字典 **× 4 份** | `scan_fullyear.py:47`、`track_lunar_newyear.py:47`、`api.py:738`、`daily_check.py:45` | 使用者無法自訂目的地群組；改一份會漏三份 |
| `TPE` 字面量 31 處 / 13 個檔案 | 全專案 | 只有從台北出發的人能用 |
| `-OW` 字串後綴 16 處 | 全專案 | 快取與意圖靠命名慣例區分；`LIKE '%-OW'` 還走不了索引 |
| `START`/`END` = 2027 春節、`TRIP_DURATIONS` = 9–12 晚 | `scan_fullyear.py:104` | 掃描視窗寫死在原始碼 |
| `_DROP_THRESHOLD_PCT=8.0`、`_MAX_ALERTS=5`、`score>=65` | `daily_check.py:83`、`advice.py` | 提醒規則不可調 |
| `ADMIN_ID` + `alert_state.json` 單檔 | `daily_check.py:42,96` | 收件人寫死在環境變數；單檔在多行程下會遺失狀態 |
| `DB_PATH` 寫死 | `database.py:11` | 自架者不能換資料庫位置 |
| **`APP_ROOT` 假設上層是 `Arthur_App`** | `env_config.py:14` | **別人 clone 下來，設定檔會找不到** |
| macOS launchd plist × 3 | `~/Library/LaunchAgents/` | Linux 使用者完全跑不起來 |
| TWD / zh-TW 假設 | 全專案（`_vacation_twd` 用「低於 1000 = 雜訊」的 TWD 專屬啟發法） | 非台灣使用者拿到錯誤結果 |
| 每個假期一支 `track_*.py`（4 支） | `scripts/` | **新增一個追蹤主題 = 寫一支 Python** ← 「不能給別人用」的具體樣貌 |

最後三行是 (A) 路線特有的 —— 它們在託管方案下無所謂，但在自架方案下是「裝不起來」的直接原因。

---

## 1. 核心設計：三層拆分

```
┌─────────────────────────────────────────────────────────┐
│  Watch（意圖層）                                          │
│  「過年前後從台北去日本任一城市，7-12 晚，25k 以內通知我」 │
└───────────────────────┬─────────────────────────────────┘
                        │  expander：展開成需要哪些格子
                        ▼
┌─────────────────────────────────────────────────────────┐
│  Quote Cache（事實層）                                    │
│  (origin, dest, date) → 最低價 / 幣別 / 航空公司 / 時間戳 │
│  ← 今天的 56,023 筆 -OW 資料已經是這個東西了，只是綁錯表   │
└───────────────────────┬─────────────────────────────────┘
                        │  scheduler：缺的排進佇列，依需求加權
                        ▼
┌─────────────────────────────────────────────────────────┐
│  Evaluator（媒合層）  對快取跑規則 → 產生 alert          │
└─────────────────────────────────────────────────────────┘
```

即使只有一個使用者，這個拆分仍然換到三件事：

1. **爬蟲變成需求驅動** —— 只爬有 watch 訂閱的格子。今天不管有沒有人在乎，85 個目的地全球盲掃；改完之後，一個只追日本的自架者不會去爬南美洲。這是 (A) 路線下最大的效益，見 §4。
2. **同一個安裝內的 watch 互相共用快取** —— 三個 watch 都涵蓋 TPE→NRT 2 月，只爬一次。
3. **爬蟲策略可以獨立演進** —— 換來源、換排程、加 proxy，都不用碰業務邏輯。

---

## 2. Watch：使用者自訂的資料模型

**這是 (A) 路線的產品本體。** 其他都是讓它能裝起來的配套。

表達力至少要涵蓋今天那 4 支 `track_*.py` 各自寫死的東西：

| 型態 | 例子 | 今天怎麼做 |
|---|---|---|
| 精確 | TPE→NRT，2/4 去 2/9 回 | `TrackedFlight` 一列 |
| 彈性日期 | 1/29–2/14 出發、停 7–12 晚 | `scan_fullyear` 的 `START`/`END`/`TRIP_DURATIONS` |
| 彈性目的地 | 日本任一城市 | `JAPAN_DESTINATIONS` 常數 |
| 全開放 | 25k 以內，去哪都好 | **做不到** |

```json
{
  "name": "2027 過年 日韓",
  "origins": ["TPE", "TSA"],
  "destinations": { "mode": "group", "groups": ["日本", "韓國"], "exclude": ["OKA"] },
  "trip": {
    "type": "round_trip",
    "depart": { "from": "2027-01-29", "to": "2027-02-14" },
    "nights": { "min": 7, "max": 12 }
  },
  "filters": { "cabin": "ECONOMY", "max_stops": 1, "adults": 2, "max_duration_min": 900 },
  "rules": [
    { "type": "target_price", "value": 25000 },
    { "type": "percentile", "window_days": 90, "p": 10 },
    { "type": "drop_pct", "value": 8 }
  ],
  "notify": { "style": "daily_digest", "max_per_day": 3 },
  "currency": "TWD",
  "locale": "zh-TW"
}
```

自架版多一個要求：**這份 spec 要能用 YAML 檔案定義，不是只能從 UI 建。**
自架者習慣把設定放進版本控制，`watches/*.yml` 開機時匯入是他們預期的用法，也讓「分享一個追蹤主題」變成貼一個檔案。UI 建立的 watch 一樣寫進 DB，兩條路殊途同歸。

### 兩個關鍵決策

**目的地群組必須是資料，不是程式碼。** 建 `airports(code, name_i18n, city, country, region, lat, lon)` 和 `airport_groups`，種子資料就是現在那 4 份字典合併去重。「日本」從此是一個查詢而不是一個常數，使用者也能自建群組（「我的口袋清單」）。這一步同時消掉盤點表最上面那一行技術債。

**規則詞彙要小。** 不要做通用條件 DSL —— 那是會做很久、然後沒人會用的陷阱。固定五種帶參數的規則就足夠覆蓋真實需求。

---

## 3. 規則引擎：從固定門檻到自適應

今天三條規則：跌 ≥ 8%、≤ 目標價、`score ≥ 65`。

問題是**同一個百分比門檻服務不了不同價位的航線**：8% 對 NT$5,000 的東京線是 NT$400 的雜訊，對 NT$45,000 的歐洲線是 NT$3,600 的真訊號。

已經有 830k 個價格點，足以支撐更好的規則：

| 規則 | 說明 |
|---|---|
| `target_price` | ≤ X（沿用） |
| `drop_pct` | 較上次跌 ≥ X%（沿用，門檻可調） |
| **`percentile`** | 低於「這條航線 + 這個出發日區間」過去 N 天的 P10 → **自動適應航線價位與波動度** |
| `new_low` | N 天新低 |
| `buy_now_score` | `advice.py` 評分 ≥ X（門檻可調） |

### 一個現在就該修的信任問題

`advice.py` 已經算出 `confidence`（samples ≥10 → HIGH，≥4 → MEDIUM，否則 LOW），
**但 `daily_check.py` 完全沒讀它** —— 提醒只看 `action == "BUY_NOW"`，而 action 只由 `score >= 65` 決定。

自己用沒差（你知道資料多不多）。給別人用就會變成「用 2 個資料點喊 BUY NOW」，
而且自架者剛裝好的前兩週**必然**都是低樣本狀態 —— 這是新使用者對產品的第一印象。
建議：LOW confidence 的 BUY_NOW 降級為 WATCH，或在訊息裡明講「僅 2 筆歷史價格」。

---

## 4. 爬蟲預算：從「擴張問題」變成「禮貌問題」

(A) 路線讓「100 個使用者 = 30,000 次呼叫／天」的問題直接消失 —— 每個安裝有自己的 IP 和自己的需求量。
但有兩件事仍然成立，而且對自架者比對你更嚴重：

- **你自己現在就在踩限流。** 85 dest × 2 方向 × 6 ≈ **1,020 次／天**，`flight_claw.md` 有 2026-08-23 的實測記錄：被限流時 Google 不回 429，改成每個請求都回空結果 —— 跟「這條航線還沒開賣」長得一模一樣。
- **自架者不會有你的 proxy 池。** 他們就是一個家用 IP。**開箱預設必須在單一 IP 上活得下來**，否則第一天就是滿螢幕的空結果，而且他們無從判斷是被擋還是真的沒票。

所以保留三個機制，刪掉方案配額：

1. **格子去重** —— 爬蟲單位 = `(origin, dest, month, cabin)`，同一個安裝內多個 watch 共用。
2. **需求加權排程** —— `priority = 訂閱數 × 過期程度 × 出發日接近度`。**沒人訂閱的格子不爬。** 一個只追日本的自架者，需求從 170 條航線掉到 40 條，這是最大的一筆節省。
3. **分層新鮮度 SLA** —— 價格波動集中在出發前，遠期價格幾乎不動：

   | 距出發 | 更新頻率 |
   |---|---|
   | ≤ 14 天 | 每天 |
   | 15–60 天 | 2–3 天 |
   | 61–180 天 | 每週 |
   | > 180 天 | 每兩週 |

排程器輸出一份「今天要爬的格子清單」，長度 = `FLIGHTCLAW_DAILY_CALL_BUDGET`（自架者可調，預設保守，例如 400）。
預算滿了就往後排隊，不是無限展開。

**還要加一件事：軟限流要能被看見。** 現在被限流和查無結果無法區分，這對你來說是靠經驗判讀的事，對自架者是黑箱。
連續 N 個格子回空 → 記一筆明確的「疑似被限流」狀態，UI 和 log 都要講出來，並自動退避。

---

## 5. 資料來源：把 fetcher 再往上抽一層

現有的 `fetchers.py`（FetcherChain）+ `oneway_sources.py` 已經是對的方向，
但抽象層停在「**傳輸方式**」（direct / playwright）。往上抽一層到「**資料供應商**」：

```python
class PriceProvider(Protocol):
    capabilities: set[str]        # {"oneway_range", "roundtrip", "booking_token"}
    def oneway_range(self, origin, dest, from_date, to_date, currency) -> list[DatePrice]: ...
    def roundtrip(self, origin, dest, depart, ret, filters) -> list[Offer]: ...
```

`capabilities` 那一欄很重要，因為它把 `flight_claw.md` 裡已經記錄的限制**變成型別而不是註解**：
fast-flights 沒有 booking token、來回票會 double-count，所以它只宣告 `{"oneway_range"}`，
引擎自然就不會拿它去查來回票。

在 (A) 路線下這件事優先度降低（不再是為了將來換授權 API），但仍然值得做，理由變成兩個：
自架者可能想自己接 Amadeus 免費額度；以及把上面那個 double-count 陷阱從註解變成程式碼保證。

### 授權與免責

- `flights` (punitarani/fli) 是 **MIT** —— 相容，可以放心依賴。
- 專案本身建議 MIT。
- **README 必須講清楚**：這個工具會自動抓取 Google Flights，可能違反其服務條款；使用者自行承擔風險，維護者不提供任何保證。這在 (A) 路線下是**必要**的 —— 你出的是程式碼，執行的決定和風險在使用者那邊，但這件事要說出來，不能靠對方自己發現。

---

## 6. 單機部署：這是 (A) 路線真正的產品問題

原設計的 users / magic-link / 配額 / 帳單全部刪除。取而代之的是**別人到底裝不裝得起來**。

現在裝一套需要：Python 3.10+、uv、playwright 瀏覽器下載、三個 macOS launchd plist、
以及一個放在**上層 `Arthur_App/` 目錄**的 `.env`（`env_config.py:14`）。
最後一項意味著別人 clone 下來，設定根本讀不到。

要做的事：

| 項目 | 現況 | 目標 |
|---|---|---|
| 設定路徑 | `APP_ROOT` 硬指上層 `Arthur_App` | 只讀 `flight_claw/.env` + 真實環境變數；`APP_ROOT` 變成 opt-in |
| 排程 | 3 個 macOS launchd plist | 容器內的排程器行程（APScheduler／簡單 loop），跨平台 |
| 安裝 | uv + playwright + 手動 plist | `docker compose up`，一個指令 |
| 首次設定 | 手動編輯 .env、跑 track_*.py | Web 設定精靈：出發地 → 建第一個 watch → 接 Telegram |
| Telegram | `ADMIN_ID` 環境變數寫死 | 設定精靈填入；deep-link 配對是 nice-to-have，不是必要 |
| 資料庫 | `DB_PATH` 寫死 | `DATABASE_URL`，預設 SQLite + WAL，volume 掛出來 |

Schema 增補（比原設計小很多）：

```sql
watches(id, name, enabled, spec_json, created_at, last_evaluated_at)
watch_cells(watch_id, origin, dest, month)          -- 展開後的需求，排程器讀這張
route_quotes(origin, dest, date, cabin, price, currency, airline, fetched_at, source)
trip_quotes(origin, dest, depart, return_date, cabin, price, currency, booking_token, fetched_at)
alerts(id, watch_id, kind, match_key, price, fired_at, dedup_until)
airports(code, name_i18n, city, country, region, lat, lon)
airport_groups(name, codes_json, builtin)
```

沒有 `users` 表 —— 一個安裝一個人。真的有家庭共用需求時再加，schema 不會因此難改。

三件與人數無關、仍然要做的事：

- `route_quotes` 就是今天那 56,023 列 `-OW` + 對應的 price_history 搬家，順便解決 `LIKE '%-OW'` 走不了索引的問題。
- `trip_quotes` 存真正的來回票（fli 兩段式流程），和單程分開 —— 這兩種價格語意本來就不同，混在一張表正是 `fix_roundtrip_price_history.py` 存在的原因。
- `alert_state.json` → `alerts` 表。API、排程器、CLI 是三個行程，單檔會競態遺失狀態，跟有幾個使用者無關。

---

## 7. 使用者怎麼「自己定義」— UI

現有的 `board` 概念其實已經很接近了：**一個 board 就是一個沒有規則的 watch**。遷移故事很順。

建立追蹤精靈，四步：

1. **從哪出發** —— 預設 = 設定精靈裡填的 `home_origin`，不再是寫死的 TPE
2. **想去哪** —— 具體城市 / 區域群組 / 「都可以，預算內就好」
3. **什麼時候** —— 精確日期 / 彈性窗 + 停留晚數
4. **預算與通知** —— 目標價、提醒方式

### (A) 路線失去的東西，要誠實面對

託管版有共享快取，第二個使用者之後建立追蹤是秒開。**自架版沒有這個** —— 每個安裝從零開始，
第一個 watch 建完，資料庫是空的。

這是 (A) 最大的代價，而且它剛好落在使用者對產品最沒耐心的那一刻。三個緩解手段：

- **首次掃描只掃使用者真的選的目的地**（需求驅動排程的直接副產品）。40 條航線 × 6 次呼叫，家用 IP 大約十幾分鐘就有結果 —— 而不是全球 170 條。
- **進度要看得見**：「正在取得 12/40 條航線的價格，約還要 8 分鐘」，不是空白畫面。
- **有一筆就顯示一筆**，不要等全部掃完才渲染。

---

## 8. 遷移路徑（你自己的資料不能斷）

1. 建新表
2. 5 個 board → 5 個 watch，spec 從現有列反推（origins / dests / date combos）

   | board | 追蹤數 |
   |---|---:|
   | 過年 | 404 |
   | 2026中秋日韓 | 80 |
   | 2026雙十日韓 | 80 |
   | 聖殿節追蹤 | 66 |
   | 秋季賞楓 | 47 |

3. 677 筆真實 `tracked_flights` → 掛在對應 watch 底下的 pinned exact match
4. 56,023 筆 `-OW` + price_history → `INSERT ... SELECT` 進 `route_quotes`（一次性；126 MB 的庫，先備份再 `VACUUM`）
5. `alert_state.json` → `alerts` 表
6. **雙軌跑兩週** —— 新 evaluator 與現有 `daily_check` 並行，比對提醒輸出，一致才切換

你的 126 MB 資料庫不會進 repo，但它是最好的測試素材 —— 新 evaluator 對著它跑，能立刻看出規則改動的影響。

---

## 9. 分期

| 階段 | 內容 | 對外可見的變化 |
|---|---|---|
| **P0 解耦**（不改行為） | 機場／群組進 DB（消掉 4 份字典）、`DATABASE_URL` 可設定、origin/currency/locale 進 config、`APP_ROOT` 解除 Arthur_App 假設、Provider 介面 | 無 |
| **P1 Watch 模型** | `watches` 表 + expander + evaluator、YAML 匯入、board 遷移、建立精靈、`daily_check` 改走新 evaluator | **你自己不用寫 Python 就能新增追蹤主題** |
| **P2 需求驅動掃描** | 只爬有 watch 訂閱的格子、新鮮度分層、`DAILY_CALL_BUDGET`、軟限流偵測與退避 | 家用 IP 也活得下來；你自己的量從 1,020 掉下來 |
| **P3 可安裝** | docker compose、容器內排程器（取代 launchd）、Web 設定精靈、`.env.example` 補完、首次掃描進度 UI | **別人可以跑起來** |
| **P4 發佈** | README（含 ToS 免責）、LICENSE、螢幕截圖、範例 `watches/*.yml`、GitHub | 推出去 |

順序和原版本不同：**P2 提到 P3 前面**，因為需求驅動掃描同時是「首次體驗不要爛」的前提 —— 沒有它，自架者第一次啟動就是全球盲掃 170 條航線，家用 IP 直接被擋，然後看到滿螢幕空結果。

**P0 + P1 有獨立價值** —— 就算最後決定不發佈，消掉 4 份重複字典、把 TPE 抽成設定、不用寫 Python 就能加追蹤主題，對你自己都是純賺。這兩階段不賭任何發佈假設。

至少要有的可觀測性：每日爬取格子數、快取命中率、資料過期程度 p50/p95、疑似限流次數，
以及**提醒精確度**（提醒後價格真的沒再更低的比例）。沒有最後一項，就無法知道規則調得好不好。

---

## 10. 發佈前檢查清單

- [ ] `env_config.py:14` 的 `APP_ROOT`（`Arthur_App` 假設）解除
- [ ] 全專案搜一次 `TPE`（31 處 / 13 檔）、`-OW`（16 處）、4 份機場字典
- [ ] `.env.example` 涵蓋所有設定項，且**預設值在單一家用 IP 上是安全的**
- [ ] `ADMIN_ID` / `TELEGRAM_TOKEN` 不出現在任何 committed 檔案；`.gitignore` 檢查一次
- [ ] `flights.db`（126 MB，含你的完整旅遊意圖）確認不在 repo 裡
- [ ] `airports` 種子資料（從 4 份字典合併）附在 repo
- [ ] README 的 ToS 免責聲明
- [ ] LICENSE（MIT；fli 也是 MIT，相容）
- [ ] `docker compose up` 在乾淨機器上實測一次

---

## 現在可以動的第一步

P0 裡有一組彼此獨立、加起來就能讓 `TPE` 和 4 份字典從程式碼裡消失的改動：

1. 建 `airports` / `airport_groups` 表 + 從現有 4 份字典產生種子資料
2. 4 個呼叫端改讀 DB（`scan_fullyear.py`、`track_lunar_newyear.py`、`api.py`、`daily_check.py`）
3. `home_origin` / `currency` / `locale` 進設定，`TPE` 字面量清掉
4. `env_config.py` 解除 `Arthur_App` 假設

這四步不改變任何對外行為，可以分開驗證，也不需要先想好 Watch schema 長什麼樣。
