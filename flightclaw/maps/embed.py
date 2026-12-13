"""把一天的行程變成 Google 地圖：一個 iframe，一個「用 Google 地圖打開」的連結。

## 為什麼是 Embed API，不是 Maps JavaScript API

`DESIGN-itinerary.md` 第 9 節寫過不用 Maps JavaScript API 的理由：Dynamic Maps
**按載入次數計費**，而行程分頁會反覆重畫（改一個停留時間就重畫一次），等於每看一次
行程付一次錢。那個理由到現在還是對的。

但「不要 Dynamic Maps」不等於「不要 Google 地圖」。Maps **Embed API 不計費**
（Google 的定價頁把 Embed 列在 no-charge 那一組），而它給的正是這裡要的東西：
真的街廓、真的路線、真的大眾運輸 —— 而且是 Google 自己算的。

所以三層，各自回答不同的問題：

| | 用什麼 | 回答什麼 | 成本 |
|---|---|---|---|
| 螢幕上 | Embed API iframe | 這一天實際怎麼走 | 免費（要一把 key） |
| 沒有 key／列印 | 自繪 SVG（`itinerary-map.js`） | 這一天的形狀與距離感 | 0 |
| 出門當天 | Google 地圖深連結 | 導航 | 0，**連 key 都不用** |

深連結那一層是無條件存在的。第 13 節寫著「不做即時導航，到了當地開 Google Maps
app」—— 一個把整天的點依序帶進 Google 地圖的連結，正是那句話的實作。

## 一個要講出來的落差

Embed 的路線是**瀏覽器打開時 Google 即時算的**，而時間軸上的分鐘數是**規劃當下**
用 Routes API 查的，而且那個連線拿不到大眾運輸（見 client.py 的實測），遠一點的
路段給的是開車時間。所以地圖上的「35 分」跟時間軸上的「28 分」會不一樣，
**而且通常是地圖比較準**。

這件事一定要寫在地圖旁邊。兩個都在畫面上、數字不一樣、沒有人解釋，使用者只會
得出「這個 App 的時間不能信」——而那個結論會連帶把對的那些數字一起丟掉。

## key 的事

`GOOGLE_MAPS_EMBED_KEY`（沒有的話退回 `GOOGLE_MAPS_API_KEY`）。它跟
`COMPOSIO_API_KEY` 是兩把不同的鑰匙：Composio 那把是 OAuth 代理，走的是伺服器；
這把是瀏覽器直接用的，**會出現在 iframe 的網址裡**，所以在 Google Cloud Console
要用 HTTP referrer 限制它（只允許這台機器的網址），並且只開 Maps Embed API。
沒有做限制的 key 被抄走就是別人拿去用你的額度 —— Embed 不計費，但同一把 key
如果也開了別的 API，那些就會計費。
"""

from __future__ import annotations

from urllib.parse import quote

try:
    from .. import settings
except ImportError:  # loaded via sys.path, which is how every entry point runs
    import settings

EMBED_URL = "https://www.google.com/maps/embed/v1/directions"
PLACE_URL = "https://www.google.com/maps/embed/v1/place"
LINK_URL = "https://www.google.com/maps/dir/"
SEARCH_URL = "https://www.google.com/maps/search/"

# 不需要 key 的那一條。`output=embed` 是 Google 地圖的老參數，**這個 App 已經在用**
# —— 住宿詳情頁的那張地圖就是它（`stays.js` 的 `mapEmbed`），而且一直是好的。
#
# 為什麼預設走這條而不是官方 Embed API：官方那條要一把 Cloud key，而在拿到 key
# 之前畫面上是**沒有地圖**的。一個要先去開 Google Cloud 專案才會出現的功能，
# 對使用者來說跟沒做一樣。這條現在就能用，官方那條在有 key 時自動接手。
#
# 代價要講清楚：`output=embed` 沒有寫在官方文件裡，Google 哪天改掉就會壞。
# 但（一）它壞掉的樣子是一張空白地圖，不是整頁壞掉；（二）同一個賭注這個 App
# 已經下在住宿頁上了，這裡不下反而是兩套標準。
KEYLESS_URL = "https://www.google.com/maps"
# dirflg：實測 r→3e3（大眾運輸）、w→3e2（步行）、d→3e0（開車）、b→3e1（騎車）。
DIRFLG = {"transit": "r", "walking": "w", "driving": "d", "bicycling": "b"}

