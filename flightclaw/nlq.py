"""把一句話拆成搜尋條件：「幫我找十月請一天假、五天內、兩萬五以下、從台北直飛的地方」。

刻意用規則而不是 LLM，理由有三個，而且都是產品層面的：

  1. **要能解釋**。這個結果會直接變成一組篩選條件送去跑，所以使用者必須看得懂
     它把哪一段字解讀成了什麼。規則解析器可以逐項回報 `matched`（我是從「十月」
     這三個字看出來的），LLM 不行 —— 而看不懂的話，使用者就只能盲目相信。
  2. **要免費且即時**。這是一個輸入框的即時回饋，不是一次對話。每打一次字就
     呼叫一次 API，成本與延遲都不合理。
  3. **失敗要安全**。看不懂的部分就留白讓使用者自己填，不會像 LLM 一樣「補」
     一個看起來合理的日期出來。

所以這裡的正確行為不是「盡量猜到最多欄位」，而是**只回報有把握的**。
`understood` 列出解析到的，`unclear` 列出看到但不確定的原文片段，UI 兩邊都要顯示。

AI 助理（agent.py）仍然存在，而且更適合模糊的對話。這個模組服務的是另一種
使用者：他知道自己要什麼，只是不想填七個欄位。
"""

from __future__ import annotations

import re
from datetime import date, timedelta

try:
    from . import airports, cities, destinations, holidays, settings
except ImportError:  # loaded via sys.path, which is how every entry point runs
    import airports
    import cities
    import destinations
    import holidays
    import settings

_CN_DIGIT = {"零": 0, "〇": 0, "一": 1, "二": 2, "兩": 2, "三": 3, "四": 4, "五": 5,
             "六": 6, "七": 7, "八": 8, "九": 9}


def _cn_number(text: str) -> int | None:
    """中文數字 → 整數。處理「十」「十五」「二十」「兩萬五」這幾種常見寫法。"""
    text = text.strip()
    if not text:
        return None
    if text.isdigit():
        return int(text)

    total, section, number = 0, 0, 0
    units = {"十": 10, "百": 100, "千": 1000}
    for char in text:
        if char in _CN_DIGIT:
            number = _CN_DIGIT[char]
        elif char in units:
            section += (number or 1) * units[char]
            number = 0
        elif char == "萬":
            total += (section + number) * 10000
            section = number = 0
        else:
            return None
    return total + section + number or None


def _number(raw: str) -> int | None:
    raw = raw.strip()
    if not raw:
        return None
    if re.fullmatch(r"\d+", raw):
        return int(raw)
    return _cn_number(raw)


_NUM = r"[0-9零〇一二兩三四五六七八九十百千]+"


class Parse:
    def __init__(self, text: str):
        self.text = text or ""
        self.spec: dict = {}
        self.understood: list[dict] = []
        self.unclear: list[str] = []

    def note(self, field: str, value, matched: str, label: str):
        self.spec[field] = value
        self.understood.append({"field": field, "value": value,
                                "matched": matched, "label": label})


def _parse_budget(text: str, out: Parse):
    """預算。「兩萬五」「25000」「2.5萬」「NT$25,000 以下」都要吃得下。"""
    patterns = [
        (r"(?:預算|不超過|以內|以下|最多)?\s*(?:NT\$?|台幣)?\s*([0-9][0-9,]*)\s*(?:元|塊)?\s*(?:以下|以內|之內|內)", 1),
        (r"([0-9]+(?:\.[0-9]+)?)\s*萬(?:元)?", 10000),
        (r"(" + _NUM + r")\s*萬(?:元)?", 10000),
        (r"預算\s*(?:NT\$?|台幣)?\s*([0-9][0-9,]*)", 1),
    ]
    for pattern, scale in patterns:
        match = re.search(pattern, text)
        if not match:
            continue
        raw = match.group(1).replace(",", "")
        if scale == 10000:
            # 「兩萬五」= 25000：萬之後還跟著一個數字時要接上去
            tail = re.match(r"^\s*(" + _NUM + r")(?!\s*(?:天|人|月|日|號))", text[match.end():])
            value = None
            if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", raw):
                value = float(raw) * 10000
            else:
                base = _cn_number(raw)
                value = base * 10000 if base else None
            if value and tail:
                extra = _number(tail.group(1))
                if extra and extra < 10:
                    value += extra * 1000
            if value:
                out.note("budget_twd", int(value), match.group(0).strip(), "預算")
                return
        else:
            value = _number(raw)
            if value and value >= 1000:
                out.note("budget_twd", value, match.group(0).strip(), "預算")
                return


