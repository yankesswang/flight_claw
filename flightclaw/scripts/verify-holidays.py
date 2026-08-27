#!/usr/bin/env python3
"""把 holidays.py 的連假表跟官方辦公日曆表對一次帳。

為什麼需要這支：holidays.py 是手抄的靜態表，抄錯或漏抄不會有任何症狀 ——
使用者只會拿到錯的出發／回程日期。而漏抄最容易發生在「跨年補假」上：
116 年日曆表把 2027-12-31 列為補假日（因為 2028 元旦逢週六），那一天既
不屬於任何 2027 假日，也不在 2027 的假日清單標題裡，肉眼掃很容易跳過。

資料來源是 ruyut/TaiwanCalendar，它逐日重刊行政院人事行政總處公布的
辦公日曆表 CSV（每天一筆 isHoliday + description）。這裡不直接信它：
腳本會把逐日資料重新併成連假區間，再跟表裡的 range 逐筆比對，對不上就
印出差異，讓人回官方新聞稿（_SOURCE_URLS）核對後手動改表 —— 這支只讀
不寫，不會自動覆蓋人工核對過的資料。

    python3 flightclaw/scripts/verify-holidays.py           # 對所有已收錄年份
    python3 flightclaw/scripts/verify-holidays.py 2027      # 只對某年
    python3 flightclaw/scripts/verify-holidays.py --runs 2028   # 印出該年連假區間

未公布年份會回 404（117 年目前就是），照實印出來不算失敗。
"""

import json
import os
import sys
import urllib.error
import urllib.request
from datetime import date, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import holidays as tw  # noqa: E402

SOURCE = "https://cdn.jsdelivr.net/gh/ruyut/TaiwanCalendar/data/{year}.json"
MIN_RUN = 3  # 連假幾天以上才值得當「可以出國的連假」印出來


def fetch_year(year: int) -> dict[date, tuple[bool, str]]:
    """抓一年份逐日資料。回傳 {日期: (是否放假, 官方標註)}；未公布回空 dict。"""
    try:
        with urllib.request.urlopen(SOURCE.format(year=year), timeout=30) as resp:
            raw = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return {}
        raise
    out = {}
    for row in raw:
        d = row["date"]
        out[date(int(d[:4]), int(d[4:6]), int(d[6:8]))] = (
            bool(row["isHoliday"]), row.get("description") or "",
        )
    return out


def merge_runs(days: dict[date, tuple[bool, str]]) -> list[list[date]]:
    """逐日 → 連續放假區間。跨年的區間要靠呼叫端先把相鄰年份併進同一個 dict。"""
    runs: list[list[date]] = []
    current: list[date] = []
    for d in sorted(days):
        if not days[d][0]:
            if current:
                runs.append(current)
                current = []
            continue
        if current and d - current[-1] == timedelta(days=1):
            current.append(d)
        else:
            if current:
                runs.append(current)
            current = [d]
    if current:
        runs.append(current)
    return runs


def load_days(years: list[int]) -> tuple[dict[date, tuple[bool, str]], list[int]]:
    """抓這些年份、外加前後各一年，好讓跨年的連假能正確併起來。"""
    wanted = set(years)
    for y in years:
        wanted |= {y - 1, y + 1}
    days: dict[date, tuple[bool, str]] = {}
    missing = []
    for y in sorted(wanted):
        got = fetch_year(y)
        if got:
            days.update(got)
        elif y in years:
            missing.append(y)
    return days, missing