# Embed API 的 waypoints 有上限，而且塞太多會讓地圖縮到看不出東西。
# 一天超過這麼多站的時候砍掉中間 —— 起點與終點永遠留著。
MAX_WAYPOINTS = 9

# 這一天用哪一種交通方式看。**不是我們算時間用的那一種** ——
# 時間是 Routes API 的開車時間（拿不到大眾運輸），地圖上要看的是真的怎麼過去。
MODES = ("transit", "driving", "walking", "bicycling")
DEFAULT_MODE = "transit"

# **大眾運輸畫不出多站路線。** 這是 Google 的限制，不是我們的 bug ——
# 實測（Playwright 開真瀏覽器看）：`dirflg=r` 配三個途經點時，地圖上只有圖釘、
# 沒有任何路線；同一組點換成 `dirflg=d` 會畫出完整的一條（37 分 / 7.7 公里）。
#
# 使用者看到的症狀是「只會標注第一個地點」，而且**它看起來像我們的地圖壞了**，
# 因為畫面上什麼都沒說。所以：多站的那一天預設走開車（線畫得出來，形狀就對），
# 大眾運輸退成「一段一段查」（`transit_legs`），並且在畫面上講清楚為什麼。
MULTI_STOP_MODES = ("driving", "walking", "bicycling")
MULTI_STOP_DEFAULT = "driving"


def configured() -> bool:
    return bool(settings.maps_embed_key())


def _google_place_id(point: dict) -> str:
    pid = str((point or {}).get("place_id") or "").strip()
    if not pid or pid.startswith("osm:"):
        return ""
    return pid


def _place(point: dict) -> str:
    """一個點在網址裡長什麼樣。

    有 Google `place_id` 就用它 —— 地圖上的圖釘會顯示那個地方的名字，而不是一根落在
    座標上的無名釘。OSM 或手打的點退回經緯度。
    """
    place_id = _google_place_id(point)
    if place_id:
        return f"place_id:{place_id}"
    lat, lon = (point or {}).get("lat"), (point or {}).get("lon")
    if lat is None or lon is None:
        return ""
    return f"{lat:.6f},{lon:.6f}"


def _trim(waypoints: list[dict]) -> tuple[list[dict], int]:
    """途經點太多的時候砍中間，回 (留下的, 砍掉幾個)。

    **上限套在 waypoints 上，不是套在整天的站數上** —— 這是實作時修掉的一個差一
    的錯：原本先砍「整天的點」再組網址，而有住宿的那幾天終點會繞回住宿，於是最後
    一站也變成一個途經點，數量就多一個。上限是 Google 對 waypoints 的限制，
    所以要在算出 waypoints 之後才套。

    砍中間、留頭尾：最後一站是「回住宿之前的最後一個地方」，砍掉它會讓地圖上的
    回程從錯的地方出發。
    """
    if len(waypoints) <= MAX_WAYPOINTS:
        return waypoints, 0
    keep = [waypoints[0]]
    middle = waypoints[1:-1]
    slots = MAX_WAYPOINTS - 2
    step = len(middle) / slots if slots > 0 else 0
    keep += [middle[int(i * step)] for i in range(slots)]
    keep.append(waypoints[-1])
    return keep, len(waypoints) - len(keep)


