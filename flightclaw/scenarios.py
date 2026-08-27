"""使用情境模板：把「我要幹嘛」變成一個按鈕，而不是七個欄位。

一張空白的搜尋表單假設使用者已經知道自己要填什麼。多數時候他知道的是情境
——「連假想出去」「帶小孩放暑假」「回家探親」——而那個情境本身就決定了大部分
欄位的值：連假旅行的日期是查表查得到的，週末快閃的長度只有兩種可能，
不限目的地撿便宜根本不該有目的地欄位。

所以模板不是預設值的集合，是**一個問題的形狀**：每一個模板知道自己要跑哪一支
功能（請假最佳化／目的地推薦／單一航線），以及那支功能該用什麼參數。使用者按下
去之後仍然可以改，但他改的是一組已經對的條件，不是一張空表。

連假類的模板刻意在執行時才去查 `holidays`，而不是把日期寫死在這裡 —— 官方
公布新年度日曆之後，同一個按鈕自動指向新的連假，不用改程式。
"""

from __future__ import annotations

from datetime import date, timedelta

try:
    from . import holidays, settings
except ImportError:  # loaded via sys.path, which is how every entry point runs
    import holidays
    import settings


def _next_holidays(today: date, limit: int = 3) -> list[dict]:
    upcoming = [entry for entry in holidays.all_entries()
                if date.fromisoformat(entry["range_end"]) >= today]
    return upcoming[:limit]


def _span(start: date, end: date) -> dict:
    return {"from_date": start.isoformat(), "to_date": end.isoformat()}


def catalogue(today: date | None = None) -> list[dict]:
    """所有模板，附上此刻算出來的實際參數。"""
    today = today or date.today()
    home = settings.home_origin()
    out: list[dict] = []

    # 1. 週末快閃
    out.append({
        "key": "weekend",
        "title": "週末快閃",
        "blurb": "不請假或只請一天，週五晚上飛、週日回來。飛行時間短的地方才划算。",
        "icon": "⚡",
        "mode": "leave_anywhere",
        "params": {
            **_span(today, today + timedelta(days=90)),
            "origin": home, "nights_min": 2, "nights_max": 3,
            "max_leave": 1, "max_hours": 4.5, "depart_after_work": True,
        },
        "why": "週末只有兩天，飛四個半小時以上的地方會有一半時間在飛機上。",
    })

    # 2. 連假旅行（查表，不寫死）
    for entry in _next_holidays(today, 2):
        start = date.fromisoformat(entry["range_start"]) - timedelta(days=4)
        end = date.fromisoformat(entry["range_end"]) + timedelta(days=4)
        days = entry["days"]
        out.append({
            "key": f"holiday-{entry['year']}-{entry['name']}",
            "title": f"{entry['name']}連假",
            "blurb": (f"{entry['range_start']} – {entry['range_end']}，共 {days} 天。"
                      "前後各多看四天，因為錯開一天的票價常常差很多。"),
            "icon": "🎌",
            "mode": "leave",
            "params": {
                **_span(max(start, today), end),
                "origin": home,
                "nights_min": max(days - 1, 2), "nights_max": days + 3,
                "max_leave": 3,
            },
            "source": entry.get("source"),
            "why": "連假期間票價本來就高，最佳解通常是往前或往後挪一兩天。",
        })

    # 3. 賞櫻／賞楓
    out.append({
        "key": "sakura",
        "title": "賞櫻",
        "blurb": "三月下旬到四月上旬，日韓由南往北開。實際日期每年差可達兩週。",
        "icon": "🌸",
        "mode": "discover",
        "params": {
            **_sakura_span(today), "origin": home,
            "nights": 4, "want_tags": ["sakura"], "max_hours": 5,
        },
        "why": "花期是預測不是行程表，所以這裡給的是窗口，出發前要看櫻花前線。",
    })
    out.append({
        "key": "foliage",
        "title": "賞楓",
        "blurb": "十月中到十二月初，北海道最早、京都最晚。",
        "icon": "🍁",
        "mode": "discover",
        "params": {
            **_foliage_span(today), "origin": home,
            "nights": 4, "want_tags": ["foliage"], "max_hours": 5,
        },
        "why": "紅葉見頃比櫻花好抓，但京都那兩週的住宿是全年最緊的。",
    })

    # 4. 寒暑假親子
    out.append({
        "key": "family-summer",
        "title": "暑假親子旅行",
        "blurb": "七八月，找有樂園或親子設施、飛行時間短、移動少的地方。",
        "icon": "👨‍👩‍👧",
        "mode": "discover",
        "params": {
            **_summer_span(today), "origin": home,
            "nights": 5, "suits": ["family"], "max_hours": 5, "adults": 2, "rooms": 1,
        },
        "why": "暑假是全年最貴的檔期之一，所以「飛短一點、住久一點」通常比較划算。",
    })

    # 5. 商務艙低價
    out.append({
        "key": "business",
        "title": "商務艙撿便宜",
        "blurb": "長程線的商務艙偶爾會出現接近經濟艙兩倍的價格，那是值得出手的時候。",
        "icon": "💺",
        "mode": "route",
        "params": {"origin": home, "cabin": "BUSINESS",
                   **_span(today, today + timedelta(days=300))},
        "why": "商務艙價格波動比經濟艙大得多，而且不太受連假影響。",
        "needs": ["destination"],
        "note": "目前的掃描是經濟艙，所以這個模板把艙等與出發地填進「單一航線」，你只要補目的地。",
    })

    # 6. 回家探親
    out.append({
        "key": "visit-family",
        "title": "回家探親",
        "blurb": "日期通常是固定的，重點是這幾天裡哪一天最便宜、以及要不要提早訂。",
        "icon": "🏠",
        "mode": "route",
        "params": {"origin": home, **_span(today, today + timedelta(days=180))},
        "why": "探親的日期彈性低，所以價值不在「換日期」，而在「什麼時候下手」。",
        "needs": ["destination"],
        "note": "只有你知道家在哪，所以這個模板把日期與出發地填好，等你補目的地。",
    })

    # 7. 不限目的地撿便宜
    out.append({
        "key": "anywhere",
        "title": "不限目的地撿便宜",
        "blurb": "只給預算與可用日期，讓資料決定去哪裡。",
        "icon": "🎲",
        "mode": "discover",
        "params": {
            **_span(today, today + timedelta(days=120)), "origin": home,
            "nights": 4, "budget_twd": 15000, "budget_is_total": False,
        },
        "why": "這是唯一一個「先看價格再決定去哪」的入口，其他模板都是先有目的。",
    })
    return out


def _sakura_span(today: date) -> dict:
    year = today.year if today <= date(today.year, 4, 10) else today.year + 1
    return _span(max(date(year, 3, 15), today), date(year, 4, 15))


def _foliage_span(today: date) -> dict:
    year = today.year if today <= date(today.year, 12, 5) else today.year + 1
    return _span(max(date(year, 10, 5), today), date(year, 12, 5))


def _summer_span(today: date) -> dict:
    year = today.year if today <= date(today.year, 8, 20) else today.year + 1
    return _span(max(date(year, 7, 1), today), date(year, 8, 31))


def get(key: str, today: date | None = None) -> dict | None:
    return next((t for t in catalogue(today) if t["key"] == key), None)
