# crawl4AI 訂票網站爬蟲可行性研究

> **狀態：2026-08-30 研究完成，尚未接進任何 provider。**
> 目的：評估用 [crawl4AI](https://github.com/unclecode/crawl4ai)（基於 Playwright 的 LLM-friendly 爬蟲）能不能作為
> 現有 `booking_scrape` provider（見 `scripts/booking/`）之外，flight_claw 機票/住宿比價的額外資料來源。
> 測試路線固定用 TPE→HKG（短程）與 TPE→LHR（長程），2026-09-15，經濟艙單程，方便跨站比對同一班機。

---

## 1. 網站可爬性總表

| 網站 | 狀態 | 說明 |
|---|---|---|
| **Trip.com** | ✅ 直接可爬 | 無需 stealth，單一 GET 就有完整結果 |
| **Expedia** | ✅ 直接可爬 | 短時間內重複打同一網域會觸發臨時限流（見 §3） |
| **Kayak** | ✅ 直接可爬 | |
| **Momondo** | ✅ 直接可爬 | 跟 Kayak 同引擎（同屬 Booking Holdings），常出現一模一樣的報價 |
| **Google Flights** | ✅ 可爬，但一定要開 stealth | 見 §2 |
| **Agoda（飯店）** | ✅ 直接可爬 | 城市頁測試（非搜尋頁）成功，飯店清單/評論/價格都正常 |
| **Skyscanner** | ❌ 硬擋 | PerimeterX，直接跳「Are you a person or a robot?」CAPTCHA 頁，開 stealth 也一樣 |
| **Priceline** | ❌ 硬擋 | PerimeterX，403 + "Access to this page has been denied"（crawl4AI 自己就能辨識並標記） |
| **Kiwi.com** | ⚠️ 不確定 | 沒被擋，但直連組出來的搜尋網址會導回首頁的熱門目的地推薦，抓不到真正的搜尋結果。可能深層連結格式不對，或該頁需要走前端互動（打字搜尋框、按搜尋鍵）才會觸發 |
| **Agoda（機票）** | ⚠️ 不確定 | 跟 Kiwi 同樣的狀況——沒被擋，但頁面載入後搜尋框是空的，結果全部顯示「-」 |

**要嘗試 Skyscanner / Priceline** 需要住宅代理 IP + 真正的 CAPTCHA 破解服務，工程量完全是另一個量級，而且很可能違反對方 ToS，先不建議投入。

---

## 2. 技術眉角

### 2.1 環境建置

```bash
python3 -m venv venv && source venv/bin/activate
pip install -U crawl4ai
crawl4ai-setup   # 會下載 Chromium / Chrome Headless Shell / ffmpeg，第一次跑要幾分鐘
```

### 2.2 `wait_until` 策略要分兩種

- **多數訂票網站**（Expedia、Kayak、Momondo、Trip.com）：用 `wait_until="domcontentloaded"` +
  `delay_before_return_html=8~10` 秒。這些搜尋頁會持續背景輪詢即時報價，若用 `networkidle`
  幾乎必定在 60 秒逾時（`Page.goto: Timeout ... waiting until "networkidle"`）。
- **Google Flights** 是例外：一定要用 `wait_until="networkidle"`，否則抓到的是空殼（`domcontentloaded`
  抓到的內容只有幾千字元，真正的班機清單要等到 network idle 才會渲染完）。

### 2.3 Google Flights 一定要開 stealth，而且網址要精確

不開 `enable_stealth=True`，每次都會被導到 Google 自己的
「we've detected unusual traffic... solving the CAPTCHA will let you continue」阻擋頁。
開了 stealth（`patchright` + navigator 偽裝）之後就完全正常。

網址要注意：

```
https://www.google.com/travel/flights/search?q=One%20way%20flights%20from%20<A>%20to%20<B>%20on%20<date>&curr=USD&hl=en&gl=us
```

- `q=` 裡沒加 **"One way"**，預設會抓成**來回票價**（round trip），跟其他單程網站沒有可比性。
- 沒加 `curr=USD&hl=en&gl=us`，會依照請求來源自動判斷地區，這次測試環境在台灣，沒加時直接顯示 `NT$`。

### 2.4 Expedia 短時間內重複打會被限流

同一 session 內、約 10 分鐘內對 `expedia.com` 打第二次搜尋，直接收到明確的
`429 Too Many Requests`，頁面標題是 `"Bot or Not?"`。幾分鐘後（沒做任何特殊處理，純等待）再打一次就恢復正常。
**結論：對同一網域的請求要間隔開，不要短時間內連續打。**

### 2.5 範例程式（可直接參考）

```python
from crawl4ai import AsyncWebCrawler, BrowserConfig, CrawlerRunConfig, CacheMode

browser_conf = BrowserConfig(
    headless=True, browser_type="chromium", enable_stealth=True, verbose=False,
)
run_conf = CrawlerRunConfig(
    cache_mode=CacheMode.BYPASS,
    page_timeout=45000,
    wait_until="domcontentloaded",      # Google Flights 要改成 "networkidle"
    delay_before_return_html=8.0,
    magic=True,
    simulate_user=True,
    override_navigator=True,
)
async with AsyncWebCrawler(config=browser_conf) as crawler:
    result = await crawler.arun(url=url, config=run_conf)
    # result.markdown.raw_markdown 是乾淨的 markdown
    # result.html 是完整 HTML
```

### 2.6 各站搜尋網址範本（TPE→HKG 為例）

```
Trip.com:
https://us.trip.com/flights/showfarefirst?dcity=TPE&acity=HKG&ddate=2026-09-15&triptype=ow&class=y&lowpricesource=searchform&quantity=1&searchboxarg=t&nonstoponly=off&locale=en-US&curr=USD

Expedia:
https://www.expedia.com/Flights-Search?flight-type=on&mode=search&trip=oneway&leg1=from:TPE,to:HKG,departure:09/15/2026TANYT&passengers=adults:1&options=cabinclass:economy

Kayak:
https://www.kayak.com/flights/TPE-HKG/2026-09-15?sort=bestflight_a

Momondo:
https://www.momondo.com/flight-search/TPE-HKG/2026-09-15

Google Flights:
https://www.google.com/travel/flights/search?q=One%20way%20flights%20from%20Taipei%20to%20Hong%20Kong%20on%202026-09-15&curr=USD&hl=en&gl=us
```

---

## 3. 跨站比價結果（2026-08-30 快照）

抓同一班機（不是各站各自的「最便宜」，是鎖定同一班機、同一日期）做交叉比對，避免不同艙等/航班混進來誤導。

### 3.1 短程：TPE→HKG（HK Express 直飛，13:40–15:35，1h55m）

| 平台 | 價格 (USD) |
|---|---|
| Kayak | **$74** |
| Trip.com | $76 |
| Momondo | $79 |
| Expedia | $81 |
| Google Flights | $82 |

價差 **$74~$82，約 11%**——同一班機、同樣的簡單庫存，價差幾乎等於各平台的純加價幅度。

### 3.2 長程：TPE→LHR（Etihad 經阿布達比轉機，轉機 13h15m，總飛行 30h05m）

| 平台 | 價格 (USD) |
|---|---|
| Trip.com | **$394** |
| Kayak | $401（另有更限制的 "Economy Basic" 艙等 $377） |
| Momondo | $401 |
| Google Flights | $402 |
| Expedia | ❌ 這個艙位/航班組合**完全沒出現** |

Trip/Kayak/Momondo/Google 這四家彼此只差 **2%**，比短程還要小。

**但 Expedia 完全沒有這個「長轉機、便宜艙位」的選項**——它能找到的同城市對、同航空公司最便宜選項，是另一個艙等組合（轉機只有 1h25m，總飛行 18h20m），要價 **$519**。跟 Trip.com 的 $394 相比，差了 **32%**。

### 3.3 結論：長程線的大價差主因是「艙位庫存」，不是「加價」

- **短程線**：各 OTA 拿到的是同一批簡單庫存，價差幾乎就是各家的分潤/加價空間，通常個位數到十幾趴。
- **長程線**：真正拉開差距的是**某些 OTA 根本拿不到某個便宜艙位/轉機組合的庫存合約**（這次是 Expedia 拿不到 Etihad 那個長轉機的便宜艙等），不是同一個東西賣不同價，而是**賣的東西本來就不一樣**。
- **實務含意**：flight_claw 之後如果要做「同班機跨平台比價」，光比對 flight number 是不夠的，一定要連艙等/轉機時間一起核對，不然很容易把「庫存落差」誤判成「大撿便宜機會」。

---

## 4. 下一步

- 若要接進 flight_claw 當正式 provider，Trip.com / Expedia / Kayak / Momondo 都可以直接用固定網址 GET，不需要 stealth；照抄 `booking_scrape` provider 的 Playwright 模式即可（見 `scripts/booking/`）。
- Google Flights 需要額外開 `enable_stealth=True` + `networkidle`，穩定性比其他四家脆弱一些，當備用來源比較合適。
- Kiwi.com / Agoda 機票要花時間先找到真正的深層連結格式，或改用表單互動（填輸入框、按搜尋鍵）取代直連網址，目前投資報酬率不明，先擱置。
- Skyscanner / Priceline 不建議投入，除非之後決定要上住宅代理 + CAPTCHA 破解的基礎設施。
