"""Shared Chat / MCP tool registry for FlightClaw.

Holds the canonical tool schemas (`TOOL_SCHEMAS`), UI action capsule labels
(`ACTION_LABELS`), mutating-tool set (`MUTATING_TOOLS`), read-only tool helpers
(`READ_ONLY_TOOLS`, `read_only_tools`, `is_read_only`), and implementation map
(`TOOL_IMPLS`).

Design note on circular imports:
  * `agent.py` imports `TOOL_SCHEMAS`, `ACTION_LABELS`, `MUTATING_TOOLS` from here.
  * `api.py` imports `tool_registry` and calls `register_impls(...)` after
    defining the 37 `_agent_*` wrappers, keeping `_AGENT_TOOL_IMPLS = TOOL_IMPLS`.
  * Standalone callers (e.g. `server.py` for MCP) import `tool_registry` and
    call `ensure_populated()`, which lazily imports `api` only when `TOOL_IMPLS`
    is not yet populated.
"""

from __future__ import annotations

from typing import Callable


TOOL_SCHEMAS: list[dict] = [
    {
        "type": "function",
        "function": {
            "name": "resolve_airports",
            "description": (
                "把城市／國家／區域名稱（中英文皆可，如「東京」「日本」「東北亞」）"
                "解析成 IATA 機場代碼。查價或追蹤前，只要使用者給的不是代碼就先呼叫這個。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "地名，如 東京、大阪、日本、首爾"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "resolve_holiday",
            "description": (
                "查台灣國定假日／連假的官方公布日期範圍，例如「國慶」「過年」「中秋」「228」。"
                "使用者提到假日名稱而不是明確日期時（尤其是「幫我追蹤明年國慶」這種），"
                "一定要先呼叫這個，不要自己用農曆或補假規則猜 —— 台灣的補假規則每年由"
                "政院公告決定，不是固定公式，猜錯會讓使用者訂錯出發日期。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "假日名稱，如 國慶、過年、中秋、228、光復節、勞動節"},
                    "year": {"type": "integer", "description": "西元年份。「明年」「今年」先自己換算成年份再填"},
                },
                "required": ["name", "year"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_flights",
            "description": "查指定日期的即時機票價格（Google Flights）。需要具體日期；日期彈性時改用 search_cheapest_dates。",
            "parameters": {
                "type": "object",
                "properties": {
                    "origin": {"type": "string", "description": "出發地 IATA 代碼，如 TPE"},
                    "destination": {"type": "string", "description": "目的地 IATA 代碼，如 NRT"},
                    "date": {"type": "string", "description": "出發日期 YYYY-MM-DD"},
                    "return_date": {"type": "string", "description": "回程日期 YYYY-MM-DD（來回票才填）"},
                    "cabin": {"type": "string", "enum": ["ECONOMY", "PREMIUM_ECONOMY", "BUSINESS", "FIRST"]},
                    "stops": {"type": "string", "enum": ["ANY", "NON_STOP", "ONE_STOP"]},
                    "limit": {"type": "integer", "description": "回傳幾個選項，預設 5"},
                },
                "required": ["origin", "destination", "date"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_cheapest_dates",
            "description": (
                "在一段日期區間內找最便宜的出發日（價格月曆）。適合「十月去東京哪天最便宜」"
                "「過年想出去玩 5 天」這類彈性日期問題。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "origin": {"type": "string", "description": "出發地 IATA 代碼"},
                    "destination": {"type": "string", "description": "目的地 IATA 代碼"},
                    "from_date": {"type": "string", "description": "區間起 YYYY-MM-DD"},
                    "to_date": {"type": "string", "description": "區間迄 YYYY-MM-DD"},
                    "trip_duration": {"type": "integer", "description": "來回票的停留天數（填了就是來回票）"},
                },
                "required": ["origin", "destination", "from_date", "to_date"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "track_flight",
            "description": "把一條航線加入每日價格追蹤。追蹤後系統每天自動查價、跌價會透過 Telegram 通知。",
            "parameters": {
                "type": "object",
                "properties": {
                    "origin": {"type": "string", "description": "出發地 IATA 代碼"},
                    "destination": {"type": "string", "description": "目的地 IATA 代碼"},
                    "date": {"type": "string", "description": "出發日期 YYYY-MM-DD"},
                    "return_date": {"type": "string", "description": "回程日期 YYYY-MM-DD（來回票才填）"},
                    "cabin": {"type": "string", "enum": ["ECONOMY", "PREMIUM_ECONOMY", "BUSINESS", "FIRST"]},
                    "stops": {
                        "type": "string",
                        "enum": ["ANY", "NON_STOP", "ONE_STOP"],
                        "description": "轉機條件。使用者說「只要直飛」「不要轉機」就填 NON_STOP",
                    },
                    "target_price": {"type": "number", "description": "目標價（TWD），低於它就提醒"},
                    "board": {"type": "string", "description": "放進哪個追蹤版面，預設「AI助理」"},
                },
                "required": ["origin", "destination", "date"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_tracked",
            "description": "列出目前追蹤中的航線（最新價、歷史最低、目標價、買點建議）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "board": {"type": "string", "description": "只看某個版面；不填 = 全部"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "untrack_flight",
            "description": "移除一條追蹤。需要確切的 flight_id；不確定就先 list_tracked。",
            "parameters": {
                "type": "object",
                "properties": {
                    "flight_id": {"type": "string", "description": "如 TPE-NRT-2026-12-20-RT-2026-12-25"},
                },
                "required": ["flight_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_boards",
            "description": "列出所有追蹤版面與各自的追蹤數。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_price_history",
            "description": "看一條追蹤航線的價格歷史與買點建議（BUY_NOW / WAIT、歷史最低、距最低 %）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "flight_id": {"type": "string"},
                },
                "required": ["flight_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_stays",
            "description": (
                "找住宿。回傳依「適合度」排序的候選（位置／價格分位／評分／條件），"
                "以及那幾天的價格帶。使用者說「找飯店」「住哪裡」「住宿多少錢」時用這個。"
                "務必先確認人數與房數 —— 住宿是按房計價，跟機票按人計價相反。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "city": {"type": "string", "description": "城市名、城市代碼或機場代碼（東京 / TYO / NRT 都可）"},
                    "checkin": {"type": "string", "description": "入住日 YYYY-MM-DD"},
                    "checkout": {"type": "string", "description": "退房日 YYYY-MM-DD"},
                    "adults": {"type": "integer", "description": "住幾個人（沒說就問，不要假設）"},
                    "area_id": {"type": "string", "description": "住宿區域 id，如 OSA:namba。不確定就省略"},
                    "budget_nightly": {"type": "number", "description": "每晚預算上限 TWD"},
                    "limit": {"type": "integer", "description": "回幾間，預設 3"}
                },
                "required": ["city", "checkin", "checkout"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_stay_by_name",
            "description": (
                "指名找一間住宿：使用者直接說了旅館名字（「XX 飯店這幾天多少」「幫我查 Kyostay Iroha」）"
                "時用這個，不要用 search_stays 再從清單裡猜。回傳那一間的房價、取消條款與"
                "相對市場的位置。城市仍然必填 —— 同名旅館到處都有，而且價格歷史掛在城市上。"
                "回傳的 name_matched=0 代表來源找不到名稱對得上的，要照實說，"
                "不要把它旁邊的飯店當成使用者要的那間。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "旅館名稱，照使用者說的原字（中英文皆可）"},
                    "city": {"type": "string", "description": "城市名、城市代碼或機場代碼；不確定就先問使用者"},
                    "checkin": {"type": "string", "description": "入住日 YYYY-MM-DD"},
                    "checkout": {"type": "string", "description": "退房日 YYYY-MM-DD"},
                    "adults": {"type": "integer", "description": "住幾個人（沒說就問，不要假設）"},
                    "limit": {"type": "integer", "description": "回幾間，預設 3"}
                },
                "required": ["query", "city", "checkin", "checkout"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "recommend_stays_for_itinerary",
            "description": (
                "根據一趟已排好的逐日行程推薦住宿。工具會先用景點座標、每天分布與晚歸地點"
                "選住宿區，再搜尋該區的實際住宿候選。使用者說『照我的行程住哪』時，"
                "先用 list_itineraries 取得 trip_id，再用這個；不要改用一般 search_stays 猜區域。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "trip_id": {"type": "string"},
                    "budget_nightly": {"type": "number", "description": "每晚預算上限 TWD"},
                    "min_rating": {"type": "number", "description": "最低住宿評分"},
                    "limit": {"type": "integer", "description": "回幾間，預設 3"},
                },
                "required": ["trip_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "track_stay",
            "description": (
                "把一間旅館加入每日追蹤（釘選）。可用 flight_id 綁到已追蹤的機票，"
                "這樣那趟行程就能算出機票＋住宿的總成本。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "property_id": {"type": "string", "description": "search_stays 回傳的 property_id"},
                    "city": {"type": "string"},
                    "checkin": {"type": "string"},
                    "checkout": {"type": "string"},
                    "adults": {"type": "integer"},
                    "rooms": {"type": "integer"},
                    "target_nightly": {"type": "number", "description": "每晚目標價 TWD"},
                    "flight_id": {"type": "string", "description": "要綁的機票追蹤 id（可省略）"}
                },
                "required": ["property_id", "city", "checkin", "checkout"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "record_booking",
            "description": (
                "記錄使用者已經訂了哪一間、訂在多少錢、免費取消到哪天。"
                "有了這筆資料，之後價格跌破時系統才會通知「可改訂省 X 元」——"
                "這是住宿功能最值錢的一件事。使用者說「我訂了」就呼叫。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "stay_track_id": {"type": "string", "description": "track_stay 回傳的 id；不知道就先 list_stays"},
                    "booked_price": {"type": "number", "description": "每晚訂到的價格"},
                    "currency": {"type": "string", "description": "幣別，預設 TWD"},
                    "free_cancel_until": {"type": "string", "description": "免費取消截止日 YYYY-MM-DD"},
                    "platform": {"type": "string", "description": "訂房平台，如 Booking.com、Agoda"}
                },
                "required": ["stay_track_id", "booked_price"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_stays",
            "description": "列出目前的住宿追蹤，含最新每晚價、建議動作與免費取消期限。",
            "parameters": {
                "type": "object",
                "properties": {
                    "flight_id": {"type": "string", "description": "只列綁在這個機票追蹤上的住宿"}
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "trip_cost",
            "description": (
                "一趟行程的總成本：機票（按人）＋住宿（按房×晚）。"
                "使用者問「這趟總共多少」「加住宿要多少」時用這個。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "flight_id": {"type": "string", "description": "已追蹤的機票 id"},
                    "adults": {"type": "integer", "description": "幾個人，預設用設定值"}
                },
                "required": ["flight_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_itineraries",
            "description": (
                "列出使用者的旅程與 trip_id。使用者說『我的大阪行程』『下個月那趟』"
                "但沒有給 trip_id 時先呼叫；不要猜 trip_id。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "include_past": {"type": "boolean", "description": "是否包含已結束的旅程"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_itinerary",
            "description": (
                "讀一趟目前的逐日行程、景點 item_id、順序、時間與警告。"
                "修改行程前一定先呼叫，不能憑對話記憶猜景點或 item_id。"
            ),
            "parameters": {
                "type": "object",
                "properties": {"trip_id": {"type": "string"}},
                "required": ["trip_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "edit_itinerary_item",
            "description": (
                "修改、移動或刪除行程裡的一個既有景點。position 從 1 開始。"
                "只在使用者明確要求修改時呼叫；先用 get_itinerary 取得 item_id。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "trip_id": {"type": "string"},
                    "action": {"type": "string", "enum": ["update", "move", "delete"]},
                    "item_id": {"type": "integer"},
                    "item_name": {"type": "string", "description": "沒有 item_id 時才用名稱"},
                    "target_day": {"type": "integer", "description": "要移到第幾天"},
                    "position": {"type": "integer", "description": "該天第幾站，從 1 開始"},
                    "name": {"type": "string", "description": "新的名稱"},
                    "kind": {"type": "string", "enum": ["sight", "food", "shop", "activity", "rest", "transport", "stay"]},
                    "dwell_min": {"type": "integer", "description": "停留分鐘"},
                    "note": {"type": "string"},
                    "locked": {"type": "boolean", "description": "重排時是否保留這一站"},
                },
                "required": ["trip_id", "action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_itinerary_day",
            "description": "修改某一天可用時間、步調或備註，完成後會照原順序重算時間。",
            "parameters": {
                "type": "object",
                "properties": {
                    "trip_id": {"type": "string"},
                    "day_index": {"type": "integer"},
                    "window_start": {"type": "string", "description": "HH:MM"},
                    "window_end": {"type": "string", "description": "HH:MM"},
                    "pace": {"type": "string", "enum": ["relaxed", "normal", "packed"]},
                    "note": {"type": "string"},
                },
                "required": ["trip_id", "day_index"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_itinerary_place",
            "description": (
                "把使用者明確指名的地點加到某一天。會查 Google 驗證地點、座標與營業時間；"
                "找不到原名時不會拿別家代替。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "trip_id": {"type": "string"},
                    "place_name": {"type": "string"},
                    "day_index": {"type": "integer"},
                    "kind": {"type": "string", "enum": ["sight", "food", "shop", "activity", "rest", "transport", "stay"]},
                    "dwell_min": {"type": "integer"},
                },
                "required": ["trip_id", "place_name", "day_index"],
            },
        },
    },
    # ---------- 全功能端到端工具（提案 / 假期 / 旅程 / 訂位 / 排行程 / 找餐廳 / 記帳 / 清單 / 匯率） ----------
    {
        "type": "function",
        "function": {
            "name": "get_deal_opportunities",
            "description": (
                "查詢目前系統觀測到的便宜機票提案、今日機會與急迫提醒（降價通知、住宿取消期限）。"
                "使用者問「最近有什麼便宜機票」「這週推薦去哪」「有什麼降價機會」時優先呼叫這個，"
                "不用浪費時間逐一跑即時搜尋。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "country": {"type": "string", "description": "篩選國家名（如 日本、韓國、泰國、越南）；省略＝全部"},
                    "max_price_twd": {"type": "number", "description": "機票上限 TWD（選填）"},
                    "limit": {"type": "integer", "description": "最多回幾筆提案，預設 6"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "optimize_leave_trip",
            "description": (
                "結合台灣國定連假與觀測機票價，幫使用者找出「請最少假、玩最多天又划算」的出發日期組合。"
                "適合「十月請兩天假去日本哪幾天最划算」「請三天假最長能玩幾天」這類需求。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "origin": {"type": "string", "description": "出發機場代碼，預設 TPE"},
                    "destination": {"type": "string", "description": "目的地機場代碼（如 KIX、NRT）；省略＝自動挑便宜目的地"},
                    "from_date": {"type": "string", "description": "區間起 YYYY-MM-DD"},
                    "to_date": {"type": "string", "description": "區間迄 YYYY-MM-DD"},
                    "nights_min": {"type": "integer", "description": "最少幾晚，預設 3"},
                    "nights_max": {"type": "integer", "description": "最多幾晚，預設 6"},
                    "max_leave": {"type": "integer", "description": "最多請幾天假，預設 3"},
                },
                "required": ["from_date", "to_date"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_trip",
            "description": (
                "建立一趟新旅程。使用者說「我訂好機票了幫我開旅程」「幫我建一趟 10/10-10/14 台北去大阪 2 人的行程」"
                "時呼叫。如果使用者已經買票，直接把 status 設為 booked 並填上 booked_flight_twd／airline／pnr。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "destination": {"type": "string", "description": "目的地 IATA 機場代碼，如 KIX、NRT、ICN（不是代碼先用 resolve_airports）"},
                    "depart_date": {"type": "string", "description": "去程日期 YYYY-MM-DD"},
                    "return_date": {"type": "string", "description": "回程日期 YYYY-MM-DD"},
                    "origin": {"type": "string", "description": "出發機場代碼，預設 TPE"},
                    "name": {"type": "string", "description": "旅程名稱，例如「大阪五日美食之旅」"},
                    "adults": {"type": "integer", "description": "同行人數，預設 2"},
                    "rooms": {"type": "integer", "description": "房間數，預設 1"},
                    "status": {"type": "string", "enum": ["planning", "booked"], "description": "已買票就填 booked，規劃中填 planning"},
                    "booked_flight_twd": {"type": "number", "description": "實付機票總價 TWD（選填）"},
                    "airline": {"type": "string", "description": "航空公司名稱或代碼（選填）"},
                    "pnr": {"type": "string", "description": "訂位代號 PNR（選填）"},
                    "trip_type": {
                        "type": "string",
                        "enum": ["roundtrip", "open_jaw", "multi_city"],
                        "description": "行程型態：roundtrip（來回）、open_jaw（不同點進出）或 multi_city（多城市）",
                    },
                    "open_jaw_return_origin": {
                        "type": "string",
                        "description": "不同點進出（Open-Jaw）的回程出發機場 IATA 代碼，如 KIX",
                    },
                    "multi_city": {
                        "type": "array",
                        "description": "多城市分段住宿清單，每段含 city_code、checkin、checkout（YYYY-MM-DD）",
                        "items": {
                            "type": "object",
                            "properties": {
                                "city_code": {"type": "string"},
                                "checkin": {"type": "string"},
                                "checkout": {"type": "string"},
                            },
                        },
                    },
                },
                "required": ["destination", "depart_date"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_trip_overview",
            "description": (
                "讀取單一旅程的完整現況：航班訂位、每晚住宿覆蓋與缺口、旅費實花 vs 預估、"
                "行前待辦清單（含 item_id）、歷史氣候與當地活動。問這趟還缺什麼、天氣如何、待辦有哪些都用這個。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "trip_id": {"type": "string", "description": "旅程 ID；若使用者正在看某趟旅程可直接用目前旅程 ID，否則先 list_itineraries"},
                },
                "required": ["trip_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_trip_booking",
            "description": "更新旅程基本資料或航班訂位資訊（標記已訂、補起降時間、航空、PNR、機票實付金額、改名或改人數）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "trip_id": {"type": "string"},
                    "name": {"type": "string"},
                    "status": {"type": "string", "enum": ["planning", "booked"]},
                    "airline": {"type": "string"},
                    "pnr": {"type": "string"},
                    "outbound_dep": {"type": "string", "description": "去程起飛時間 YYYY-MM-DDTHH:MM"},
                    "outbound_arr": {"type": "string", "description": "去程抵達時間 YYYY-MM-DDTHH:MM"},
                    "inbound_dep": {"type": "string", "description": "回程起飛時間 YYYY-MM-DDTHH:MM"},
                    "inbound_arr": {"type": "string", "description": "回程抵達時間 YYYY-MM-DDTHH:MM"},
                    "booked_flight_twd": {"type": "number", "description": "實付機票總金額 TWD"},
                    "adults": {"type": "integer"},
                    "rooms": {"type": "integer"},
                    "notes": {"type": "string"},
                },
                "required": ["trip_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_trip_stay",
            "description": (
                "直接把一間已訂好的飯店登記進旅程的住宿清單（更新每晚覆蓋條與每日起點）。"
                "使用者說「這趟旅程我訂了難波十字飯店 1/29-2/2，共 16,000 元，1/25 前免費取消」時呼叫。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "trip_id": {"type": "string"},
                    "name": {"type": "string", "description": "飯店名稱"},
                    "checkin_date": {"type": "string", "description": "入住日 YYYY-MM-DD"},
                    "checkout_date": {"type": "string", "description": "退房日 YYYY-MM-DD"},
                    "price_twd": {"type": "number", "description": "這段住宿總價 TWD（選填）"},
                    "free_cancel_until": {"type": "string", "description": "免費取消截止日 YYYY-MM-DD（選填）"},
                    "platform": {"type": "string", "description": "訂房平台，如 Agoda、Booking.com"},
                    "confirmation": {"type": "string", "description": "訂房編號"},
                    "address": {"type": "string"},
                    "notes": {"type": "string"},
                },
                "required": ["trip_id", "name", "checkin_date", "checkout_date"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_trip_reservation",
            "description": "在旅程裡登記其他訂位：餐廳訂位、新幹線／機場快線車票、環球影城／門票、租車等。",
            "parameters": {
                "type": "object",
                "properties": {
                    "trip_id": {"type": "string"},
                    "title": {"type": "string", "description": "訂位名稱，如「敘敘苑燒肉 晚餐」「USJ 快速通關」"},
                    "kind": {"type": "string", "enum": ["restaurant", "train", "ticket", "car", "activity", "other"]},
                    "start_at": {"type": "string", "description": "時間 YYYY-MM-DDTHH:MM（選填）"},
                    "location": {"type": "string"},
                    "confirmation": {"type": "string"},
                    "price_twd": {"type": "number"},
                    "notes": {"type": "string"},
                },
                "required": ["trip_id", "title"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "generate_itinerary",
            "description": (
                "為一趟旅程一鍵自動生成完整的每日景點與餐飲行程（會查 Google 驗證景點與開門時間，約需 15–40 秒）。"
                "使用者明確要求「幫我排好整趟行程」「AI 生成每日行程」時呼叫。若旅程已有行程且使用者說要重排才設 overwrite=true。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "trip_id": {"type": "string"},
                    "preferences": {"type": "string", "description": "旅行偏好，例如「美食吃爆、逛街、不要太趕、必去清水寺」"},
                    "pace": {"type": "string", "enum": ["relaxed", "normal", "packed"], "description": "節奏，預設 normal"},
                    "fill_meals": {"type": "boolean", "description": "是否自動填入午晚餐，預設 true"},
                    "overwrite": {"type": "boolean", "description": "是否覆蓋既有未鎖定行程，預設 false"},
                },
                "required": ["trip_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "find_trip_meals",
            "description": (
                "掃描旅程中缺餐的午／晚餐時段，並依照當天鄰近景點推薦真實高評分餐廳（含 Google 評分與日本 Tabelog）。"
                "使用者問「Day 2 晚餐吃什麼」「幫我找這趟的高分餐廳」時用這個。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "trip_id": {"type": "string"},
                    "day_index": {"type": "integer", "description": "只看第幾天（選填）"},
                    "slot": {"type": "string", "enum": ["lunch", "dinner"], "description": "午餐 lunch 或晚餐 dinner（選填）"},
                    "preferences": {"type": "string", "description": "想吃的類型，如 拉麵、燒肉、壽司、居酒屋"},
                    "limit": {"type": "integer", "description": "每個時段回傳幾間候選，預設 3"},
                },
                "required": ["trip_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "pick_trip_meal",
            "description": "把使用者選定的餐廳加入某一天的午餐或晚餐時段並重排當天時間。可傳 find_trip_meals 回傳的 place_id 或直接傳餐廳名稱 query。",
            "parameters": {
                "type": "object",
                "properties": {
                    "trip_id": {"type": "string"},
                    "day_index": {"type": "integer"},
                    "slot": {"type": "string", "enum": ["lunch", "dinner"]},
                    "place_id": {"type": "string", "description": "find_trip_meals 回傳的 place_id（優先）"},
                    "query": {"type": "string", "description": "沒有 place_id 時用餐廳名稱搜尋加入"},
                },
                "required": ["trip_id", "day_index", "slot"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_trip_expense",
            "description": (
                "幫使用者在旅程帳本裡記一筆花費（支援任何外幣如 JPY、KRW、EUR、USD、TWD，系統會自動換算成台幣）。"
                "使用者說「剛吃拉麵 2400 日幣幫我記帳」「買地鐵票 800 円」時立刻呼叫。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "trip_id": {"type": "string"},
                    "title": {"type": "string", "description": "消費品項，如「一蘭拉麵」「機場快線車票」"},
                    "amount": {"type": "number", "description": "原幣金額"},
                    "currency": {"type": "string", "description": "3 碼幣別，預設 TWD；日圓用 JPY、韓元 KRW、歐元 EUR、美金 USD"},
                    "category": {"type": "string", "enum": ["flight", "stay", "food", "transport", "ticket", "shopping", "other"], "description": "分類，吃喝用 food、交通用 transport、門票用 ticket、購物用 shopping"},
                    "spent_on": {"type": "string", "description": "消費日期 YYYY-MM-DD（省略＝今天）"},
                    "paid_by": {"type": "string", "description": "誰先代墊（有同行分帳時填）"},
                    "note": {"type": "string"},
                },
                "required": ["trip_id", "title", "amount"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_trip_budget",
            "description": "查詢旅程的旅費帳本：目前實花總額、依類別統計、出發前預估對比、以及同行分帳結算。",
            "parameters": {
                "type": "object",
                "properties": {
                    "trip_id": {"type": "string"},
                },
                "required": ["trip_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "manage_trip_checklist",
            "description": "管理旅程的行前準備清單：新增待辦（add）、打勾完成（check）、取消勾選（uncheck）、刪除（delete）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "trip_id": {"type": "string"},
                    "action": {"type": "string", "enum": ["add", "check", "uncheck", "delete"]},
                    "label": {"type": "string", "description": "add 時必填待辦名稱；check/uncheck/delete 若沒 item_id 可用關鍵字比對"},
                    "item_id": {"type": "integer", "description": "get_trip_overview 回傳的待辦項目 ID"},
                    "due_date": {"type": "string", "description": "截止日期 YYYY-MM-DD（add 時選填）"},
                    "detail": {"type": "string", "description": "備註（add 時選填）"},
                },
                "required": ["trip_id", "action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_fx_rates",
            "description": "查詢目前追蹤中的外幣匯率、近一年分位數位置（比多少%日子便宜）與換匯時機建議。使用者問「日幣現在便宜嗎」「匯率怎樣」時呼叫。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "convert_currency",
            "description": "即時換算外幣金額（例如十萬日幣等於多少台幣）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "amount": {"type": "number", "description": "金額"},
                    "base": {"type": "string", "description": "來源幣別代碼，如 JPY、KRW、EUR、USD、TWD"},
                    "quote": {"type": "string", "description": "目標幣別代碼，預設 TWD"},
                },
                "required": ["amount", "base"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "track_currency",
            "description": "把一個外幣加入匯率追蹤清單，並可設定目標匯率或預計換匯金額。",
            "parameters": {
                "type": "object",
                "properties": {
                    "base": {"type": "string", "description": "3 碼外幣代碼，如 JPY、KRW、EUR、USD、THB、VND"},
                    "target_rate": {"type": "number", "description": "目標匯率（選填）"},
                    "budget_amount": {"type": "number", "description": "預計要換的外幣金額（選填）"},
                },
                "required": ["base"],
            },
        },
    },
    # ---------- Wave 2 工具（M3 統一註冊，實作由 register_wave2_tools() 綁定） ----------
    {
        "type": "function",
        "function": {
            "name": "anchor_flex_scan",
            "description": "固定出發日或回程日（anchor_date），掃描彈性天數區間（min_days..max_days）的機票票價與住宿 P50 總成本曲線，計算淨省金額並驗證前 3 便宜天數。",
            "parameters": {
                "type": "object",
                "properties": {
                    "origin": {"type": "string", "description": "出發地 IATA 代碼，如 TPE"},
                    "destination": {"type": "string", "description": "目的地 IATA 代碼，如 NRT"},
                    "anchor_date": {"type": "string", "description": "錨定日期 YYYY-MM-DD"},
                    "anchor_side": {"type": "string", "enum": ["depart", "return"], "description": "錨定去程 (depart) 或回程 (return)"},
                    "min_days": {"type": "integer", "description": "最短旅遊天數（1..60）"},
                    "max_days": {"type": "integer", "description": "最長旅遊天數（1..60）"},
                    "include_stay_band": {"type": "boolean", "description": "是否疊加住宿 P50 行情算總淨省金額（預設 true）"},
                },
                "required": ["origin", "destination", "anchor_date", "anchor_side", "min_days", "max_days"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_travel_web",
            "description": "即時搜尋旅遊最新資訊與官方公告（退稅新規、JR/地鐵票價時刻、航空公告、展覽休館或名店訂位規則）。自動優先排序官方觀光局、交通官網與可信指南，回傳摘要與來源網址。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "搜尋關鍵字（建議包含目的地、設施名稱與年份）"},
                    "max_results": {"type": "integer", "description": "最多回傳幾筆結果，預設 5"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "revert_itinerary_version",
            "description": "復原／還原整趟行程或指定某一天到先前封存的版本序號（seq）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "trip_id": {"type": "string"},
                    "target_seq": {"type": "integer", "description": "要還原的版本序號 seq"},
                    "day_index": {"type": "integer", "description": "可選，只還原這一天；不填則還原整趟"},
                },
                "required": ["trip_id", "target_seq"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "optimise_itinerary_day",
            "description": "用地理位置與營業時間最佳化單一天的景點動線順序並重算時間。",
            "parameters": {
                "type": "object",
                "properties": {
                    "trip_id": {"type": "string"},
                    "day_index": {"type": "integer", "description": "第幾天"},
                },
                "required": ["trip_id", "day_index"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "regenerate_itinerary_day",
            "description": "重新生成單一天的行程（保留釘選項目）。confirm=false 會先回傳變更 Diff 與預估 API 費用，使用者確認後再以 confirm=true 執行。",
            "parameters": {
                "type": "object",
                "properties": {
                    "trip_id": {"type": "string"},
                    "day_index": {"type": "integer"},
                    "preferences": {"type": "string", "description": "這天的新偏好或要求"},
                    "confirm": {"type": "boolean", "description": "是否確認執行覆蓋重排，預設 false 先預覽"},
                },
                "required": ["trip_id", "day_index"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_custom_itinerary_item",
            "description": "新增私人／自訂行程項目（如拜訪親友、彈性休息、集合點），不需要 Google Place ID。",
            "parameters": {
                "type": "object",
                "properties": {
                    "trip_id": {"type": "string"},
                    "name": {"type": "string", "description": "項目名稱"},
                    "day_index": {"type": "integer", "description": "安排到第幾天；不填則放入候選池"},
                    "kind": {"type": "string", "enum": ["sight", "food", "shop", "activity", "rest", "transport", "stay"]},
                    "dwell_min": {"type": "integer", "description": "停留分鐘數"},
                    "note": {"type": "string", "description": "備註"},
                },
                "required": ["trip_id", "name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "manage_trip_expense",
            "description": "修改或刪除已經記在旅程帳本裡的花費（更改金額、幣別、分類、備註或刪除）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["update", "delete"]},
                    "expense_id": {"type": "integer", "description": "帳本項目 id"},
                    "title": {"type": "string"},
                    "amount": {"type": "number"},
                    "currency": {"type": "string"},
                    "category": {"type": "string", "enum": ["flight", "stay", "transfer", "transport", "food", "activity", "shopping", "visa", "other"]},
                    "spent_on": {"type": "string", "description": "YYYY-MM-DD"},
                    "paid_by": {"type": "string"},
                    "split": {"type": "array", "items": {"type": "string"}},
                    "note": {"type": "string"},
                    "amount_twd": {"type": "number"},
                },
                "required": ["action", "expense_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "manage_trip_stay",
            "description": "修改或刪除旅程中已登記的一段住宿，改完自動重新同步每天行程起點與行前清單。",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["update", "delete"]},
                    "stay_id": {"type": "integer", "description": "住宿段落 id"},
                    "name": {"type": "string"},
                    "checkin_date": {"type": "string", "description": "YYYY-MM-DD"},
                    "checkout_date": {"type": "string", "description": "YYYY-MM-DD"},
                    "price_twd": {"type": "number"},
                    "free_cancel_until": {"type": "string", "description": "YYYY-MM-DD"},
                    "address": {"type": "string"},
                    "lat": {"type": "number"},
                    "lon": {"type": "number"},
                    "confirmation": {"type": "string"},
                    "platform": {"type": "string"},
                    "notes": {"type": "string"},
                },
                "required": ["action", "stay_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "manage_trip_reservation",
            "description": "修改或刪除旅程中的交通、餐廳、門票等訂位紀錄。",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["update", "delete"]},
                    "reservation_id": {"type": "integer", "description": "訂位 id"},
                    "title": {"type": "string"},
                    "start_at": {"type": "string", "description": "YYYY-MM-DD HH:MM"},
                    "end_at": {"type": "string", "description": "YYYY-MM-DD HH:MM"},
                    "status": {"type": "string", "enum": ["pending", "confirmed", "cancelled"]},
                    "price_twd": {"type": "number"},
                    "kind": {"type": "string", "enum": ["flight", "train", "bus", "ferry", "car", "taxi", "restaurant", "activity", "other"]},
                    "from_name": {"type": "string"},
                    "to_name": {"type": "string"},
                    "location": {"type": "string"},
                    "confirmation": {"type": "string"},
                    "provider": {"type": "string"},
                    "notes": {"type": "string"},
                },
                "required": ["action", "reservation_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "manage_memory",
            "description": "讀取、儲存或刪除三層旅行記憶（長期個人偏好 user_memory、單趟旅程決策 trip_memory、以及過往旅程覆盤經驗）。當使用者說「記住我不吃牛」「我偏愛早去晚回」「這趟不想逛 Outlet」時呼叫。",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["list", "set", "delete"], "description": "動作：list 讀取 / set 寫入或更新 / delete 刪除"},
                    "scope": {"type": "string", "enum": ["user", "trip"], "description": "user＝跨旅程長期偏好；trip＝特定旅程決策"},
                    "key": {"type": "string", "description": "記憶鍵名，如 diet_avoid、preferred_airline、excluded_areas"},
                    "value": {"type": "string", "description": "記憶內容（set 時必填，字串或 JSON）"},
                    "trip_id": {"type": "string", "description": "scope='trip' 時必填的旅程 ID"},
                    "category": {"type": "string", "description": "user_memory 分類，如 preference、diet、flight、stay"},
                },
                "required": ["action", "scope"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "manage_shopping",
            "description": "管理旅程的必買伴手禮與購物清單：列出、新增、勾選已購買、修改或刪除，同時自動計算日本 ¥5,000 免稅湊單、對應行程當日商圈提醒與行李限重。",
            "parameters": {
                "type": "object",
                "properties": {
                    "trip_id": {"type": "string", "description": "旅程 id"},
                    "action": {"type": "string", "enum": ["list", "add", "update", "toggle", "delete"], "description": "操作類型"},
                    "item_id": {"type": "integer", "description": "購物項目 id（update/toggle/delete 時必填）"},
                    "title": {"type": "string", "description": "商品名稱"},
                    "category": {"type": "string", "enum": ["souvenir", "cosmetics", "snack", "apparel", "electronics", "other"]},
                    "area_name": {"type": "string", "description": "商圈或區域名稱，例如 新宿、嵐山、心齋橋"},
                    "store_name": {"type": "string", "description": "店家或百貨名稱，例如 唐吉訶德、松本清"},
                    "recipient": {"type": "string", "description": "送禮對象"},
                    "est_jpy": {"type": "number", "description": "預估日幣金額"},
                    "est_twd": {"type": "number", "description": "預估台幣金額"},
                    "tax_free_eligible": {"type": "boolean", "description": "是否適用日本 ¥5,000 免稅"},
                    "bought": {"type": "boolean", "description": "是否已購買"},
                    "actual_twd": {"type": "number", "description": "實際花費台幣"},
                    "weight_kg": {"type": "number", "description": "預估重量（公斤）"},
                    "notes": {"type": "string", "description": "備註"},
                },
                "required": ["trip_id", "action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "compare_transit_passes",
            "description": "讀取旅程已排好的行程移動段、外縣市一日遊與機場接送，加總單程預估交通費並比對 JR Pass／關西周遊卡等周遊券價格，計算淨省金額與是否回本。",
            "parameters": {
                "type": "object",
                "properties": {
                    "trip_id": {"type": "string", "description": "旅程 ID"},
                },
                "required": ["trip_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "parse_travel_intake",
            "description": "解析電子機票、訂房確認信或收據文字成未寫入的草稿（預設僅預覽，不寫入資料庫）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "trip_id": {"type": "string", "description": "旅程 ID"},
                    "raw_text": {"type": "string", "description": "確認信或收據文字內容"},
                    "commit": {"type": "boolean", "description": "是否直接確認寫入（預設 false）"},
                },
                "required": ["trip_id", "raw_text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "extract_places_from_source",
            "description": "從旅遊部落格、社群貼文網址或文字擷取景點／餐廳，經 Google Places 驗證後加入旅程候選池。",
            "parameters": {
                "type": "object",
                "properties": {
                    "trip_id": {"type": "string", "description": "旅程 ID"},
                    "url_or_text": {"type": "string", "description": "貼文／部落格網址或純文字"},
                    "import_to_candidates": {"type": "boolean", "description": "是否直接匯入候選池（預設 true）"},
                },
                "required": ["trip_id", "url_or_text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_flight_status",
            "description": "查詢指定航班編號與日期的即時起降狀態、延誤分鐘數、航廈與登機門；若延誤 >=90 分鐘會重算 Day 1 抵達時間窗預覽。",
            "parameters": {
                "type": "object",
                "properties": {
                    "flight_number": {"type": "string", "description": "航班代號，如 CI156、BR132"},
                    "flight_date": {"type": "string", "description": "航班日期 YYYY-MM-DD"},
                    "trip_id": {"type": "string", "description": "關聯旅程 ID（選填，用來重算 Day 1 時間窗）"},
                },
                "required": ["flight_number", "flight_date"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_guardian_suggestions",
            "description": "檢查這趟旅程未來 16 天是否有強降雨預報（建議雨天備案）或可免費取消的住宿降價 >=15%（建議重訂省錢）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "trip_id": {"type": "string", "description": "旅程 ID"},
                },
                "required": ["trip_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_trip_share",
            "description": "建立唯讀的旅伴行程分享連結（自動隱藏訂位代號、確認碼與花費帳本，並支援旅伴投票留言）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "trip_id": {"type": "string", "description": "旅程 ID"},
                    "title": {"type": "string", "description": "分享頁標題（選填）"},
                    "ttl_days": {"type": "integer", "description": "有效天數，預設 14 天"},
                },
                "required": ["trip_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "generate_trip_retrospective",
            "description": "彙整行程、造訪景點／餐廳與花費分帳，生成並儲存旅程結束後的回憶日誌與花費覆盤報告（Markdown + HTML）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "trip_id": {"type": "string", "description": "旅程 ID"},
                    "rating": {"type": "integer", "description": "整體評分 1–5（選填）"},
                    "notes": {"type": "string", "description": "旅程心得備註（選填）"},
                },
                "required": ["trip_id"],
            },
        },
    },
]

# 動作膠囊（前端顯示用）的中文標籤
ACTION_LABELS: dict[str, Callable[[dict], str]] = {
    "resolve_holiday": lambda a: f"📅 查「{a.get('name', '')}」{a.get('year', '')}",
    "resolve_airports": lambda a: f"🗺️ 解析「{a.get('query', '')}」",
    "search_flights": lambda a: "🔍 查價 {}→{} {}{}".format(
        a.get("origin", "?"), a.get("destination", "?"), a.get("date", ""),
        f" ↩ {a['return_date']}" if a.get("return_date") else ""),
    "search_cheapest_dates": lambda a: "📅 找便宜日期 {}→{} {}~{}".format(
        a.get("origin", "?"), a.get("destination", "?"),
        a.get("from_date", ""), a.get("to_date", "")),
    # 轉機條件寫進膠囊：使用者說了「只要直飛」，要看得到它真的被套用。
    "track_flight": lambda a: "📌 追蹤 {}→{} {}{}".format(
        a.get("origin", "?"), a.get("destination", "?"), a.get("date", ""),
        {"NON_STOP": "・直飛", "ONE_STOP": "・最多一轉"}.get(a.get("stops"), "")),
    "list_tracked": lambda a: "📋 讀取追蹤清單",
    "untrack_flight": lambda a: f"🗑️ 移除 {a.get('flight_id', '')}",
    "list_boards": lambda a: "🗂️ 讀取版面",
    "get_price_history": lambda a: f"📈 價格歷史 {a.get('flight_id', '')}",
    "search_stays": lambda a: "🏨 找住宿 {} {}~{}".format(
        a.get("city", "?"), a.get("checkin", ""), a.get("checkout", "")),
    "search_stay_by_name": lambda a: "🏨 查指定旅館 {} {}~{}".format(
        a.get("query", "?"), a.get("checkin", ""), a.get("checkout", "")),
    "recommend_stays_for_itinerary": lambda a: "依行程分析住宿 {}".format(
        a.get("trip_id", "")),
    "track_stay": lambda a: f"📌 追蹤住宿 {a.get('property_id', '')}",
    "record_booking": lambda a: "🧾 記錄訂房 NT${:,.0f}".format(a.get("booked_price") or 0),
    "list_stays": lambda a: "🏨 讀取住宿追蹤",
    "trip_cost": lambda a: f"🧮 總成本 {a.get('flight_id', '')}",
    "list_itineraries": lambda a: "讀取旅程清單",
    "get_itinerary": lambda a: f"讀取行程 {a.get('trip_id', '')}",
    "edit_itinerary_item": lambda a: "修改行程：{}".format(
        a.get("item_name") or f"項目 {a.get('item_id', '')}"),
    "update_itinerary_day": lambda a: f"修改 Day {a.get('day_index', '')}",
    "add_itinerary_place": lambda a: f"加入 {a.get('place_name', '')}",
    "get_deal_opportunities": lambda a: f"掃描本週好價提案{('・' + a['country']) if a.get('country') else ''}",
    "optimize_leave_trip": lambda a: f"試算請假區間 {a.get('from_date', '')}~{a.get('to_date', '')}",
    "create_trip": lambda a: f"建立旅程 {a.get('name') or a.get('destination', '')}",
    "get_trip_overview": lambda a: f"讀取旅程現況",
    "update_trip_booking": lambda a: f"更新航班與訂位",
    "add_trip_stay": lambda a: f"登記住宿 {a.get('name', '')}",
    "add_trip_reservation": lambda a: f"登記訂位 {a.get('title', '')}",
    "generate_itinerary": lambda a: f"AI 生成每日行程",
    "find_trip_meals": lambda a: f"搜尋高分餐廳{(' Day ' + str(a['day_index'])) if a.get('day_index') else ''}",
    "pick_trip_meal": lambda a: f"排入 Day {a.get('day_index', '')} {'午餐' if a.get('slot') == 'lunch' else '晚餐'}",
    "add_trip_expense": lambda a: f"記帳 {a.get('title', '')} {a.get('currency') or 'TWD'} {a.get('amount', '')}",
    "get_trip_budget": lambda a: "讀取旅費與分帳",
    "manage_trip_checklist": lambda a: f"更新待辦：{a.get('label') or a.get('action', '')}",
    "list_fx_rates": lambda a: "查詢追蹤匯率",
    "convert_currency": lambda a: f"換算 {a.get('amount', '')} {a.get('base', '')}",
    "track_currency": lambda a: f"追蹤匯率 {a.get('base', '')}",
    "anchor_flex_scan": lambda _a: "彈性天數票價掃描",
    "search_travel_web": lambda a: f"🌐 查證「{str(a.get('query', ''))[:24]}」",
    "revert_itinerary_version": lambda _a: "復原行程版本",
    "optimise_itinerary_day": lambda _a: "最佳化單日順序",
    "regenerate_itinerary_day": lambda _a: "重排單日行程",
    "add_custom_itinerary_item": lambda _a: "新增自訂行程點",
    "manage_trip_expense": lambda _a: "編修花費帳本",
    "manage_trip_stay": lambda _a: "編修旅程住宿",
    "manage_trip_reservation": lambda _a: "編修旅程訂位",
    "manage_memory": lambda a: {
        "list": f"🧠 讀取{('旅程' if a.get('scope') == 'trip' else '個人')}記憶",
        "set": f"🧠 記住：{a.get('key', '')}",
        "delete": f"🧠 遺忘：{a.get('key', '')}",
    }.get(a.get("action", ""), "🧠 管理記憶"),
    "manage_shopping": lambda _a: "管理購物清單",
    "compare_transit_passes": lambda a: f"試算交通周遊券 {a.get('trip_id', '')}",
    "parse_travel_intake": lambda _a: "🧾 解析收據／確認信草稿",
    "extract_places_from_source": lambda _a: "🔗 擷取貼文景點進候選池",
    "get_flight_status": lambda a: f"✈️ 查詢航班動態 {a.get('flight_number', '')}",
    "get_guardian_suggestions": lambda _a: "🛡️ 檢查出遊護航建議",
    "create_trip_share": lambda _a: "🔗 建立旅伴分享連結",
    "generate_trip_retrospective": lambda _a: "📓 生成回憶日誌與覆盤報告",
}

MUTATING_TOOLS: set[str] = {
    "track_flight", "untrack_flight", "track_stay", "record_booking",
    "edit_itinerary_item", "update_itinerary_day", "add_itinerary_place",
    "create_trip", "update_trip_booking", "add_trip_stay", "add_trip_reservation",
    "generate_itinerary", "pick_trip_meal", "add_trip_expense",
    "manage_trip_checklist", "track_currency",
    "revert_itinerary_version", "optimise_itinerary_day", "regenerate_itinerary_day",
    "add_custom_itinerary_item", "manage_trip_expense", "manage_trip_stay",
    "manage_trip_reservation", "manage_memory", "manage_shopping",
    "extract_places_from_source", "create_trip_share", "generate_trip_retrospective",
}

TOOL_IMPLS: dict[str, Callable] = {}

WAVE2_MODULES: tuple[str, ...] = (
    "watches",
    "web_enrich",
    "itinerary_chat",
    "trip_expenses",
    "trip_bookings",
    "memory",
    "trip_shopping",
    "transit_passes",
    "intake",
    "flight_status",
    "guardian",
    "trip_share",
    "trip_retro",
    "travel_research",
)

READ_ONLY_TOOLS: set[str] = {
    (t.get("function") or {}).get("name", "")
    for t in TOOL_SCHEMAS
    if (t.get("function") or {}).get("name", "") not in MUTATING_TOOLS
}


def read_only_tools() -> set[str]:
    """Return the set of registered read-only (non-mutating) tool names."""
    return {
        (t.get("function") or {}).get("name", "")
        for t in TOOL_SCHEMAS
        if (t.get("function") or {}).get("name", "")
        and (t.get("function") or {}).get("name", "") not in MUTATING_TOOLS
    }


def is_read_only(name: str) -> bool:
    """True when `name` is a known native read-only tool."""
    return name in read_only_tools()


def register_tool(
    schema: dict,
    impl: Callable | None,
    label: Callable[[dict], str] | str | None = None,
    *,
    mutating: bool = False,
) -> str:
    """Register or update one tool across schemas, impls, labels, and mutating sets."""
    fn = schema.get("function") or {}
    name = fn["name"]
    for idx, existing in enumerate(TOOL_SCHEMAS):
        if (existing.get("function") or {}).get("name") == name:
            TOOL_SCHEMAS[idx] = schema
            break
    else:
        TOOL_SCHEMAS.append(schema)

    if impl is not None:
        TOOL_IMPLS[name] = impl

    if label is not None:
        ACTION_LABELS[name] = label if callable(label) else (lambda _a, _l=str(label): _l)
    elif name not in ACTION_LABELS:
        ACTION_LABELS[name] = lambda _a, _n=name: _n

    if mutating:
        MUTATING_TOOLS.add(name)
        READ_ONLY_TOOLS.discard(name)
    else:
        MUTATING_TOOLS.discard(name)
        READ_ONLY_TOOLS.add(name)
    return name


def register_impls(impls: dict[str, Callable]) -> None:
    """Bulk-register tool implementations without duplicating schemas."""
    TOOL_IMPLS.update(impls)


def register_wave2_tools() -> list[str]:
    """Lazily import all Wave 2 modules and register their `TOOL_SPECS`."""
    import importlib

    registered: list[str] = []
    for mod_name in WAVE2_MODULES:
        if __package__:
            mod = importlib.import_module(f".{mod_name}", package=__package__)
        else:
            mod = importlib.import_module(mod_name)
        for spec in getattr(mod, "TOOL_SPECS", ()):
            name = register_tool(
                spec["schema"],
                spec["impl"],
                spec.get("label"),
                mutating=bool(spec.get("mutating", False)),
            )
            registered.append(name)
    return registered


def ensure_populated() -> dict[str, Callable]:
    """Ensure `TOOL_IMPLS` contains all 55 baseline + Wave 2 schemas."""
    schema_names = {(t.get("function") or {}).get("name") for t in TOOL_SCHEMAS}
    if not schema_names.issubset(TOOL_IMPLS.keys()):
        try:
            from . import api as _api  # noqa: F401
        except ImportError:
            import api as _api  # noqa: F401
        if not schema_names.issubset(TOOL_IMPLS.keys()):
            register_wave2_tools()
    return TOOL_IMPLS
