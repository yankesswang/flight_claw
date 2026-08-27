# API 花費（誰花的）

## 為什麼

帳單會來，但帳單不會告訴你錢是誰花的。

這件事之前不是沒有紀錄，是**紀錄答不出那個問題**。`maps_call_log` 逐筆記了每一次
Google 呼叫，`~/.arthur-digest/cost_log/flightclaw.jsonl` 逐筆記了每一次 LLM 的
token。兩本帳都很準，但一本只知道 endpoint，另一本連 endpoint 都沒有 —— 每一列的
stage 都寫死成 `chat`，即使那次呼叫其實來自行程規劃。

於是「這個月比上個月貴」只能看到總數，看不到是**你昨晚在 AI 助理裡聊了兩小時**，
還是**排程每天早上自己跑掉的**。這兩件事該做的處置完全相反：前者是你自己決定要不
要少用，後者是去把排程調鬆一點。在對帳單上它們長得一模一樣。

所以這個功能只補一樣東西：**歸戶**。

## 三個設計決定

### 存用量，不存金額

`api_usage` 一列是一次對外的付費呼叫，存的是 token 數、呼叫次數、element 數 ——
**沒有一欄是金額**。金額在 `summary()` 讀取時才由「用量 × 單價表」算出來。

這樣改單價會回溯重算整段歷史，那正是要的行為：單價本來就會變（換方案、模型降價），
而 token 數不會。存事實、算推導值，是這頁唯一能同時做到「歷史可信」與「單價可改」
的形狀。跟 portal 的 digest 儀表板是同一個決定。

單價一律走環境變數覆寫，不開放從畫面改。改單價會讓上個月的帳跟著變，那不該是一個
在網頁上按一下就發生的事；改動要留在版本控制裡。

### 歸戶走 contextvar，不走參數

`usage.attribute("itinerary", trip_id)` 包在進入點，底下所有 vendor client 自動
歸戶。不把 actor 一路當參數傳，是因為中間隔了三四層（route → itinerary →
maps.routes → client），每一層都多一個只為了轉交的參數，最後一定會有人忘記傳 ——
而忘記傳的那次不會報錯，只會安靜地變成「未歸戶」。

有一個例外必須用 `default_attribute()`：`stays.scan.search()` 同時被住宿頁與 AI
助理呼叫。從助理來的那次要留在 `chat` 名下，用 `attribute()` 蓋掉的話，助理看起來
就永遠不花錢，而畫面上不會有任何異常。這條有測試守著。

### 估算以資料的形式被帶著走

這頁上除了 LLM 以外，**沒有一塊錢是帳單上抄下來的**。Composio 與 SerpApi 的單價取
決於方案，方案換了就不準。所以每個 vendor 的定價都帶 `confidence`（準／約略／很粗
略），畫面上直接標在金額旁邊，算式在頁尾攤開。

跟 `costs.py` 對當地物價的處理是同一個原則：估算要以資料的形式被帶著走，而不是在
頁尾放一行免責聲明。一個看起來很精確的謊比一個標明是估算的數字危險得多。

沒有定價的 vendor 一律算 0，然後列進 `unpriced` —— 寧可少報，但少報的部分要說出來。

## 一個記錯就整頁失真的地方

**Composio 按「一次工具執行」收費，不是按矩陣裡的 element 數。**

`units` 欄位老實存著 element 數（79 次 computeRouteMatrix 查了 2,349 個 element），
因為那是有用的資訊。但計價要用 `basis: "call"`。第一版拿 element 去乘單價，行程規劃
的花費變成 $11.7；正確算法是 $2.1。兩個數字看起來一樣精確。

所以 `basis` 寫成 `VENDOR_PRICING` 裡的資料而不是留在腦子裡，並且有一個測試專門釘
「查 25 個 element 跟查 1 個，帳單是同一個數字」。

## 記帳絕不影響主流程

`usage.record()` 整個包在 try/except 裡，寫入失敗就靜靜放棄。帳本壞掉最多是少一列，
不可以讓查價或回覆失敗。有測試把 `get_session` 換成會爆的版本，確認 `record()` 不
往外丟例外。

## 檔案

| 檔案 | 做什麼 |
|---|---|
| `flightclaw/usage.py` | 資料表、歸戶 contextvar、單價表、`summary()` |
| `flightclaw/routes_usage.py` | `GET /api/usage/summary`、`GET /api/usage/pricing` |
| `flightclaw/migrations.py` `m020` | 建 `api_usage`，並回填 `maps_call_log` 與 LLM jsonl |
| `flightclaw/ui/js/usage.js` | 「API 花費」分頁（自己註冊，boot.js 不用改） |
| `flightclaw/ui/css/usage.css` | 沿用系統狀態那套視覺，只加佔比長條與每日直方圖 |
| `tests/test_usage.py` | 歸戶、計價基準、失敗照記、記帳不影響主流程 |

記帳點（每個 vendor 只有一個，都在那個 vendor 唯一出去的地方）：

    agent._log_cost          → openai        （chat / itinerary 用 operation 分開）
    maps.routes._log         → composio_maps （車程、矩陣）
    maps.places._log         → composio_maps （地點、照片）
    stays.serpapi._fetch     → serpapi
    stays.amadeus._get       → amadeus       （token 交換不計，那不是查資料）

## 回填

`m020` 上線時就把兩本舊帳搬進來，不必等一個月才知道這頁有沒有用。歸戶只能推：maps
有 `trip_id` 的算行程規劃，LLM 那本帳當時全部走 AI 助理。推不出來的寫 `unknown`，
不猜 —— 畫面上「未歸戶」那一列會說明它多半是上線前的舊紀錄。