def _parse_leave(text: str, out: Parse):
    match = re.search(r"(?:只)?請\s*(" + _NUM + r")\s*天(?:假|特休)?", text)
    if match:
        value = _number(match.group(1))
        if value is not None:
            out.note("max_leave", value, match.group(0), "最多請假天數")
            return
    if re.search(r"不(?:想|要|用)請假|不請假|零假|不用特休", text):
        out.note("max_leave", 0, "不請假", "最多請假天數")


def _parse_nights(text: str, out: Parse):
    match = re.search(r"(" + _NUM + r")\s*天\s*(" + _NUM + r")\s*夜", text)
    if match:
        nights = _number(match.group(2))
        if nights:
            out.note("nights", nights, match.group(0), "旅行長度")
            return
    match = re.search(r"(" + _NUM + r")\s*(?:天|日)\s*(?:以內|之內|內|左右)", text)
    if match:
        days = _number(match.group(1))
        if days and days <= 30:
            out.note("nights_max", days - 1, match.group(0), "最多幾天")
            return
    # 「玩五天」「五天的行程」——但不能吃掉「請五天假」，所以排除前面帶「請」的
    match = re.search(r"(?<![請假])(" + _NUM + r")\s*(?:天|日)(?!假)", text)
    if match and "請" not in text[max(0, match.start() - 2):match.start()]:
        days = _number(match.group(1))
        if days and 1 < days <= 30:
            out.note("nights", days - 1, match.group(0), "旅行長度")


def _parse_people(text: str, out: Parse):
    match = re.search(r"(" + _NUM + r")\s*(?:個)?(?:大人|成人|人)", text)
    if match:
        value = _number(match.group(1))
        if value and 1 <= value <= 12:
            out.note("adults", value, match.group(0), "人數")
    if re.search(r"帶(?:小孩|小朋友|孩子|寶寶)|親子", text):
        out.note("suits_family", True, "帶小孩", "同行對象")
    if re.search(r"帶(?:長輩|爸媽|父母|老人家|阿公|阿嬤)", text):
        out.note("suits_senior", True, "帶長輩", "同行對象")


def _parse_stops(text: str, out: Parse):
    if re.search(r"直飛|不(?:要|想|能)轉機|免轉機", text):
        out.note("nonstop_only", True, "直飛", "轉機條件")
    elif re.search(r"可以轉機|轉機也(?:可以|行)", text):
        out.note("nonstop_only", False, "可以轉機", "轉機條件")
    match = re.search(r"(" + _NUM + r")\s*小?時(?:以內|之內|內)", text)
    if match:
        hours = _number(match.group(1))
        if hours and 1 <= hours <= 24:
            out.note("max_hours", hours, match.group(0), "最長飛行時間")


def _parse_origin(text: str, out: Parse):
    match = re.search(r"(?:從|由)\s*([一-鿿A-Z]{2,6})\s*(?:出發|飛|走)?", text)
    if match:
        found = _resolve_place(match.group(1))
        if found:
            out.note("origin", found["code"], match.group(0).strip(), "出發地")
            return
    match = re.search(r"([一-鿿A-Z]{2,6})\s*出發", text)
    if match:
        found = _resolve_place(match.group(1))
        if found:
            out.note("origin", found["code"], match.group(0).strip(), "出發地")


_BUSIEST: dict[str, str] | None = None


