# Flight Claw iOS App（apps/mobile）

React Native + Expo SDK 57 的消費者版 App，把 Flight Claw 的核心功能包成手機介面。
架構參考 gas-dispatch-system 的 `apps/mobile` 包法。

## 五個分頁

| 分頁 | 內容 | 資料來源 |
|---|---|---|
| ⚡ 今日 | 今日機會：達標/新低/免取消將到期的機票與住宿訊號 | `GET /api/today` |
| 🧭 探索 | 假期探索：全年掃描 TOP 低價窗口 + 逐月最佳 | `GET /api/vacations` |
| 📈 追蹤 | 機票 / 住宿 / 匯率 三段追蹤看板（含 60 天走勢圖） | `/api/flights`、`/api/stays/tracks`、`/api/fx/*` |
| 🧳 旅程 | 旅程列表 + 詳情（倒數、費用預估區間、行前清單可勾選） | `/api/trips`、`PUT /api/trips/checklist/{id}` |
| 💬 助理 | AI 助理，跟網頁版共用同一個對話 session 與工具 | `/api/chat`、`/api/chat/history` |

## 啟動（iOS 模擬器）

前置：後端要先在跑（port 1543）、Xcode + iPhone 模擬器、Node 18+。

```bash
cd apps/mobile
npm install                 # 第一次需要

# 1. 開模擬器
xcrun simctl list devices available | grep iPhone   # 查 UDID
xcrun simctl boot <UDID>
open -a Simulator

# 2. 啟動 Metro —— 注意兩個坑（見下）
npx expo start --port 8082

# 3. 另開終端機：叫起 Expo Go 再開專案
xcrun simctl launch <UDID> host.exp.Exponent
sleep 10
xcrun simctl openurl <UDID> exp://127.0.0.1:8082
```

### 踩過的坑（跟 gas-dispatch 的 RUN_APP.md 不同之處）

1. **不要用 `--localhost`**：Node 24 會把 localhost 解成只綁 IPv6 `::1`，
   但模擬器裡的 Expo Go 拿 `exp://localhost` 會轉成 IPv4 `127.0.0.1` 去連 → 
   「Could not connect to development server」。用預設 LAN 模式（綁 0.0.0.0）就沒事。
2. **port 8081 常被別的專案佔用**（gas-dispatch 的 Metro），所以固定用 8082。
3. **Expo Go 版本要對到 SDK**：模擬器上如果裝的是舊 SDK 的 Expo Go，會顯示
   「Project is incompatible with this version of Expo Go」。裝法：
   ```bash
   # 從 https://api.expo.dev/v2/versions 查 sdkVersions["57.0.0"].iosClientUrl
   curl -sL <iosClientUrl> | tar xz -C /tmp/expogo
   mkdir "/tmp/Expo Go.app" && mv /tmp/expogo/* "/tmp/Expo Go.app/"
   xcrun simctl install <UDID> "/tmp/Expo Go.app"
   ```
4. **首次啟動的 Dev tools 卡片**沒辦法用指令點掉，但可以直接寫 defaults 跳過：
   ```bash
   xcrun simctl spawn <UDID> defaults write host.exp.Exponent EXDevMenuIsOnboardingFinished -bool true
   ```

## App 怎麼找到後端

[src/api.ts](src/api.ts)：從 Metro 的 `scriptURL` 取 host（跑後端的那台機器），
接 port **1543**。模擬器、實機都不用改設定；要強制指定就設環境變數
`EXPO_PUBLIC_API_URL=http://<host>:1543` 再啟動 Metro。

## 設計語彙

[src/theme.ts](src/theme.ts)：淺色底、深藍墨字、單一強調色（claw 橘 #E8552F）。
訊號色只給「該行動」的徽章用（BOOK_NOW 綠 / FINAL_CALL 紅 / 再等等 灰），其他一律安靜。
走勢圖是純 View 長條（[src/components/ui.tsx](src/components/ui.tsx) 的 `Sparkline`），零圖表依賴。

## 已驗證（2026-08-28，iPhone 16 Pro 模擬器）

- 五個分頁全部真資料渲染（今日住宿卡、探索 TOP50、住宿追蹤兩筆、匯率三對含走勢、旅程四趟）
- 旅程詳情 modal：費用預估區間（low–high）、行前清單逾期紅字
- AI 助理完整回路：發問 → 後端 agent 查價 → 回覆氣泡 + 動作膠囊
- 後端斷線時每頁有重試畫面；無資料時有空狀態文案
