"""台灣國定假日／連假對照表。

問題起點：使用者說「幫我追蹤明年國慶」，agent 沒有這張表就只能自己「猜」
10/10 前後放幾天 —— 而台灣從 2025 下半年起取消「調移上班日湊連假」，
補假規則（遇週末補假不補班）是每年由行政院人事行政總處公告的行政決定，
不是固定公式可以算出來。猜錯會直接讓使用者訂錯出發／回程日期，
所以這裡改成查表：資料來自官方新聞稿與行事曆整理（見每個年份的 SOURCE），
不是模型腦補。

只收錄「官方行事曆已公布」的年份。還沒公布的年份，對有固定西曆日期的
假日（國慶日 10/10、元旦 1/1…）仍可以給出基準日期，但連假範圍留空並
如實告知「還沒公布」——比起自己套用去年的模式硬猜一個範圍安全得多。

農曆假日（春節／端午／中秋）每年西曆日期都不同，沒有公式可算，
未公布年份完全無法回答，只能請使用者等官方公告或給明確日期。
"""

from __future__ import annotations

from datetime import date

# ---------- 官方公告資料 ----------
# 每筆：range_start/range_end = 連假範圍（含補假、含自然週末）；
# holiday_date = 假日本身的西曆日期（單一日期時等於 range）；
# source = 資料來源；note = 人工核對備註。

TAIWAN_HOLIDAYS: dict[int, dict[str, dict]] = {
    2026: {
        "元旦": {
            "holiday_date": "2026-01-01", "range_start": "2026-01-01", "range_end": "2026-01-01",
            "source": "行政院人事行政總處 115 年辦公日曆表", "note": "單日，前後無自然連假",
        },
        "農曆春節": {
            "holiday_date": None, "range_start": "2026-02-14", "range_end": "2026-02-22",
            "source": "行政院人事行政總處 115 年辦公日曆表", "note": "9 天，除夕至初五含補假",
        },
        "和平紀念日": {
            "holiday_date": "2026-02-28", "range_start": "2026-02-27", "range_end": "2026-03-01",
            "source": "行政院人事行政總處 115 年辦公日曆表", "note": "228 適逢週六，銜接週末",
        },
        "兒童節清明節": {
            "holiday_date": "2026-04-04", "range_start": "2026-04-03", "range_end": "2026-04-06",
            "source": "行政院人事行政總處 115 年辦公日曆表", "note": None,
        },
        "勞動節": {
            "holiday_date": "2026-05-01", "range_start": "2026-05-01", "range_end": "2026-05-03",
            "source": "行政院人事行政總處 115 年辦公日曆表", "note": "僅適用勞動基準法適用勞工",
        },
        "端午節": {
            "holiday_date": None, "range_start": "2026-06-19", "range_end": "2026-06-21",
            "source": "行政院人事行政總處 115 年辦公日曆表", "note": None,
        },
        "中秋節教師節": {
            "holiday_date": None, "range_start": "2026-09-25", "range_end": "2026-09-28",
            "source": "行政院人事行政總處 115 年辦公日曆表", "note": "中秋與教師節相連",
        },
        "國慶日": {
            "holiday_date": "2026-10-10", "range_start": "2026-10-09", "range_end": "2026-10-11",
            "source": "行政院人事行政總處 115 年辦公日曆表",
            "note": "10/10 適逢週六，補假移至 10/9（五）",
        },
        "光復節": {
            "holiday_date": "2026-10-25", "range_start": "2026-10-24", "range_end": "2026-10-26",
            "source": "行政院人事行政總處 115 年辦公日曆表", "note": "10/25 適逢週日，補假 10/26（一）",
        },
        "行憲紀念日": {
            "holiday_date": "2026-12-25", "range_start": "2026-12-25", "range_end": "2026-12-27",
            "source": "行政院人事行政總處 115 年辦公日曆表", "note": None,
        },
    },
    2027: {
        "開國紀念日": {
            "holiday_date": "2027-01-01", "range_start": "2027-01-01", "range_end": "2027-01-03",
            "source": "行政院人事行政總處 116 年辦公日曆表", "note": "1/1 適逢週五，銜接週末",
        },
        "農曆春節": {
            "holiday_date": None, "range_start": "2027-02-04", "range_end": "2027-02-10",
            "source": "行政院人事行政總處 116 年辦公日曆表", "note": "7 天，除夕 2/5、初一 2/6",
        },
        "和平紀念日": {
            "holiday_date": "2027-02-28", "range_start": "2027-02-27", "range_end": "2027-03-01",
            "source": "行政院人事行政總處 116 年辦公日曆表", "note": "228 適逢週日，補假 3/1（一）",
        },
        "兒童節清明節": {
            "holiday_date": "2027-04-04", "range_start": "2027-04-03", "range_end": "2027-04-06",
            "source": "行政院人事行政總處 116 年辦公日曆表", "note": None,
        },
        "勞動節": {
            "holiday_date": "2027-05-01", "range_start": "2027-04-30", "range_end": "2027-05-02",
            "source": "行政院人事行政總處 116 年辦公日曆表", "note": "僅適用勞動基準法適用勞工",
        },
        "端午節": {
            "holiday_date": "2027-06-09", "range_start": "2027-06-09", "range_end": "2027-06-09",
            "source": "行政院人事行政總處 116 年辦公日曆表", "note": "落在週三前後為工作日，無自然連假",
        },
        "中秋節": {
            "holiday_date": "2027-09-15", "range_start": "2027-09-15", "range_end": "2027-09-15",
            "source": "行政院人事行政總處 116 年辦公日曆表", "note": "落在週三前後為工作日，無自然連假",
        },
        "教師節": {
            "holiday_date": "2027-09-28", "range_start": "2027-09-28", "range_end": "2027-09-28",
            "source": "行政院人事行政總處 116 年辦公日曆表", "note": "落在週二前後為工作日，無自然連假",
        },
        "國慶日": {
            "holiday_date": "2027-10-10", "range_start": "2027-10-09", "range_end": "2027-10-11",
            "source": "行政院人事行政總處 116 年辦公日曆表",
            "note": "10/10 適逢週日，補假移至 10/11（一）",
        },
        "光復節": {
            "holiday_date": "2027-10-25", "range_start": "2027-10-23", "range_end": "2027-10-25",
            "source": "行政院人事行政總處 116 年辦公日曆表", "note": "10/25 適逢週一，自然銜接週末",
        },
        "行憲紀念日": {
            "holiday_date": "2027-12-25", "range_start": "2027-12-24", "range_end": "2027-12-26",
            "source": "行政院人事行政總處 116 年辦公日曆表", "note": "12/25 適逢週六，補假移至 12/24（五）",
        },
    },
}