def _busiest_airport(city_code: str) -> str | None:
    """一個城市有好幾個機場時，選使用者實際在飛的那一個。

    「東京」可以是 NRT 或 HND，「大阪」可以是 KIX 或 ITM，而 ITM 是國內線機場
    —— 從台北出發的人講「大阪」永遠不是指 ITM。與其寫一張主要機場對照表（會
    過期、也永遠有例外），不如問資料：這個城市的哪個機場被掃到最多次。那就是
    這個使用者真的在飛的機場。
    """
    global _BUSIEST
    if _BUSIEST is None:
        try:
            from .database import TrackedFlight, get_session
        except ImportError:
            from database import TrackedFlight, get_session
        from sqlalchemy import func

        counts: dict[str, int] = {}
        try:
            with get_session() as session:
                rows = (session.query(TrackedFlight.destination,
                                      func.count(TrackedFlight.id))
                        .group_by(TrackedFlight.destination).all())
            counts = {code: n for code, n in rows}
        except Exception:
            counts = {}
        table: dict[str, str] = {}
        for code in counts:
            city = cities.for_airport(code)
            if not city:
                continue
            if city not in table or counts[code] > counts.get(table[city], 0):
                table[city] = code
        _BUSIEST = table
    return _BUSIEST.get(city_code)


def _resolve_place(name: str) -> dict | None:
    name = name.strip()
    if not name:
        return None
    if re.fullmatch(r"[A-Z]{3}", name) and airports.exists(name):
        return {"code": name, "label": airports.label(name)}
    city_hits = cities.search(name, limit=1)
    if city_hits:
        city_code = city_hits[0]["code"]
        city_airports = cities.airports_of(city_code) or []
        # A fresh install has no tracked-flight history, so `_busiest_airport`
        # cannot help yet. Prefer an airport included in the international
        # scan set before falling back to CSV order; for Osaka this selects
        # KIX instead of the domestic-only ITM.
        scan_airports = set(airports.codes(scan_default=True))
        default_airport = next((item for item in city_airports if item in scan_airports), None)
        code = _busiest_airport(city_code) or default_airport or (city_airports or [None])[0]
        if code:
            return {"code": code, "label": airports.label(code)}
    hits = airports.search(name, limit=1)
    if hits:
        return {"code": hits[0]["code"], "label": hits[0].get("label") or hits[0]["code"]}
    return None


_VIBES = {
    "snow": ["看雪", "賞雪", "滑雪", "雪景", "粉雪"],
    "sakura": ["賞櫻", "看櫻花", "櫻花"],
    "foliage": ["賞楓", "看楓葉", "楓葉", "紅葉"],
    "aurora": ["極光"],
    "beach": ["海邊", "海島", "沙灘", "度假島", "看海"],
    "food": ["美食", "吃的", "吃美食", "覓食"],
    "onsen": ["溫泉", "泡湯"],
    "shopping": ["購物", "血拼", "逛街"],
    "history": ["古蹟", "歷史", "老城"],
    "nature": ["大自然", "山", "健行", "看風景"],
    "theme_park": ["樂園", "迪士尼", "環球影城"],
    "diving": ["潛水", "浮潛"],
    "wildlife": ["動物", "野生動物", "safari"],
    "city": ["逛城市", "都會"],
    "island": ["離島", "島嶼"],
    "desert": ["沙漠"],
}

# 「避寒」「避暑」不是標籤，是氣溫條件 —— 分開處理才不會把它塞進 tags 裡。
_TEMP_WORDS = {
    "避寒": {"min_temp": 18, "label": "想去暖和的地方"},
    "怕冷": {"min_temp": 18, "label": "想去暖和的地方"},
    "溫暖": {"min_temp": 18, "label": "想去暖和的地方"},
    "避暑": {"max_temp": 26, "label": "想去涼快的地方"},
    "涼快": {"max_temp": 26, "label": "想去涼快的地方"},
}


def _parse_vibes(text: str, out: Parse):
    found = []
    for tag, words in _VIBES.items():
        for word in words:
            if word in text:
                found.append(tag)
                out.understood.append({"field": "want_tags", "value": tag,
                                       "matched": word,
                                       "label": destinations.TAG_LABEL.get(tag, tag)})
                break
    if found:
        out.spec["want_tags"] = found
    for word, rule in _TEMP_WORDS.items():
        if word in text:
            out.spec.update({k: v for k, v in rule.items() if k != "label"})
            out.understood.append({"field": "temperature", "value": rule["label"],
                                   "matched": word, "label": "氣溫偏好"})
            break
    if re.search(r"不要下雨|少雨|不想淋雨|天氣要好", text):
        out.note("avoid_rain_pct", 30, "天氣", "降雨上限")


