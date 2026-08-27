#!/usr/bin/env python3
"""把有在追蹤的目的地的歷史氣候抓下來存好。

為什麼需要這支腳本：`climate.outlook()` 預設不碰網路，因為畫面渲染永遠不該卡在
外部服務上。代價是第一次打開任何一頁，天氣區塊都是空的 —— 而空的天氣區塊會讓
使用者以為這個功能壞了，然後就不會再點第二次。

所以暖機是排程的工作，不是使用者的。normals 抓一次就永久有效（十年平均不會因
為今天下雨而改變），所以這支腳本天生冪等，重跑只會補上缺的城市。

範圍預設是**有機票追蹤的目的地**，不是全部 151 個城市：沒有人在看的地方不值得
去打別人的 API。`--all` 可以覆寫，`--limit` 控制單次抓幾個。

    python3 flightclaw/scripts/warm_climate.py            # 追蹤中的目的地
    python3 flightclaw/scripts/warm_climate.py --all --limit 40
"""

from __future__ import annotations

import argparse
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
for path in (os.path.join(HERE, ".."), HERE):
    if path not in sys.path:
        sys.path.insert(0, path)

import cities  # noqa: E402
import climate  # noqa: E402
from database import TrackedFlight, get_session, init_db  # noqa: E402

# Open-Meteo 的免費層很寬鬆，但沒有理由用力打它 —— 這是一次性的暖機，
# 慢一點沒有任何成本。
PAUSE_SECONDS = 1.2


def tracked_city_codes() -> list[str]:
    with get_session() as session:
        rows = session.query(TrackedFlight.destination).distinct().all()
    codes, seen = [], set()
    for (airport,) in rows:
        city = cities.for_airport(airport)
        if city and city not in seen:
            seen.add(city)
            codes.append(city)
    return codes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--all", action="store_true", help="抓所有已知城市，不只追蹤中的")
    parser.add_argument("--limit", type=int, default=60, help="單次最多抓幾個城市")
    parser.add_argument("--force", action="store_true", help="已經有資料也重抓")
    parser.add_argument("cities", nargs="*", help="指定城市代碼，例如 TYO OSA")
    args = parser.parse_args()

    init_db()
    if args.cities:
        targets = [code.upper() for code in args.cities]
    elif args.all:
        targets = [city["code"] for city in cities.all_cities()]
    else:
        targets = tracked_city_codes()

    pending = targets if args.force else [c for c in targets if not climate.normals(c)]
    pending = pending[: max(1, args.limit)]

    if not pending:
        print(f"沒有要抓的：{len(targets)} 個城市都已經有氣候資料了。")
        return

    print(f"要抓 {len(pending)} 個城市（共 {len(targets)} 個在範圍內）")
    ok = failed = 0
    for index, code in enumerate(pending, 1):
        result = climate.ensure(code, force=args.force)
        if result.get("ok"):
            ok += 1
            rows = climate.normals(code)
            jan = next((r for r in rows if r["month"] == 1), {})
            jul = next((r for r in rows if r["month"] == 7), {})
            print(f"  [{index}/{len(pending)}] {code} {cities.name(code)}："
                  f"1 月 {jan.get('temp_min')}–{jan.get('temp_max')}°C、"
                  f"7 月 {jul.get('temp_min')}–{jul.get('temp_max')}°C")
        else:
            failed += 1
            print(f"  [{index}/{len(pending)}] {code} 失敗：{result.get('error')}")
        if index < len(pending):
            time.sleep(PAUSE_SECONDS)

    print(f"完成：成功 {ok}、失敗 {failed}。")
    if failed:
        # 失敗多半是暫時的網路問題，而 normals 是永久資料 —— 下次再跑就補上了。
        print("失敗的城市下次重跑會自動補，這支腳本是冪等的。")


if __name__ == "__main__":
    main()