# 官方公告新聞稿連結（給 _refs，讓使用者可以自己核對）
_SOURCE_URLS = {
    2026: "https://www.dgpa.gov.tw/information?uid=82&pid=12574",
    2027: "https://www.dgpa.gov.tw/information?uid=82&pid=12983",
}

# 每個假日固定的西曆「基準日」（MM-DD）。國定假日裡只有這些不靠農曆，
# 未公布年份也能算出「哪一天」，只是算不出「放幾天」（補假是行政決定）。
_FIXED_MMDD = {
    "元旦": "01-01", "開國紀念日": "01-01",
    "和平紀念日": "02-28",
    "兒童節清明節": "04-04",
    "勞動節": "05-01",
    "教師節": "09-28",
    "國慶日": "10-10",
    "光復節": "10-25",
    "行憲紀念日": "12-25",
}

# 官方公告的分合方式每年不一定一樣：2026 年中秋節與教師節合併公告成一個
# 連假，2027 年拆開各自一天；元旦／開國紀念日則是同一個假日兩種稱呼。
# 直接查表的 key 對不上時，照這張表試試同年度裡實際涵蓋這個假日的項目，
# 不要直接判定「查不到」——那兩個假日的資料其實都在，只是歸在別的名字下。
_ALT_KEYS = {
    "元旦": ["開國紀念日"],
    "開國紀念日": ["元旦"],
    "中秋節": ["中秋節教師節"],
    "教師節": ["中秋節教師節"],
}

# 使用者口語 → 表內 canonical 名稱。同一個假日常有好幾種講法。
ALIASES = {
    "國慶": "國慶日", "雙十": "國慶日", "雙十節": "國慶日", "十月十日": "國慶日",
    "過年": "農曆春節", "春節": "農曆春節", "農曆年": "農曆春節", "春節連假": "農曆春節",
    "228": "和平紀念日", "二二八": "和平紀念日", "和平紀念日連假": "和平紀念日",
    "清明": "兒童節清明節", "清明節": "兒童節清明節", "兒童節": "兒童節清明節", "兒童節連假": "兒童節清明節",
    "勞動節連假": "勞動節", "五一": "勞動節",
    "端午": "端午節", "端午連假": "端午節",
    "中秋": "中秋節", "中秋連假": "中秋節", "中秋節教師節": "中秋節教師節",
    "教師節連假": "教師節",
    "光復節連假": "光復節", "台灣光復節": "光復節", "臺灣光復節": "光復節",
    "行憲紀念日連假": "行憲紀念日", "聖誕連假": "行憲紀念日",
    "元旦連假": "元旦", "新年連假": "元旦",
}