def _parse_dates(text: str, out: Parse, today: date):
    """日期。順序是「越具體的越先試」，因為「十月的過年」不存在，但兩個都會 match。"""
    # 1. 明確的年月日區間
    match = re.search(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})\s*(?:到|至|~|-)\s*(\d{4})[-/](\d{1,2})[-/](\d{1,2})", text)
    if match:
        try:
            start = date(*(int(g) for g in match.groups()[:3]))
            end = date(*(int(g) for g in match.groups()[3:]))
            out.note("from_date", start.isoformat(), match.group(0), "開始日期")
            out.note("to_date", end.isoformat(), match.group(0), "結束日期")
            return
        except ValueError:
            pass

    # 2. 國定假日名稱
    for name in sorted(holidays.known_names(), key=len, reverse=True):
        if name not in text:
            continue
        for year in (today.year, today.year + 1):
            entry = holidays.resolve(name, year)
            if not entry.get("found"):
                continue
            if date.fromisoformat(entry["range_end"]) < today:
                continue
            start = date.fromisoformat(entry["range_start"]) - timedelta(days=3)
            end = date.fromisoformat(entry["range_end"]) + timedelta(days=3)
            out.note("from_date", max(start, today).isoformat(), name, "開始日期")
            out.note("to_date", end.isoformat(), name, "結束日期")
            out.note("holiday", entry["name"], name, "鎖定連假")
            return
        out.unclear.append(f"「{name}」那一年的官方行事曆還沒公布，日期要自己填")
        return

    # 3. 月份（「十月」「10月」「明年三月」）
    match = re.search(r"(明年|今年)?\s*(" + _NUM + r"|\d{1,2})\s*月(?:(初|中|底|下旬|上旬|中旬))?", text)
    if match:
        month = _number(match.group(2))
        if month and 1 <= month <= 12:
            year = today.year
            if match.group(1) == "明年":
                year += 1
            elif month < today.month:
                year += 1
            part = match.group(3)
            start, end = _month_span(year, month, part)
            out.note("from_date", max(start, today).isoformat(), match.group(0), "開始日期")
            out.note("to_date", end.isoformat(), match.group(0), "結束日期")
            return

    # 4. 相對詞
    for word, (offset, span) in {"這個月": (0, 30), "下個月": (30, 30),
                                 "下下個月": (60, 30), "最近": (0, 45),
                                 "三個月內": (0, 90), "半年內": (0, 180),
                                 "今年": (0, 300), "明年": (180, 365)}.items():
        if word in text:
            start = today + timedelta(days=offset)
            out.note("from_date", start.isoformat(), word, "開始日期")
            out.note("to_date", (start + timedelta(days=span)).isoformat(), word, "結束日期")
            return

    if re.search(r"週末|周末|快閃", text):
        out.note("from_date", today.isoformat(), "週末", "開始日期")
        out.note("to_date", (today + timedelta(days=60)).isoformat(), "週末", "結束日期")
        out.note("nights_max", 2, "週末", "最多幾天")


def _month_span(year: int, month: int, part: str | None) -> tuple[date, date]:
    first = date(year, month, 1)
    next_month = date(year + (month == 12), month % 12 + 1, 1)
    last = next_month - timedelta(days=1)
    if part in ("初", "上旬"):
        return first, first + timedelta(days=12)
    if part in ("中", "中旬"):
        return first + timedelta(days=9), first + timedelta(days=21)
    if part in ("底", "下旬"):
        return last - timedelta(days=12), last
    return first, last


def _parse_destination(text: str, out: Parse):
    """明確講了地方就直接鎖定；沒講就是「不限目的地」，那正是推薦要處理的情況。"""
    match = re.search(r"(?:去|飛|到)\s*([一-鿿A-Z]{2,6})", text)
    if not match:
        return
    word = match.group(1)
    if word.startswith(("哪", "那", "地方", "的地方")):
        return
    # 中文沒有詞界，所以「去日本泡溫泉」抓到的是五個字。由長到短逐一試，
    # 第一個查得到的才算 —— 由短到長會讓「東京」先被「東」擋掉。
    for length in range(len(word), 1, -1):
        piece = word[:length]
        place = _resolve_place(piece)
        if place:
            out.note("destination", place["code"], piece, "目的地")
            return
        if airports.codes(country=piece):
            out.note("countries", [piece], piece, "目的地國家")
            return


