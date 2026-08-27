# FlightClaw AI 機票助理（Chat Agent）

讓使用者用自然語言（chatbot）查機票、追蹤價格、問「值不值得買」。
LLM 當 agent，透過 function calling 操作 FlightClaw 既有的搜尋／追蹤能力。

> 2026-08-23 已上線。模型先用 **gpt-4o-mini**（`FLIGHTCLAW_LLM_MODEL` 可換），
> 端點 OpenAI chat/completions 相容格式（`OPENAI_BASE_URL` 可指到 Azure／proxy／本地 vLLM）。

---

## 1. Pipeline 全貌

```
使用者
  │ 「幫我追蹤 12/20 台北飛大阪來回，目標 8000」
  ▼
ui/index.html 右下角聊天面板（vanilla JS，無新依賴）
  │ POST /api/chat  {message}   ← 前端只送這一句；上下文由伺服器讀 DB
  │ 開面板時 GET /api/chat/history 還原對話（含動作膠囊）
  ▼
api.py /api/chat
  │ 滑動視窗限流（FLIGHTCLAW_CHAT_HOURLY_LIMIT，預設 40/時，防公網盜刷額度）
  │ 從 chat_messages 表載入最近 16 則當上下文
  │ 注入 8 個工具實作（_agent_*，全部包在既有 endpoint 邏輯之上）
  ▼
agent.py run_chat()  ←—— LLM function-calling 迴圈（上限 8 輪）
  │ 1. system prompt：今天日期(台北)、出發地、規則、可用區域／國家
  │ 2. 模型（預設 gpt-4o-mini，可在 UI 設定區換）決定呼叫哪些工具 → 執行 → 結果回餵
  │ 3. token 用量寫 ~/.arthur-digest/cost_log/flightclaw.jsonl
  ▼
回傳 {reply, actions[工具膠囊], mutated, model, usage}
  │ user + assistant 訊息寫入 chat_messages（含 actions_json）
  │ mutated=true（追蹤有增刪）→ 前端自動刷新追蹤清單
  ▼
前端渲染：極簡 markdown（粗體/連結/換行）＋動作膠囊（🔍 查價 TPE→KIX …）
```

### 對話持久化與 session（新對話）

對話存 SQLite `chat_messages` 表，伺服器端為準：重開瀏覽器、換裝置都接得回來。

- `chat_messages.session_id` = 對話 thread。**LLM 上下文只讀當前 session 的
  最近 16 則**；目前的 session id 存 `app_settings('chat_session')`。
- 聊天面板 ✚「新對話」→ `POST /api/chat/session` 換一個 id：上下文歸零、
  面板清空，**舊訊息全部保留在主頁「AI 助理」的歷史紀錄**（顯示所有 session）。
  目前對話是空的時 ✚ 不會空轉開新 session。
- 🧹 按鈕 = `DELETE /api/chat/history`，全部刪除（含伺服器端），有 confirm。
- 舊資料遷移：init_db 對 `chat_messages` 補 `session_id` 欄位，
  既有訊息歸入 `'default'`。

### 主頁「AI 助理」分頁（設定 + 對話紀錄）

導覽列第四個分頁 `#tab-assistant`，聊天面板的 ⚙️ 也會跳過來。兩個 panel：

**助理設定**（原本在聊天視窗裡，已移到主頁）：**模型**（datalist 建議 + 自由填）、
**API key**、**API 端點**。存 SQLite `app_settings` 表，`GET/PUT /api/chat/settings`。

- 優先序：**UI 設定 → .env／環境變數 → 預設值**。「還原 .env」按鈕清掉 UI 覆寫。
- API key 只儲存、不回傳完整值（GET 只給 `sk-proj…CY4A` 遮罩）；格式驗證 `sk-` 開頭。
- 儲存有 loading 狀態與成功／失敗 notice（ui-ux-pro-max：表單要可見 label、
  submit 要有回饋、驗證錯誤顯示在欄位旁）。
- 沒 key 時聊天面板會提示到這個分頁設定。
- 換到 gateway 計價表（LLM_PRICING）沒有的模型時，成本儀表板該模型會以 $0 計價
  —— token 數照記，補價目即可回溯。