def canonical_name(name: str) -> str | None:
    """使用者輸入 → 表內 key。找不到就回傳 None（呼叫端決定怎麼回應）。"""
    name = (name or "").strip()
    if not name:
        return None
    if name in ALIASES:
        return ALIASES[name]
    # 精確比對每個年份實際用過的 key（開國紀念日/元旦兩個年份用字不同）
    known = set(_FIXED_MMDD) | {"農曆春節", "端午節", "中秋節", "中秋節教師節"}
    if name in known:
        return name
    return None


def known_names() -> list[str]:
    """system prompt 用：列給模型看有哪些假日詞彙認得。"""
    return sorted(set(ALIASES) | set(_FIXED_MMDD) | {"農曆春節", "端午節", "中秋節"})


def all_entries() -> list[dict]:
    """攤平成列表，依連假開始日期排序。主頁「行事曆」分頁用。"""
    out = []
    for year, table in TAIWAN_HOLIDAYS.items():
        for name, entry in table.items():
            start = entry["range_start"]
            end = entry["range_end"]
            days = (date.fromisoformat(end) - date.fromisoformat(start)).days + 1
            out.append({
                "name": name, "year": year,
                "holiday_date": entry["holiday_date"],
                "range_start": start, "range_end": end, "days": days,
                "source": entry["source"], "note": entry["note"],
                "source_url": _SOURCE_URLS.get(year),
            })
    out.sort(key=lambda e: e["range_start"])
    return out


def resolve(name: str, year: int) -> dict:
    """查一個台灣假日在某年的連假範圍。

    回傳一定有 name/year/found 三個 key；found=True 時附
    holiday_date/range_start/range_end/source/note；found=False 時附
    fixed_date（若該假日有固定西曆基準日，即使那年官方行事曆還沒公布，
    至少能算出「哪一天」）和 reason 說明為什麼查不到完整範圍。
    """
    canon = canonical_name(name)
    if canon is None:
        return {
            "found": False, "name": name, "year": year,
            "reason": f"不認得「{name}」這個假日名稱，已知的有：{'、'.join(known_names())}",
        }

    year_table = TAIWAN_HOLIDAYS.get(year, {})
    entry = year_table.get(canon)
    matched_name = canon
    if entry is None:
        for alt in _ALT_KEYS.get(canon, []):
            if alt in year_table:
                entry = year_table[alt]
                matched_name = alt
                break
    if entry is not None:
        return {
            "found": True, "name": matched_name, "year": year,
            "holiday_date": entry["holiday_date"],
            "range_start": entry["range_start"],
            "range_end": entry["range_end"],
            "source": entry["source"],
            "note": entry["note"],
            "_source_url": _SOURCE_URLS.get(year),
        }

    # 官方行事曆還沒公布這個年份：只能給固定西曆基準日（若有）
    mmdd = _FIXED_MMDD.get(canon)
    if mmdd:
        try:
            fixed_date = date(year, int(mmdd[:2]), int(mmdd[3:])).isoformat()
        except ValueError:
            fixed_date = None
        return {
            "found": False, "name": canon, "year": year,
            "fixed_date": fixed_date,
            "reason": (
                f"{year} 年的政府行政機關辦公日曆表官方還沒公布，"
                f"所以不知道會放幾天、有沒有補假。{canon}本身的西曆日期固定是 {mmdd}，"
                "但實際連假範圍要等公告才能確定 —— 台灣從 2025 下半年起改成"
                "「遇週末只補假、不補班」，範圍每年由行政院公告決定，不是固定公式。"
            ),
        }

    return {
        "found": False, "name": canon, "year": year,
        "fixed_date": None,
        "reason": (
            f"{year} 年的官方行事曆還沒公布，而且{canon}是農曆假日，"
            "沒有公式可以推算西曆日期，只能請使用者等官方公告或直接給明確日期。"
        ),
    }
