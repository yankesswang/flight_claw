<div align="center">

<img src="flightclaw/ui/favicon.svg" width="88" height="88" alt="Flight Claw logo" />

# Flight Claw

### 從追價到出發，一趟旅行的完整副駕駛

**追機票 · 追住宿 · 排行程 · 記帳分帳 · 匯出行事曆**

<p>
  <img alt="Python" src="https://img.shields.io/badge/Python-3.10%2B-3776AB?style=for-the-badge&logo=python&logoColor=white">
  <img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-API-009688?style=for-the-badge&logo=fastapi&logoColor=white">
  <img alt="SQLite" src="https://img.shields.io/badge/SQLite-WAL-003B57?style=for-the-badge&logo=sqlite&logoColor=white">
  <img alt="Expo" src="https://img.shields.io/badge/Expo-SDK%2057-000020?style=for-the-badge&logo=expo&logoColor=white">
</p>
<p>
  <img alt="MCP" src="https://img.shields.io/badge/MCP-Server-D97757?style=flat-square">
  <img alt="Tests" src="https://img.shields.io/badge/tests-656-2EA44F?style=flat-square">
  <img alt="Endpoints" src="https://img.shields.io/badge/API-150%2B%20endpoints-1E3A8A?style=flat-square">
  <img alt="Local first" src="https://img.shields.io/badge/local--first-loopback%20by%20default-F97316?style=flat-square">
</p>