def parse(text: str, today: date | None = None) -> dict:
    """一句話 → 條件。回傳 spec、看懂了什麼、以及還缺什麼。"""
    today = today or date.today()
    out = Parse(text)
    if not (text or "").strip():
        return {"text": text, "spec": {}, "understood": [], "unclear": [],
                "missing": ["請先描述你想找什麼"], "confirm": "", "mode": "unknown"}

    _parse_dates(text, out, today)
    _parse_budget(text, out)
    _parse_leave(text, out)
    _parse_nights(text, out)
    _parse_people(text, out)
    _parse_stops(text, out)
    _parse_origin(text, out)
    _parse_destination(text, out)
    _parse_vibes(text, out)

    spec = out.spec
    spec.setdefault("origin", settings.home_origin())
    spec.setdefault("adults", 2)

    # 有沒有講目的地，決定這句話要跑哪一支功能。這是這個模組真正的輸出：
    # 不只是欄位，還有「你其實在問哪一個問題」。
    if spec.get("destination"):
        mode = "leave" if "max_leave" in spec else "route"
    elif "max_leave" in spec and not spec.get("destination"):
        mode = "leave_anywhere"
    else:
        mode = "discover"

    missing = []
    if "from_date" not in spec:
        missing.append("沒說什麼時候去 —— 給個月份或連假名稱")
    if mode == "discover" and "budget_twd" not in spec:
        missing.append("沒說預算 —— 不限也可以，但有預算的推薦會準很多")
    if "nights" not in spec and "nights_max" not in spec:
        missing.append("沒說玩幾天")

    return {
        "text": text,
        "spec": spec,
        "mode": mode,
        "mode_label": {"leave": "找這條航線最值得請假的日期",
                       "leave_anywhere": "找最值得請假的日期與目的地",
                       "route": "查這條航線",
                       "discover": "推薦目的地"}[mode],
        "understood": out.understood,
        "unclear": out.unclear,
        "missing": missing,
        "confirm": _confirm(spec, mode),
    }


def _confirm(spec: dict, mode: str) -> str:
    """一句話覆述，讓使用者按下去之前先確認我沒有誤會他。"""
    parts = []
    if spec.get("from_date") and spec.get("to_date"):
        parts.append(f"{spec['from_date']} 到 {spec['to_date']}")
    if spec.get("origin"):
        parts.append(f"從 {airports.label(spec['origin'])} 出發")
    if spec.get("destination"):
        parts.append(f"去 {airports.label(spec['destination'])}")
    elif spec.get("countries"):
        parts.append("去 " + "、".join(spec["countries"]))
    if spec.get("nights"):
        parts.append(f"玩 {spec['nights'] + 1} 天")
    elif spec.get("nights_max"):
        parts.append(f"最多 {spec['nights_max'] + 1} 天")
    if spec.get("max_leave") is not None:
        parts.append("不請假" if spec["max_leave"] == 0 else f"最多請 {spec['max_leave']} 天假")
    if spec.get("budget_twd"):
        parts.append(f"預算 NT${spec['budget_twd']:,}")
    if spec.get("nonstop_only"):
        parts.append("只要直飛")
    if spec.get("max_hours"):
        parts.append(f"飛行時間 {spec['max_hours']} 小時內")
    if spec.get("want_tags"):
        labels = [destinations.TAG_LABEL.get(t, t) for t in spec["want_tags"]]
        parts.append("想要" + "、".join(labels))
    if spec.get("suits_family"):
        parts.append("帶小孩")
    if spec.get("suits_senior"):
        parts.append("帶長輩")
    if spec.get("min_temp"):
        parts.append("要暖和")
    if spec.get("max_temp"):
        parts.append("要涼快")
    if spec.get("adults"):
        parts.append(f"{spec['adults']} 人")
    return "、".join(parts) + "。" if parts else ""
