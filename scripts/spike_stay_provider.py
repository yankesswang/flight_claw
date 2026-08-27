#!/usr/bin/env python3
"""住宿來源 spike：唯讀、一次性，產出是一個決定而不是一個功能。

DESIGN-stay.md §5 列了三個問題，而且只有這三個。它們決定 P1/P2 長什麼樣，
所以應該最先跑：

  1. **覆蓋率** —— 你常去的城市與區域，回得到幾家？
     少於 MIN_SAMPLES 就撐不起分位帶，那個城市的價格帶功能等於沒有。

  2. **有沒有免費取消期限** —— 這是三個裡最重要的一個。
     回不到 deadline，REBOOK / FINAL_CALL 整條路就只能靠使用者自己輸入期限；
     主動偵測那一半沒了，功能價值大幅下降，P2 要重新規劃。

  3. **免費額度撐不撐得住** —— 撐不住的話 §6 的預算要調小、市場帶要縮範圍。

用法：

    python3 scripts/spike_stay_provider.py                     # 預設 3 城市 × 3 日期
    python3 scripts/spike_stay_provider.py --cities OSA TYO    # 指定城市
    python3 scripts/spike_stay_provider.py --provider amadeus  # 只測一個來源

不寫入資料庫 —— 它只讀、只印。想把結果變成資料，跑 stay_check.py。
"""

import argparse
import os
import sys
import time
from datetime import date, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FLIGHTCLAW = os.path.join(ROOT, "flightclaw")
sys.path.insert(0, FLIGHTCLAW)
sys.path.insert(0, os.path.join(FLIGHTCLAW, "scripts"))

import cities  # noqa: E402
import settings  # noqa: E402
from database import init_db  # noqa: E402
from env_config import load_env  # noqa: E402
from stays import providers  # noqa: E402

load_env()

DEFAULT_CITIES = ["OSA", "TYO", "SEL"]
NIGHTS = 4


def horizons(today: date) -> list[str]:
    """近、中、遠三個日期。覆蓋率與政策完整度都會隨票期改變，只測一天會看走眼。"""
    return [(today + timedelta(days=d)).isoformat() for d in (21, 90, 240)]


def probe(provider, city: str, checkin: str, adults: int) -> dict:
    started = time.monotonic()
    try:
        pairs = provider.properties(city, checkin, NIGHTS, adults, limit=60,
                                    currency=settings.currency())
    except Exception as exc:  # noqa: BLE001 - a spike reports, it does not raise
        return {"error": f"{type(exc).__name__}: {exc}", "seconds": time.monotonic() - started}

    quotes = [q for _, q in pairs]
    with_deadline = [q for q in quotes if q.free_cancel_until]
    known_refund = [q for q in quotes if q.refundable is not None]
    known_tax = [q for q in quotes if q.tax_included is not None]
    prices = sorted(q.price for q in quotes if q.price and q.price > 0)
    return {
        "count": len(quotes),
        "with_deadline": len(with_deadline),
        "known_refundable": len(known_refund),
        "known_tax": len(known_tax),
        "with_link": sum(1 for q in quotes if q.deep_link),
        "cheapest": prices[0] if prices else None,
        "median": prices[len(prices) // 2] if prices else None,
        "dearest": prices[-1] if prices else None,
        "sample_deadline": with_deadline[0].free_cancel_until if with_deadline else None,
        "sample_name": pairs[0][0].name if pairs else None,
        "seconds": time.monotonic() - started,
        "calls": 1,
    }


def main():
    parser = argparse.ArgumentParser(description="住宿來源 spike（唯讀）")
    parser.add_argument("--cities", nargs="*", default=DEFAULT_CITIES)
    parser.add_argument("--provider", default=None, help="只測這一個來源")
    parser.add_argument("--adults", type=int, default=None)
    args = parser.parse_args()

    init_db()
    cities.refresh()
    adults = args.adults or settings.stay_adults()
    today = date.today()
    dates = horizons(today)
    codes = [c for c in (cities.resolve(x) and cities.resolve(x)[0] for x in args.cities) if c]

    pool = providers.enabled()
    if args.provider:
        pool = [p for p in pool if p.name == args.provider]
    if not pool:
        print("沒有任何已設定的住宿來源。")
        for row in providers.status():
            print(f"  {row['name']}: {row['note'] or '可用'}")
        print("\n設定 AMADEUS_CLIENT_ID / TRAVELPAYOUTS_TOKEN 之後再跑一次。")
        print("只想看整條管線會長怎樣：FLIGHTCLAW_STAY_PROVIDERS=demo")
        return 1

    threshold = settings.stay_min_band_samples()
    print(f"住宿來源 spike ｜ {adults} 人 · {NIGHTS} 晚 · {settings.currency()}")
    print(f"價格帶門檻：{threshold} 間\n")

    verdicts = []
    for provider in pool:
        print(f"══ {provider.name} ｜ 宣告能力：{', '.join(sorted(provider.capabilities))}")
        total_calls = coverage_ok = deadline_seen = 0
        rows = 0
        for city in codes:
            for checkin in dates:
                result = probe(provider, city, checkin, adults)
                total_calls += result.get("calls", 1)
                rows += 1
                label = f"  {cities.name(city):4} {checkin}"
                if result.get("error"):
                    print(f"{label}  ✗ {result['error'][:90]}")
                    continue
                n = result["count"]
                if n >= threshold:
                    coverage_ok += 1
                if result["with_deadline"]:
                    deadline_seen += 1
                price = (f"{result['cheapest']:,.0f} / {result['median']:,.0f} /"
                         f" {result['dearest']:,.0f}") if n else "—"
                print(f"{label}  {n:3} 間  最低/中位/最高 {price}"
                      f"  取消期限 {result['with_deadline']}/{n}"
                      f"  含稅資訊 {result['known_tax']}/{n}"
                      f"  ({result['seconds']:.1f}s)")
                if result["sample_deadline"]:
                    print(f"          例：{result['sample_name']} → 免費取消到 {result['sample_deadline']}")

        verdicts.append({
            "name": provider.name,
            "coverage": f"{coverage_ok}/{rows}",
            "coverage_ok": coverage_ok == rows,
            "deadline": f"{deadline_seen}/{rows}",
            "deadline_ok": deadline_seen > 0,
            "calls": total_calls,
        })
        print()

    print("══ 三個問題的答案")
    for v in verdicts:
        print(f"\n  {v['name']}")
        print(f"    1. 覆蓋率      {v['coverage']} 組達到 {threshold} 間門檻"
              f"  → {'夠，可以撐價格帶' if v['coverage_ok'] else '不夠，這些城市的價格帶要靠別的來源'}")
        print(f"    2. 取消期限    {v['deadline']} 組拿得到"
              f"  → {'REBOOK / FINAL_CALL 可行' if v['deadline_ok'] else '★ 拿不到 —— 主動偵測那一半沒了，只能靠使用者自己填期限'}")
        daily = settings.stay_daily_call_budget()
        print(f"    3. 額度        這次用了 {v['calls']} 次；每日預算設定為 {daily}"
              f"  → 對照該來源的免費額度自行判斷是否要調小 FLIGHTCLAW_STAY_DAILY_CALL_BUDGET")

    if not any(v["deadline_ok"] for v in verdicts):
        print("\n⚠ 沒有任何來源回得到免費取消期限。")
        print("  這是 DESIGN-stay.md §11 列的最大單一風險：REBOOK 與 FINAL_CALL 仍然可用，")
        print("  但期限要由使用者在「我訂了」時自己填，主動偵測那一半要拿掉。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
