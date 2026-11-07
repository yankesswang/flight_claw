# FlightClaw 行事曆匯出（Trip Calendar）— 設計

TREK 整合的第 3 階段（總表見 [DESIGN-bookings.md](DESIGN-bookings.md)），對應 TREK 的
per-trip / all-trips ICS feed。實作在 `trip_calendar.py`，純手寫 RFC 5545，不加相依套件。

## 寫進去什麼

| 事件 | 型式 | UID |
|---|---|---|
| 整趟旅程 | 全天，出發日到回程日（含） | `{trip}-trip` |
| 去程／回程航班 | 定時，含 PNR、航廈 | `{trip}-flight-outbound/inbound` |
| 每段住宿 | 全天，入住日到退房日（不含），含確認碼、免費取消期限、座標 | `{trip}-stay-{id}` |
| 訂位（取消的不列） | 有時間就定時、只有日期就全天；待確認的標「（待確認）」 | `{trip}-res-{id}` |
| 排好時間的景點（`items=false` 可關） | 定時，含地址與座標 | `{trip}-item-{id}` |
| 沒做完的行前待辦（`todos=false` 可關） | 全天，到期日 | `{trip}-todo-{id}` |

UID 固定，訂閱的行事曆每次重抓才會「更新同一筆」而不是「多一筆」。

## 時間：floating，不帶時區

App 存的所有時間都是當地牆上時鐘的字串，沒有時區。寫成 floating time，行事曆就照字面
顯示：人在京都時 10:15 的新幹線就是 10:15。硬套台北時區會在抵達日本之後整份往前推一小時。

代價：航班起訖跨時區，事件長度會差一個時差。描述裡寫明「起飛與抵達都是各自的當地時間」。

## 其他細節

- 折行照 **UTF-8 位元組**（75），不是字元；中文一個字三個位元組，照字元切會切壞字
- 日期格式壞掉的那一筆不寫（不會出現 `DTSTART:None` 讓整份匯入失敗）
- 待辦寫成全天 VEVENT，不用 VTODO：iOS／Google 行事曆訂閱都不顯示 VTODO
- 結束早於開始（跨換日線、打錯）時改用 `DURATION:PT1H`

## API

```
GET /api/trips/{id}/calendar.ics?items=true&todos=true
GET /api/calendar.ics?items=true&todos=true      所有還沒結束的旅程
```

GET、不帶 body，訂閱（`webcal://`）的行事曆 App 才抓得到。旅程詳情頁「行事曆」按鈕可下載
或複製訂閱網址；從 localhost 開的頁面會提醒訂閱網址只有這台電腦連得到。