**對話紀錄**：依 session 收合的卡片列表（原生 `<details>`，無 JS 狀態）——
每段對話一張卡，標題 = 第一句使用者訊息（42 字截斷）+ 日期 + 則數，
預設全部收起、只有「進行中」那段展開，點標題看細節（角色圖示、動作膠囊、
reference 連結、時間戳；跨天才插日期分隔線）。空狀態附「開啟聊天」行動按鈕。
頁首 head-stat 顯示目前模型／key 狀態／訊息數。

### Reference 航班連結

工具實作回傳 `_refs: [{label, url}]`（agent 取出放進 `action.refs`，不回餵模型），
聊天泡泡與主頁紀錄都把它渲染成可點的金色膠囊（「✈️ Peach NT$4,990」），
使用者不用從回覆文字裡找連結：

| 工具 | refs |
|---|---|
| `search_flights` | 最便宜前 3 個選項（航空公司＋價格 → Google Flights） |
| `search_cheapest_dates` | 最便宜前 3 個日期（日期＋價格 → 該日期查價頁） |
| `track_flight` | 該航線的 Google Flights 查價頁 |
| `get_price_history` | 最近一筆報價的訂票連結 |

refs 存在 `chat_messages.actions_json` 裡，歷史紀錄重新載入照樣可點。

### 輸出品質：中文航空名 + markdown 規範

**航空公司中文化用查表，不用 LLM 翻譯**（`flightclaw/airlines.py`，~130 家，
key 對齊 fli Airline enum 的 .value）：翻譯是確定性的，交給 prompt 只會偶爾翻錯
（「捷星日本」vs「日本捷星」）。在 `_agent_search_flights` 的工具結果層套用，
所以模型看到的、refs 膠囊上的都是中文；沒收錄的公司原文 fallback，不會錯只是沒翻。

**Markdown 兩頭一起管**：
- system prompt 定死輸出格式：一個選項一行
  `**樂桃航空** NT$4,990｜直飛｜02:25 → 07:00`、重點數字粗體、最多 3 個選項、
  **文字裡不貼網址**（refs 膠囊會自動附，貼了重複）、不用表格／大標題、先結論後細節。
- 前端 `mdRender()` 從「換行 → <br>」升級成逐行 block 渲染：
  `- 清單`（金色圓點）、`1. 編號`、`### 標題`、`---` 分隔線、空行段距，
  聊天泡泡與主頁對話紀錄共用同一個渲染器。
- 已知極限：gpt-4o-mini 對「不要客套結尾」這類否定指令偶爾漏抓，換 gpt-4o 即改善。

**訊息複製鈕**：每則訊息都可一鍵複製 markdown 原文（不是渲染後的 HTML）。
聊天泡泡 = 角落 📋（hover 顯示、觸控裝置常駐半透明）；主頁紀錄 = 時間戳旁
「⧉ 複製」（事件委派，重繪不掉 handler）。clipboard API 失敗時退回
textarea + execCommand，成功給 1.2 秒 ✅ 回饋。

### 台灣國定假日：查表，不猜

**問題**：使用者說「幫我追蹤明年國慶」，agent 沒有這張表就只能自己猜 10/10
前後放幾天——而台灣從 **2025 下半年起取消「調移上班日湊連假」**，補假規則
（遇週末只補假、不補班）是行政院人事行政總處**每年公告**的行政決定，不是
固定公式，猜錯會讓使用者訂錯出發／回程日期，是真金白銀的錯誤。

**做法**：`flightclaw/holidays.py`，資料來自官方新聞稿與行事曆整理（非模型腦補），
並用 `flightclaw/scripts/verify-holidays.py` 對官方逐日日曆表核對過每一段區間：