def day_urls(points: list[dict], *, anchor: dict | None = None,
             mode: str = DEFAULT_MODE) -> dict:
    """一天的地圖網址。

    `points` 照順序（第一個可能就是起點錨）。有住宿的話終點回到住宿 ——
    **一天是在回到床上的時候結束的**，而排程現在也是這樣算的（`home_by`），
    地圖上少畫那一段，圖跟時間軸就會對不起來。

    回傳 `{"embed": url|None, "link": url|None, "mode": ..., "stops": n}`。
    `embed` 沒有 key 就是 None；`link` 永遠有，因為它不需要 key。
    """
    usable_modes = MODES
    mode = mode if mode in MODES else DEFAULT_MODE
    usable = [p for p in (points or []) if _place(p)]
    if not usable:
        return {"embed": None, "link": None, "mode": mode, "stops": 0}
    # 一個點畫不出路線，但**畫得出「這個地方在哪」** —— 而那仍然是使用者要的。
    # 回 None 會讓那一天在畫面上完全沒有地圖，然後看起來像功能壞了。
    # Embed 的 place 模式與 Maps 的 search 連結都是免費的，形狀不同而已。
    if len(usable) == 1:
        return _single(usable[0], mode)

    ordered = usable
    origin = _place(ordered[0])
    back = _place(anchor) if anchor else ""
    # 有住宿就繞回去（**一天是在回到床上的時候結束的**，排程也是這樣算的），
    # 沒有就停在最後一站。這裡不猜一個終點 —— 猜錯的終點會在地圖上畫出一段
    # 使用者根本不會走的路，而那條路看起來跟真的一樣。
    if back:
        destination, waypoints = back, ordered[1:]
    else:
        destination, waypoints = _place(ordered[-1]), ordered[1:-1]
    waypoints, trimmed = _trim(waypoints)

    language = settings.maps_language()
    key = settings.maps_embed_key()
    destination_point = anchor if back else ordered[-1]

    # **四種交通方式各給一條網址**，而不是給一條讓前端去改字串。
    # 前端改字串的版本已經寫過一次，而它在 keyless 那條路上是錯的（參數叫
    # `dirflg` 而不是 `mode`，值也不是模式名）—— 一個只在某一種設定下才會壞的
    # 前端字串手術，是最難發現的那種錯。組網址是零成本的，就在這裡組完。
    # 多站的那一天不給大眾運輸：給了會畫出一張沒有路線的圖，而使用者分不出那是
    # 「Google 算不出來」還是「這個 App 壞了」。
    usable_modes = MULTI_STOP_MODES
    if mode not in usable_modes:
        mode = MULTI_STOP_DEFAULT

    embeds: dict[str, str] = {}
    for name in usable_modes:
        if key:
            parts = [
                f"key={quote(key)}",
                f"origin={quote(origin)}",
                f"destination={quote(destination)}",
                f"mode={name}",
                f"language={quote(language)}",
            ]
            if waypoints:
                joined = "|".join(_place(p) for p in waypoints)
                parts.insert(3, f"waypoints={quote(joined)}")
            embeds[name] = f"{EMBED_URL}?{'&'.join(parts)}"
        else:
            embeds[name] = _keyless_directions(
                ordered[0], waypoints, destination_point, name)
    embed = embeds[mode]

    # 深連結不需要 key。這是出門當天真的會按的那一個。
    #
    # 它跟 Embed 的參數形狀不一樣，而這是實作時查出來的差別：**Maps URLs API 不吃
    # `place_id:` 混在 waypoints 裡**，place id 要走自己的參數（`origin_place_id`
    # / `waypoint_place_ids`），而且個數必須跟座標一一對應。所以座標一定給，
    # place id 只在「每一個都有」的時候才附上 —— 半套會讓整個連結被忽略。
    link_waypoints = waypoints
    link_parts = [
        "api=1",
        f"origin={quote(_coord(ordered[0]))}",
        f"destination={quote(_coord(destination_point))}",
        f"travelmode={mode}",
    ]
    if link_waypoints:
        link_parts.append(
            "waypoints=" + quote("|".join(_coord(p) for p in link_waypoints)))
    ids = [ordered[0], *link_waypoints, destination_point]
    if all(_google_place_id(p) for p in ids):
        link_parts.append(f"origin_place_id={quote(_google_place_id(ordered[0]))}")
        link_parts.append(f"destination_place_id={quote(_google_place_id(destination_point))}")
        if link_waypoints:
            link_parts.append("waypoint_place_ids="
                              + quote("|".join(_google_place_id(p) for p in link_waypoints)))
    link = f"{LINK_URL}?{'&'.join(link_parts)}"
    return {"embed": embed, "embeds": embeds, "link": link, "mode": mode,
            "modes": list(usable_modes),
            # 大眾運輸要一段一段看。這一串是「這天每一段的轉乘查詢」，
            # 免費、不需要 key，而且它回答的正是多站路線答不了的那個問題。
            "transit_legs": _transit_legs(ordered, destination_point),
            "stops": len(usable), "trimmed": trimmed, "single": False,
            "source": "embed_api" if key else "keyless"}