def check(years: list[int]) -> int:
    days, missing = load_days(years)
    for y in missing:
        print(f"⚠️  {y} 年官方日曆表尚未公布（來源回 404），跳過")

    coverage_end = max(days) if days else None
    runs = merge_runs(days)
    # 用「連假的每一天」建索引：表裡的 range_start 落在哪個區間就跟哪個區間比。
    by_day = {d: run for run in runs for d in run}

    problems = 0
    for year in years:
        table = tw.TAIWAN_HOLIDAYS.get(year, {})
        if not table:
            print(f"⚠️  holidays.py 裡沒有 {year} 年")
            continue
        for name, entry in sorted(table.items(), key=lambda kv: kv[1]["range_start"]):
            start = date.fromisoformat(entry["range_start"])
            end = date.fromisoformat(entry["range_end"])
            run = by_day.get(start)
            if run is None:
                print(f"❌ {year} {name}：表裡寫 {start} 開始，但官方日曆表那天不是假日")
                problems += 1
                continue
            if run[0] != start:
                print(
                    f"❌ {year} {name}：表裡 {start}→{end}，"
                    f"官方連假區間是 {run[0]}→{run[-1]}"
                )
                problems += 1
                continue
            if run[-1] != end:
                # 跨年連假的尾巴可能落在「還沒公布」的下一年（2028 元旦就是這樣：
                # 116 年日曆表只公告到 12/31 補假）。這種情況只能驗到資料邊界為止，
                # 不算錯 —— 但要講清楚哪一段還沒被官方逐日資料證實。
                if run[-1] == coverage_end < end:
                    print(
                        f"⚠️  {year} {name}：{start}→{run[-1]} 相符，"
                        f"{run[-1] + timedelta(days=1)}→{end} 超出已公布範圍，等下一年日曆表出來再驗"
                    )
                    continue
                print(
                    f"❌ {year} {name}：表裡 {start}→{end}，"
                    f"官方連假區間是 {run[0]}→{run[-1]}"
                )
                problems += 1
                continue
            hd = entry.get("holiday_date")
            if hd and not days.get(date.fromisoformat(hd), (False, ""))[0]:
                print(f"❌ {year} {name}：holiday_date {hd} 在官方日曆表上不是假日")
                problems += 1
                continue
            print(f"✅ {year} {name}：{start}→{end}（{len(run)} 天）")

    # 反向查漏：官方有、表裡沒有的長連假（跨年補假就是這樣漏掉的）
    covered = set()
    for year in years:
        for entry in tw.TAIWAN_HOLIDAYS.get(year, {}).values():
            covered.add(date.fromisoformat(entry["range_start"]))
    for run in runs:
        if len(run) < MIN_RUN:
            continue
        if not any(d.year in years for d in run):
            continue
        if run[0] in covered:
            continue
        labels = "、".join(dict.fromkeys(days[d][1] for d in run if days[d][1]))
        print(f"❌ 官方有、表裡沒有：{run[0]}→{run[-1]}（{len(run)} 天）{labels}")
        problems += 1

    # PUBLISHED_YEARS 是另一份手維護的清單，漏更新不會有任何症狀 —— 網頁上那一年
    # 每個月都會寫「行事曆尚未公布」，但表裡其實已經有完整資料了。既然這裡本來就
    # 知道官方有沒有出整年的逐日資料，順便對一次。
    for year in years:
        has_full_year = sum(1 for d in days if d.year == year) >= 365
        listed = year in tw.PUBLISHED_YEARS
        if has_full_year and not listed:
            print(f"⚠️  {year} 年官方已有完整逐日資料，但不在 holidays.PUBLISHED_YEARS 裡 —— 加進去，網頁才不會繼續說「尚未公布」")
            problems += 1
        elif listed and not has_full_year:
            print(f"⚠️  {year} 年在 holidays.PUBLISHED_YEARS 裡，但官方逐日資料不完整，請確認")
            problems += 1

    print(f"\n{'有 ' + str(problems) + ' 筆對不上，請回官方新聞稿核對後改表' if problems else '全部相符'}")
    return 1 if problems else 0


def show_runs(year: int) -> int:
    days, missing = load_days([year])
    if missing:
        print(f"{year} 年官方日曆表尚未公布")
        return 1
    for run in merge_runs(days):
        if len(run) < MIN_RUN or not any(d.year == year for d in run):
            continue
        labels = "、".join(dict.fromkeys(days[d][1] for d in run if days[d][1]))
        print(f"{run[0]} → {run[-1]}  {len(run)} 天  {labels}")
    return 0


def main() -> int:
    args = [a for a in sys.argv[1:] if a != "--runs"]
    years = [int(a) for a in args] or sorted(tw.TAIWAN_HOLIDAYS)
    if "--runs" in sys.argv[1:]:
        return max(show_runs(y) for y in years)
    return check(years)


if __name__ == "__main__":
    sys.exit(main())