- 收錄 **2026、2027** 兩年官方已公布的完整國定假日／連假範圍
  （來源：[115年辦公日曆表](https://www.dgpa.gov.tw/information?uid=82&pid=12574)、
  [116年辦公日曆表](https://www.dgpa.gov.tw/information?uid=82&pid=12983)）
- 外加 **2028 元旦連假（2027-12-31～2028-01-02）**：117 年整份日曆表還沒公布，
  但 116 年日曆表已經把 2027-12-31（五）列為補假日（2028/1/1 逢週六），所以這段
  範圍是確定的 —— 這是 2027 年底唯一還能規劃的連假，漏掉等於少一個出國窗口
- ~45 個口語別名（國慶/雙十、過年/春節/除夕、孔子誕辰、光復節官方全名……）→ canonical 名稱
- 查到未公布的年份：**固定西曆日期**的假日（國慶 10/10、元旦 1/1…）仍給出
  基準日、如實說「還沒公布連假範圍」；**農曆假日**（春節/端午/中秋）連基準日
  都給不出來，直接請使用者等公告或給明確日期 —— 沒有半吊子的「估計值」
- 查到的話 `_refs` 附官方公告連結，使用者可以自己核對

**顯示在哪**：除了「行事曆」分頁的連假清單，「假期探索」的票價日曆也把連假疊上去 ——
排假期的順序是「哪幾天放假」先於「哪天票便宜」，兩件事分在兩個分頁，等於要人先查
好日期再回來對格子。做法是票價的三段色（最低／相對低／較高）留給票價，連假走另一
個維度：格子頂端一條紅帶（連續幾天接成一條橫線，看得出連假多長）、起始日多一條左
緣、日期數字轉紅，名稱與範圍放在月標題下的 chip。手機版每格變成一列，紅帶改成左緣
紅條並附上假日名稱標籤。

那排 chip **永遠都畫**，而且分三種話講：有連假 → chip；`PUBLISHED_YEARS` 內但該月
沒假 → 「無國定連假」；不在 `PUBLISHED_YEARS`（例如掃描窗口拉到 2028）→
「2028 年行事曆尚未公布」。空著跟「沒有」長得一樣，而「還沒公布」被講成「沒有連假」
會讓人白白放棄一段可能存在的假期 —— 跟 `resolve_holiday` 不猜未公布年份是同一個原則。
（另一個好處：每個月的日期格因此對得齊。）

**核對腳本**：`python3 flightclaw/scripts/verify-holidays.py`（唯讀，不會自動改表）
把逐日官方日曆重新併成連假區間，跟表裡的 range 逐筆比對，並反向找出「官方有 3 天
以上連假、表裡卻沒有」的漏網項目 —— 2027-12-31 那筆跨年補假就是這樣抓到的。
117 年日曆表公布後再跑一次，就能補上 2028 其餘假日。

System prompt 規則：提到假日名稱一定先呼叫 `resolve_holiday`，查到範圍後
**還要跟使用者確認出發／回程日期**，不能自己假設要玩幾天。

**實測**（2026-08-23，今天是 2026 年）：
- 「明年國慶連假的機票」→ 自己換算年份=2027 → 查到 **2027-10-09～2027-10-11**（附官方連結）→ 反問出發/回程日期，沒有自己瞎猜天數
- 「2029年中秋節」（農曆、未公布）→ 誠實回「尚未公布，沒有固定西曆日期，建議等公告或給明確日期」
- 接著給日期「10/9～10/11 追蹤台北飛大阪」→ 正確落地成 `TPE-KIX-2027-10-09-RT-2027-10-11`

**關鍵決策：工具不直接碰 DB，包在既有 endpoint 函式之上。**
聊天加的追蹤和 UI 手動加的走同一條路 —— 同一張 `tracked_flights`、
同一個每日查價排程（daily_check）、同一套 Telegram 跌價通知。
Agent 只是多了一個「嘴巴」，不是多了一套平行系統。

## 2. 八個工具

| 工具 | 做什麼 | 底層 |
|---|---|---|
| `resolve_holiday` | 「國慶」「過年」「中秋」→ 官方公布的連假日期範圍 | `holidays.resolve()` |
| `resolve_airports` | 「東京」「日本」→ IATA 代碼（中英文模糊比對） | `airports.resolve()` + 新增的 `airports.search()` |
| `search_flights` | 指定日期即時查價 | `/api/search` 同邏輯（Google Flights 爬蟲） |
| `search_cheapest_dates` | 區間內找最便宜出發日（彈性日期） | fli `SearchDates`（價格月曆） |
| `track_flight` | 加入每日追蹤（預設進「AI助理」版面） | `POST /api/flights` 同邏輯 |
| `list_tracked` | 列追蹤清單＋最新價＋買點建議 | `GET /api/flights` |
| `untrack_flight` | 移除追蹤（不知道 id 會先 list 再刪） | `DELETE /api/flights/{id}` |
| `list_boards` | 版面與追蹤數 | `GET /api/flight-boards` |
| `get_price_history` | 價格歷史＋advice（BUY_NOW/WAIT、信心度） | `GET /api/flights/{id}/history` |

工具丟例外 → 包成 `{"error": ...}` 回餵模型，讓它向使用者解釋，而不是 500。

## 3. 成本與觀測

- 每則 `/api/chat` 記一行 JSONL 到 `~/.arthur-digest/cost_log/flightclaw.jsonl`，
  **格式與 ai/stock digest 完全相同**；gateway 的 `readLedger` 已加上
  `'flightclaw'`（`.gateway-dev-proxy.mjs` 與 `start-all.sh` heredoc 兩份都改了），
  portal「API 花費」分頁下次 gateway 重啟後直接看得到。
- 實測單輪成本：純 DB 問題 ~3k input tokens（≈ $0.0005）；帶一次即時查價 ~3.3k；
  list→untrack 兩段 ~10.6k（list_tracked 上限 40 筆是最大 token 來源）。
- 限流：`FLIGHTCLAW_CHAT_HOURLY_LIMIT`（預設 40/時）。這個端點經 gateway 上公網，
  沒有這層的話任何拿到網址的人都能燒 OpenAI 額度。

## 4. 設定（flight_claw/.env）

```
OPENAI_API_KEY=sk-…            # 與 digest 共用同一把
FLIGHTCLAW_LLM_MODEL=gpt-4o-mini
FLIGHTCLAW_CHAT_HOURLY_LIMIT=40
# OPENAI_BASE_URL=…            # Azure/proxy/vLLM 時才需要
# FLIGHTCLAW_COST_LOG_DIR=…    # 預設 ~/.arthur-digest/cost_log
```

沒填 key：聊天面板照常出現，回覆「尚未設定 OPENAI_API_KEY」。

## 5. 已驗證的對話流（2026-08-23 實測）

1. 「我現在有哪些追蹤版面？」→ `list_boards` → 正確列出 6 版面。
2. 「12/20 台北飛大阪單程多少錢？」→ 模型自己把大阪→KIX、12/20→2026-12-20（未來日期）
   → `search_flights` → Jetstar NT$2,963 直飛 + 訂票連結。
3. 「幫我追蹤，目標 2500」（帶上一輪 history）→ `track_flight` → mutated=true。
4. 「把剛剛那筆刪掉」→ 模型先 `list_tracked` 找到確切 id 再 `untrack_flight` ✔。
5. 設定區：PUT model=gpt-4o → 覆寫生效；壞 key（非 sk- 開頭）→ 400；還原 .env ✔。
6. 對話持久化：兩個獨立 request（前端不帶 history）第二句能答出第一句講過的目的地；
   GET /api/chat/history 完整還原 4 則；DELETE 清空 ✔。

## 6. 之後可以做的（按價值排序）

1. **接進 Watch 模型**（見 DESIGN-watch-architecture.md P1）：新增工具
   `create_watch`——「過年去日韓 7–12 晚、25k 以內通知我」這種彈性意圖，
   目前 agent 只能拆成多筆精確追蹤，Watch spec 才是它的正確落點。
   聊天介面天生適合建 watch：四步精靈的資訊在一句話裡都有了。
2. **串流回覆（SSE)**：現在整輪工具跑完才回，一次即時查價要等 5–20 秒；
   先把「正在查價…」的工具進度推給前端，體驗差很多。
3. **Telegram 入口**：同一個 run_chat() 掛在 Telegram bot 上，
   跌價通知下面直接回「現在值得買嗎？」。
4. 模型升級路徑：換 `FLIGHTCLAW_LLM_MODEL` 一個變數即可；
   工具 schema 是標準 OpenAI 格式，之後換 Claude（tool use 格式轉一層）也不難。