def _keyless_directions(origin: dict, waypoints: list[dict], destination: dict,
                        mode: str) -> str:
    """一整天串成一條 `saddr → daddr + to: + to:` 的路線。

    實測（京都五站繞回住宿）六個座標全部保留，`dirflg` 也正確對應到 Google 內部的
    模式碼。用座標而不是 place id：這條老路徑不吃 `place_id:`，硬塞會被當成地名去
    搜尋，而搜尋「place_id:ChIJ…」會落在一個完全不相干的地方 —— 一張畫錯路線的
    地圖比沒有地圖更糟。
    """
    chain = [_coord(p) for p in [*waypoints, destination] if _coord(p)]
    parts = [
        f"saddr={quote(_coord(origin))}",
        "daddr=" + quote("+to:".join(chain), safe="+:"),
        f"dirflg={DIRFLG.get(mode, 'r')}",
        f"hl={quote(settings.maps_language())}",
        "output=embed",
    ]
    return f"{KEYLESS_URL}?{'&'.join(parts)}"


def _transit_legs(ordered: list[dict], destination: dict) -> list[dict]:
    """每一段的大眾運輸查詢連結。

    多站路線畫不出轉乘，但**一段一段是可以的** —— 而「從清水寺怎麼到金閣寺」
    本來就是一段一段問的問題。連結不需要 key，也不花任何額度。
    """
    chain = [*ordered, destination] if destination is not ordered[-1] else list(ordered)
    out = []
    for first, second in zip(chain, chain[1:]):
        a, b = _coord(first), _coord(second)
        if not a or not b:
            continue
        out.append({
            "from": first.get("name"), "to": second.get("name"),
            "url": (f"{LINK_URL}?api=1&origin={quote(a)}&destination={quote(b)}"
                    f"&travelmode=transit"),
        })
    return out


def _keyless_place(point: dict) -> str:
    """一個地方。跟住宿詳情頁那張地圖是同一個形狀（`stays.js`）。"""
    return (f"{KEYLESS_URL}?q={quote(_coord(point))}&z=15"
            f"&hl={quote(settings.maps_language())}&output=embed")


def _single(point: dict, mode: str) -> dict:
    """一個點：Embed 用 place 模式，連結用 search。都不收錢。"""
    key = settings.maps_embed_key()
    if key:
        url = (f"{PLACE_URL}?key={quote(key)}&q={quote(_place(point))}"
               f"&language={quote(settings.maps_language())}&zoom=15")
        source = "embed_api"
    else:
        url = _keyless_place(point)
        source = "keyless"
    link = f"{SEARCH_URL}?api=1&query={quote(_coord(point))}"
    gpid = _google_place_id(point)
    if gpid:
        link += f"&query_place_id={quote(gpid)}"
    # 一個地方沒有「怎麼過去」可選，四種模式給同一張圖 —— 前端據此不畫切換鈕。
    return {"embed": url, "embeds": {m: url for m in MODES}, "link": link,
            "modes": [], "transit_legs": [],
            "mode": mode, "stops": 1, "trimmed": 0, "single": True,
            "source": source}


def _coord(point: dict) -> str:
    lat, lon = (point or {}).get("lat"), (point or {}).get("lon")
    if lat is None or lon is None:
        return ""
    return f"{lat:.6f},{lon:.6f}"


def status() -> dict:
    """畫面要靠這個說得出「為什麼這裡沒有 Google 地圖」。

    一個沉默的缺席跟一個壞掉的功能，從使用者那邊看起來一模一樣。
    """
    return {
        "configured": configured(),
        "source": "embed_api" if configured() else "keyless",
        "modes": list(MODES),
        # 這句話以前寫的是「還沒設定 key，所以沒有地圖」—— 而那在改成 keyless
        # 之後就變成了謊話：地圖是有的。**畫面上有東西的時候不准說沒有。**
        # 同一個理由，keyless 那條敘述也跟著換過：沒有 key 的時候畫面上不再是
        # Google 的嵌入（那條網址被 X-Frame-Options 擋掉，框起來是空白），
        # 而是畫在真的街圖上（ui/js/itinerary-livemap.js）。
        "note": ("沒有 key，所以每天與整趟的地圖畫在 OpenStreetMap 的彩色街圖上"
                 "（不需要 key、不計費），點、順序與路線是這份行程的。"
                 "填了 GOOGLE_MAPS_EMBED_KEY 會換成官方 Maps Embed API："
                 "Google 自己算的即時路線與大眾運輸。"
                 if not configured() else
                 "地圖走官方 Maps Embed API（不計費）。"),
        "clocks": ("地圖上的路線與時間是 Google 即時算的，會跟時間軸上的分鐘數"
                   "不一樣 —— 時間軸是規劃當下查的，而那個連線拿不到大眾運輸，"
                   "遠一點的路段給的是開車時間。以地圖為準。"),
    }