[功能總覽](#-功能總覽) ·
[畫面](#-畫面) ·
[架構](#-架構) ·
[快速開始](#-快速開始) ·
[設定](#%EF%B8%8F-設定) ·
[API](#-api) ·
[設計文件](#-設計文件)

<br/>

<img src="docs/images/trip-overview.png" width="92%" alt="旅程詳情頁" />

</div>

<br/>

> [!NOTE]
> 比價工具的通病是**訂完票就沒用了**。Flight Claw 把「追蹤」跟「旅程」做成同一列資料的兩個階段：
> 出發前每天幫你盯價格，按下購買之後，接著管住宿、當地行程、行前清單、花費與分帳，一路陪到回國。

---

## ✨ 功能總覽

<table>
<tr>
<td width="50%" valign="top">

### ✈️ 機票追價
- 掃描 **TPE ⇄ 全球** 未來 365 天單程票價，排程每天自動跑
- 追蹤指定航線、設定目標價，跌價或創 **30 日新低**時通知
- 每筆價格都帶來源與匯率出處，看得出數字能不能信
- **假期探索**：請假最佳化，找出「請最少天、玩最多天」的組合

</td>
<td width="50%" valign="top">

### 🏨 住宿追蹤
- 多個來源：SerpApi Google Hotels、Amadeus、Hotellook、Booking.com 爬取
- 價格以**分位數區間**呈現，不拿單一最低價騙人
- 追蹤**免費取消期限**，到期前提醒「最後一次免費反悔」
- 依排好的行程**反推最適合住哪一區**

</td>
</tr>
<tr>
<td valign="top">

### 🗺️ AI 當地行程
- 一句話「幫我排京都四天」，LLM 只負責**找地方與講理由**
- 排程交給確定性演算法：地理分群 → 營業時間 → 路線矩陣 → 2-opt
- 公休日、等開門、塞不下的點**全部講出來**，不會悄悄消失
- 食べログ高分餐廳、在地資訊補強、版本紀錄與一鍵復原

</td>
<td valign="top">

### 🧳 住宿與訂位 <sup>NEW</sup>
- 旅程頁分成**總覽／行程／訂位／花費／準備**五個分頁，總覽一頁讀完這趟的現況
- 一趟旅程可以有**多段住宿**（大阪三晚 → 京都兩晚）
- 每天早上從前一晚的飯店出發，換飯店那天晚上回新飯店
- 火車、國內線、租車、餐廳、活動都能記，出現在當天時間軸上
- 每段住宿各自的取消期限、還沒訂的晚上，自動進行前清單

</td>
</tr>
<tr>
<td valign="top">

### 💰 花費帳本 <sup>NEW</sup>
- **實花 = 已訂 + 記帳**；已訂的機票、住宿、訂位不用再記一次
- 外幣在記帳當下**固定匯率**，也可以直接填刷卡帳單上的台幣
- 依分組對照**預估 vs 實花**，一眼看出超支在哪
- 填了同行者自動算**誰該轉給誰多少**

</td>
<td valign="top">

### 📅 行事曆與通知 <sup>NEW</sup>
- 單趟或所有旅程匯出 `.ics`，或用 `webcal://` **訂閱自動更新**
- 時間一律用**當地牆上時間**，人到了日本也不會跑掉
- Telegram 每日彙整、靜音時段，一則通知必須說得出「為什麼是今天」
- 內建 **MCP Server**，Claude 可以直接幫你查價、找最便宜的日子

</td>
</tr>
</table>

<details>
<summary><b>還有更多…</b></summary>

<br/>

| 功能 | 說明 |
|---|---|
| 💬 對話助理 | 用自然語言追蹤航線、查假期、改行程、記錄訂位，背後是一組有型別的工具 |
| 🌡️ 氣候與季節風險 | 從 Open-Meteo 歷史觀測算出的月均溫、降雨日與日落時間，不是編出來的形容詞 |
| 🎎 當地活動 | 旅程期間的祭典、休市、機場關閉，解釋為什麼那幾天住宿特別貴 |
| 💱 匯率追蹤 | 追蹤指定幣別，跌到目標時提醒換匯 |
| 📊 API 花費帳本 | 每一次 LLM、Google Maps、SerpApi 呼叫都記帳，看得出錢花在哪個功能 |
| 🩺 系統狀態 | 每個排程的上次完成時間、成敗筆數、下次預計執行，以及限流次數 |
| 💾 自動備份 | 每天 gzip 快照資料庫並套用保留策略 |
| 📱 iOS App | Expo 消費者版：今日機會、探索、追蹤、旅程（可直接記帳）、助理 |

</details>

---

## 📸 畫面

一趟旅程分成五個分頁：**總覽**（下一步、航班、住宿夜晚條、花費、每天去哪）、**行程**、**訂位**、**花費**、**準備**。
目前在哪個分頁會寫進網址（`#/trip/<id>/<分頁>`），重新整理、分享連結、瀏覽器返回鍵都照預期運作。

<table>
<tr>
<td colspan="2" align="center">
<b>訂位</b> — 航班、住宿夜晚條、依日期分組的訂位；點一列就能編輯<br/><br/>
<img src="docs/images/bookings.png" alt="訂位分頁" />
</td>
</tr>
<tr>
<td width="52%" align="center" valign="top">
<b>花費</b> — 頂端直接記一筆、預估 vs 實花、按天小計<br/><br/>
<img src="docs/images/ledger.png" alt="花費帳本" />
</td>
<td width="48%" align="center" valign="top">
<b>換飯店那一天</b> — 起點、終點與已訂的事<br/><br/>
<img src="docs/images/day-head.png" alt="當天標頭" /><br/><br/>
<img src="docs/images/day-bookings.png" alt="當天的訂位" /><br/><br/>
<b>匯出到行事曆</b><br/><br/>
<img src="docs/images/calendar.png" alt="行事曆匯出" />
</td>
</tr>
</table>

---

## 🏗 架構

```mermaid
flowchart TB
    subgraph Clients["使用端"]
        direction LR
        WEB["🖥️ Web UI<br/><sub>vanilla JS</sub>"]
        IOS["📱 iOS App<br/><sub>Expo SDK 57</sub>"]
        CAL["📅 行事曆<br/><sub>webcal 訂閱</sub>"]
        MCP["🤖 Claude<br/><sub>MCP client</sub>"]
    end

    subgraph Core["Flight Claw 後端（FastAPI）"]
        direction LR
        API["api.py + routes_*<br/><sub>150+ endpoints</sub>"]
        TRIP["旅程層<br/><sub>trips · bookings<br/>expenses · calendar</sub>"]
        ITIN["行程排程器<br/><sub>確定性演算法</sub>"]
        AGENT["對話助理<br/><sub>工具呼叫</sub>"]
        STAY["住宿<br/><sub>多 provider</sub>"]
        SRV["server.py<br/><sub>MCP tools</sub>"]
        API --> TRIP & ITIN & AGENT & STAY
    end

    DB[("🗄️ SQLite · WAL<br/><sub>版本化 migration</sub>")]
    SCHED["⏰ launchd 排程<br/><sub>掃描 · 備份 · 日報</sub>"]

    subgraph External["外部來源"]
        direction LR
        GF["Google Flights"]
        GM["Google Maps"]
        HOT["SerpApi · Amadeus<br/>Booking"]
        LLM["LLM"]
        TG["Telegram"]
    end

    WEB & IOS & CAL --> API
    MCP --> SRV
    Core --> DB
    SCHED --> DB
    SRV --> GF
    ITIN --> GM
    STAY --> HOT
    AGENT --> LLM
    SCHED --> GF & HOT & TG
```

### 一趟旅程的生命週期

```mermaid
flowchart LR
    A["🔍 追蹤<br/>航線"] -->|到價／30 日新低| B["🧭 建立<br/>旅程"]
    B -->|填 PNR| C["✅ 已訂"]
    C --> D["🏨 登記<br/>住宿與訂位"]
    D --> E["🗺️ AI 排<br/>當地行程"]
    E --> F["📋 行前清單<br/>＋ 行事曆"]
    F --> G["✈️ 旅行中<br/>記帳"]
    G --> H["💰 回國<br/>分帳結算"]
```

### 為什麼排程不交給 LLM

<table>
<tr><th>LLM 負責</th><th>程式負責</th></tr>
<tr>
<td valign="top">

- 這個城市有哪些區、哪些值得當日來回
- 每天挑哪些地方
- 用人話解釋「為什麼這樣排」

</td>
<td valign="top">

- 座標、營業時間、真實車程（一次路線矩陣）
- 分群、排序（最近鄰 + 2-opt）、裝箱
- 公休、等開門、塞不下、回不回得到飯店

</td>
</tr>
</table>

讓模型自己排順序會**自己編車程、排不出最短路徑、忘記公休日**，而且三種錯都不會自己說出來。完整推論見 [DESIGN-itinerary.md](DESIGN-itinerary.md)。

---

## 🚀 快速開始

> [!IMPORTANT]
> API 沒有任何驗證，預設只綁 `127.0.0.1`。要從外部連線，請放在 Tailscale、Cloudflare Access 或 VPN 後面，**不要**直接綁 `0.0.0.0`。

```bash
# 1. 取得程式碼
git clone https://github.com/yankesswang/flight_claw.git
cd flight_claw

# 2. 安裝（建議用 uv）
uv sync
uv run crawl4ai-setup          # 第一次：下載在地資訊補強用的瀏覽器

# 3. 設定
cp .env.example .env           # 至少填 FLIGHTCLAW_HOME_ORIGIN；其他功能按需開啟

# 4. 啟動
./start.sh                     # 或：cd flightclaw && uvicorn api:app --port 1543 --reload
```

打開 `http://127.0.0.1:<FLIGHTCLAW_PORT>`，Web UI 由 API 直接提供，不需要另外的前端伺服器。

<details>
<summary><b>🤖 接上 Claude（MCP Server）</b></summary>

<br/>

```bash
claude mcp add flightclaw -- python3 /path/to/flight_claw/flightclaw/server.py
```

或在 Claude Desktop 的 `claude_desktop_config.json`：

```json
{
  "mcpServers": {
    "flightclaw": {
      "command": "python3",
      "args": ["/path/to/flight_claw/flightclaw/server.py"]
    }
  }
}
```

提供 `search_flights`（查一條航線）、`search_dates`（找日期區間內最便宜的日子）、`book_flight`（產生訂票連結）三個工具，支援人數、艙等、航空公司、轉機、時段等篩選。追蹤與旅程管理則透過 Web UI 或對話助理。

</details>

<details>
<summary><b>📱 iOS App</b></summary>

<br/>

```bash
cd apps/mobile
npm install
npx expo start                 # 用 Expo Go 掃 QR code
```

App 會自動連到「跑 Metro 的那台電腦」的 Flight Claw 後端，手機和電腦在同一個 Wi-Fi 下即可。要指定位址可設 `EXPO_PUBLIC_API_URL`。

</details>

<details>
<summary><b>⏰ 每日排程（launchd）</b></summary>

<br/>

| 任務 | 時間 | 做什麼 |
|---|---|---|
| `backup_db.py` | 03:30 | 快照資料庫（gzip）＋保留策略 |
| `scan_rolling_year.sh` | 04:30 | 分區掃描 TPE ⇄ 全球未來 365 天票價 |
| `stay_check.py` | 05:30 | 需求驅動的住宿價格（預設關閉） |
| `fx_check.py` | 08:30 | 匯率、回填缺口、換匯提醒 |
| `daily_check.py` | 09:00 | 更新追蹤航班＋住宿提醒，發**一則**彙整 Telegram |

plist 範本在 [`scripts/`](scripts/)。每次執行都會寫一列 `job_runs`，「系統狀態」分頁直接讀這張表。推送格式見 [flight_claw.md](flight_claw.md)。

</details>

---

## ⚙️ 設定

所有設定都在 `.env`，完整說明與每一項的理由寫在 [`.env.example`](.env.example) 裡。

| 區塊 | 主要變數 | 預設 |
|---|---|---|
| 基本 | `FLIGHTCLAW_HOME_ORIGIN` · `FLIGHTCLAW_CURRENCY` · `FLIGHTCLAW_BIND` · `FLIGHTCLAW_PORT` | `TPE` · `TWD` · `127.0.0.1` |
| 對話助理 | `OPENAI_API_KEY` · `FLIGHTCLAW_LLM_MODEL` · `FLIGHTCLAW_CHAT_HOURLY_LIMIT` | — |
| 通知 | `TELEGRAM_TOKEN` · `ADMIN_ID` | — |
| 掃描 | `FLIGHTCLAW_SCAN_WORKERS` · `FLIGHTCLAW_FETCHERS` · `FLIGHTCLAW_PROXIES` | — |
| 住宿 | `FLIGHTCLAW_STAY_ENABLED` · `FLIGHTCLAW_STAY_PROVIDERS` · `SERPAPI_API_KEY` · `AMADEUS_*` | 關閉 |
| 地圖 | `FLIGHTCLAW_MAPS_ENABLED` · `COMPOSIO_*` · `GOOGLE_MAPS_EMBED_KEY` · `FLIGHTCLAW_MAPS_DAILY_ELEMENTS` | 開啟 |
| 在地資訊 | `FLIGHTCLAW_WEB_ENRICH_ENABLED` · `FLIGHTCLAW_WEB_ENRICH_*` | 關閉 |
| 花費單價 | `FLIGHTCLAW_PRICE_*` | — |

> [!TIP]
> 會花錢的功能（住宿 API、地圖、在地資訊）都是**明確開啟**才會呼叫，每天有額度上限，並記進「API 花費」分頁。測試環境會強制關閉地圖，跑測試不會產生帳單。

---

## 🔌 API

Web UI 和 iOS App 用的是同一組 HTTP API。以下是旅程層的主要端點：

<details open>
<summary><b>旅程</b></summary>

| Method | Path | 說明 |
|---|---|---|
| `GET` | `/api/trips` | 旅程清單 |
| `POST` | `/api/trips` | 手動建立旅程 |
| `POST` | `/api/trips/from-tracked/{flight_id}` | 從追蹤中的航線建立（冪等） |
| `GET` | `/api/trips/{id}` | 詳情：清單、成本、天氣、住宿、訂位、帳本 |
| `PATCH` | `/api/trips/{id}` | 更新（標記已訂、PNR、航班時間…） |

</details>

<details>
<summary><b>住宿與訂位</b></summary>

| Method | Path | 說明 |
|---|---|---|
| `GET` · `POST` | `/api/trips/{id}/stays` | 列出／新增一段住宿，回傳哪幾天的起點因此改變 |
| `PATCH` · `DELETE` | `/api/trips/stays/{stay_id}` | 修改／刪除 |
| `GET` · `POST` | `/api/trips/{id}/reservations` | 列出／新增訂位 |
| `PATCH` · `DELETE` | `/api/trips/reservations/{id}` | 修改／刪除 |

</details>

<details>
<summary><b>花費帳本</b></summary>

| Method | Path | 說明 |
|---|---|---|
| `GET` | `/api/trips/{id}/expenses` | 帳本彙整：實花、預估對照、每日、分帳 |
| `POST` | `/api/trips/{id}/expenses` | 記一筆（外幣自動換匯並固定） |
| `PATCH` · `DELETE` | `/api/trips/expenses/{id}` | 修改／刪除 |
| `PUT` | `/api/trips/{id}/travelers` | 設定同行者 |

</details>

<details>
<summary><b>行事曆</b></summary>

| Method | Path | 說明 |
|---|---|---|
| `GET` | `/api/trips/{id}/calendar.ics` | 單趟旅程，`?items=false&todos=false` 可關掉景點與待辦 |
| `GET` | `/api/calendar.ics` | 所有還沒結束的旅程 |

</details>

<details>
<summary><b>當地行程</b></summary>

| Method | Path | 說明 |
|---|---|---|
| `GET` | `/api/trips/{id}/itinerary` | 整份行程（一次請求，不做 N+1） |
| `POST` | `/api/trips/{id}/itinerary/generate` | AI 規劃 |
| `POST` | `/api/trips/{id}/itinerary/days/{n}/schedule` | 重排一天 |
| `POST` | `/api/trips/{id}/itinerary/meal-options` | 吃飯的地方（食べログ／Google） |
| `GET` | `/api/trips/{id}/itinerary/versions` | 版本紀錄，可復原 |

</details>

---

## 🗂 專案結構

```text
flight_claw/
├── flightclaw/                 # FastAPI 後端 + Web UI
│   ├── api.py                  #   應用程式入口，掛載各 router
│   ├── routes_trip.py          #   旅程、住宿訂位、帳本、行事曆
│   ├── routes_itinerary.py     #   當地行程
│   ├── trips.py                #   旅程、行前清單、成本快照
│   ├── trip_bookings.py        #   多段住宿、訂位、每日起點同步
│   ├── trip_expenses.py        #   花費帳本與分帳
│   ├── trip_calendar.py        #   iCalendar 匯出
│   ├── itinerary*.py           #   排程器、AI agent、吃飯、版本
│   ├── stays/                  #   住宿 provider 與評分
│   ├── maps/                   #   Google Places / Routes 用戶端
│   ├── migrations.py           #   版本化 schema migration
│   ├── server.py               #   MCP Server
│   └── ui/                     #   Web UI（每個功能一組 js/css）
├── apps/mobile/                # Expo iOS App
├── scripts/                    # 排程腳本、launchd plist 範本、資料工具
├── tests/                      # 656 個測試
├── docs/                       # 研究筆記與 README 截圖
└── DESIGN-*.md                 # 每個子系統的設計文件
```

---

## 🧪 測試

```bash
uv run --with pytest python -m pytest -q tests
```

每個測試檔開頭都寫著它防的是哪一種**「畫面看起來正常、其實錯了」**的失敗，例如：換到京都之後每天早上還從大阪出門、一個月後重新換匯讓整趟花費自己變了、中文照字元折行讓 `.ics` 在 iOS 匯入失敗。測試一律用暫存資料庫，並強制關閉付費 API。

---

## 📚 設計文件

| 文件 | 內容 |
|---|---|
| [DESIGN-itinerary.md](DESIGN-itinerary.md) | 當地行程 agent：為什麼排程不交給 LLM、目標函式、裝箱 |
| [DESIGN-bookings.md](DESIGN-bookings.md) | 多段住宿與訂位、每日起點／終點同步 |
| [DESIGN-expenses.md](DESIGN-expenses.md) | 花費帳本：實花的組成、匯率固定、預估對照、分帳 |
| [DESIGN-calendar.md](DESIGN-calendar.md) | 行事曆匯出：floating time、固定 UID、位元組折行 |
| [DESIGN-stay.md](DESIGN-stay.md) | 住宿追蹤：provider、分位數區間、評分 |
| [DESIGN-fx.md](DESIGN-fx.md) | 匯率追蹤與換匯提醒 |
| [DESIGN-chat-agent.md](DESIGN-chat-agent.md) | 對話助理與工具 |
| [DESIGN-usage.md](DESIGN-usage.md) | API 花費帳本：歸戶與計價 |
| [DESIGN-watch-architecture.md](DESIGN-watch-architecture.md) | 追蹤與掃描架構 |

---

<div align="center">

<sub>住宿與訂位、花費帳本、行事曆的功能範圍參考自 <a href="https://github.com/liketrek/TREK">TREK</a>（AGPL-3.0），僅參考規格，程式碼為獨立實作。</sub>

<br/><br/>

<sub>Made with ✈️ in Taipei</sub>

</div>
