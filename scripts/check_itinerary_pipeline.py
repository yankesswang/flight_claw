"""整條 pipeline 的乾跑：Shape → Collect → Schedule → 地圖 → 找餐廳。

假的模型、假的 Google，**一次計費呼叫都不送**。檢查的是「接得起來嗎」，
不是內容品質 —— 內容要看真跑（那個會花錢）。

    python3 scripts/check_itinerary_pipeline.py

單元測試守的是一個一個零件，這個腳本守的是**它們接起來之後的樣子**：
京都十五天跑完之後，有沒有出遠門、每天吃不吃得到飯、時間帳對不對、
每天有沒有地圖、重跑會不會變。這一輪它抓到的東西寫在 DESIGN-itinerary.md 的
M2d 那一節 —— 五個 bug，全部都是「畫面看起來完全正常」的那種。

它的斷言刻意不是「絕不失敗」，而是**失敗要講出來**：
午餐遲到可以（那天真的排太滿），但一定要有一句警告；
餐廳補不上可以（附近真的沒有），但一定要出現在 meals_failed 裡。
"""
import sys, json, random
from pathlib import Path
ROOT = Path("/Users/yankesswang/Projects/Arthur_App/flight_claw")
sys.path.insert(0, str(ROOT / "flightclaw"))
sys.path.insert(0, str(ROOT / "flightclaw" / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

from _dbfixture import TempDatabase
import itinerary, itinerary_agent, itinerary_areas, itinerary_meals, trips
from maps import client, places
import maps.routes as routes
db = TempDatabase("pipe-"); db.start()

FAIL = []
def check(label, ok, detail=""):
    print(("  ✓ " if ok else "  ✗ ") + label + (f"  — {detail}" if detail else ""))
    if not ok: FAIL.append(label)

HUBS = {
    "京都 清水寺": (34.9947, 135.7847), "京都 錦市場": (35.0050, 135.7647),
    "京都 嵐山": (35.0168, 135.6713), "京都 金閣寺": (35.0394, 135.7292),
    "京都 伏見稻荷大社": (34.9677, 135.7792),
    "奈良 近鐵奈良站": (34.6836, 135.8281), "宇治 平等院": (34.8893, 135.8077),
    "大阪 難波站": (34.6659, 135.5019), "神戶 三宮站": (34.6947, 135.1949),
    "姬路城": (34.8394, 134.6939), "天橋立": (35.5697, 135.1889),
}
SHAPE = {
    "districts": [{"name": n, "query": q} for n, q in [
        ("東山", "京都 清水寺"), ("洛中", "京都 錦市場"), ("嵐山", "京都 嵐山"),
        ("金閣寺・西陣", "京都 金閣寺"), ("伏見", "京都 伏見稻荷大社")]],
    "excursions": [{"name": n, "query": q, "est_one_way_min": 45} for n, q in [
        ("奈良", "奈良 近鐵奈良站"), ("宇治", "宇治 平等院"), ("大阪", "大阪 難波站"),
        ("神戶", "神戶 三宮站"), ("姬路", "姬路城"), ("天橋立", "天橋立")]],
}
CALLS = {"llm": 0, "search": 0, "matrix": 0}

def fake_llm(system, user):
    CALLS["llm"] += 1
    if system is itinerary_agent._SYSTEM_AREAS:
        return SHAPE
    days = []
    for line in user.splitlines():
        if not line.startswith("第 "):
            continue
        idx = int(line.split()[1])
        need = int(line.split("需要 ")[1].split(" 個景點")[0]) if "需要 " in line else 2
        area = line.split("區域：")[1].split("（")[0] if "區域：" in line else "某區"
        meals = [m for m in ("午餐", "晚餐") if m in line.split("另外加上：")[-1]]
        days.append({"day": idx, "theme": area,
            "places": [{"name": f"{area}景點{idx}-{i}", "query": f"{area}#g-{idx}-{i}",
                        "kind": "sight", "dwell_min": 75} for i in range(need)],
            "meals": [{"slot": "lunch" if m == "午餐" else "dinner",
                       "name": f"{area}{m}店{idx}", "query": f"{area}#f-{idx}-{m}",
                       "dwell_min": 60} for m in meals]})
    return {"days": days}

def fake_proxy(method, endpoint, *, body=None, headers=None, query=None):
    if "searchText" in endpoint:
        CALLS["search"] += 1
        q = (body or {}).get("textQuery")
        # 「X 附近 午餐」要生在 X 旁邊 —— 用原本那個地標的字串去雜湊，
        # 不然假的餐廳會落在城市另一頭，然後被距離過濾砍光（假資料的錯，不是程式的）。
        seed = q.split(" 附近")[0] if " 附近" in (q or "") else q
        AREA_AT = {"東山": (34.9947, 135.7847), "洛中": (35.0050, 135.7647),
                   "嵐山": (35.0168, 135.6713), "金閣寺・西陣": (35.0394, 135.7292),
                   "伏見": (34.9677, 135.7792), "奈良": (34.6836, 135.8281),
                   "宇治": (34.8893, 135.8077), "大阪": (34.6659, 135.5019),
                   "神戶": (34.6947, 135.1949), "姬路": (34.8394, 134.6939)}
        if q in HUBS:
            lat, lon = HUBS[q]; name = q.split()[-1]
        else:
            rng = random.Random(seed)
            # 區域名寫在 query 前面（真的模型也是這樣：「奈良 東大寺」），
            # 所以假的地點也要生在那一區 —— 不然遠程日的點會落在京都，
            # 然後被 35 公里守則正確地擋掉（假資料的錯，不是程式的）。
            area_key = next((k for k in AREA_AT if (q or "").startswith(k)), None)
            base_at = AREA_AT.get(area_key, (34.99, 135.76))
            lat, lon = base_at[0] + rng.uniform(-.02, .02), base_at[1] + rng.uniform(-.02, .02)
            if " 附近" in (q or ""):          # 餐廳生在地標的 300 公尺內
                lat += rng.uniform(-.002, .002); lon += rng.uniform(-.002, .002)
            name = q
        n = int((body or {}).get("pageSize") or 1)
        out = []
        for i in range(min(n, 4 if "附近" in (q or "") else 1)):
            out.append({"id": f"ChIJ_{name}_{i}", "displayName": {"text": f"{name}{i or ''}"},
                "formattedAddress": "京都", "location": {"latitude": lat + i*0.001, "longitude": lon},
                "types": ["restaurant", "food", "point_of_interest"] if "附近" in (q or "")
                         else ["tourist_attraction", "point_of_interest", "establishment"],
                "rating": 4.5 - i*0.1, "userRatingCount": 900 - i*100,
                "priceLevel": "PRICE_LEVEL_MODERATE",
                "primaryTypeDisplayName": {"text": "拉麵店"},
                "editorialSummary": {"text": "Google 寫的一句話。"}})
        return {"places": out}
    if "computeRouteMatrix" in endpoint:
        CALLS["matrix"] += 1
        cells = [{"originIndex": i, "destinationIndex": j, "duration": f"{600 + 60*abs(i-j)}s",
                  "distanceMeters": 3000, "condition": "ROUTE_EXISTS"}
                 for i in range(len(body["origins"])) for j in range(len(body["destinations"]))]
        return {"items": cells}
    return {}

itinerary_agent._llm_json = fake_llm
client.configured = lambda: True
client.proxy = fake_proxy
places.client.proxy = fake_proxy
routes.client.proxy = fake_proxy

print("\n=== 1. Shape → Collect → Schedule ===")
trip = trips.create("TPE", "UKY", "2026-09-09", "2026-09-23", name="pipeline 檢查")
tid = trip["id"]
itinerary.ensure_days(tid)
result = itinerary_agent.generate(tid, preferences="想看古蹟、吃在地小吃", pace="normal")
plan = result["plan"]
check("15 天全部排到", len(plan["days"]) == 15 and all(d["items"] for d in plan["days"]),
      f"{sum(1 for d in plan['days'] if d['items'])}/15 天有東西")
areas = {a["name"]: a for a in plan["areas"]}
away = [a for a in plan["areas"] if a["kind"] == "excursion"]
check("有出遠門的日子", len(away) >= 3, f"{len(away)} 個遠程：{[a['name'] for a in away]}")
check("市區分區有輪替", len([a for a in plan["areas"] if a["kind"] == "district"]) >= 4)
streak, worst = 0, 0
for d in plan["days"]:
    kind = (d.get("area") or {}).get("kind")
    streak = 0 if kind == "excursion" else streak + 1
    worst = max(worst, streak)
check("沒有連續待市區太多天", worst <= itinerary_areas.BASE_STREAK_MAX + 1, f"最長連續 {worst} 天")

print("\n=== 2. 吃飯 ===")
food = [i for d in plan["days"] for i in d["items"] if i["kind"] == "food"]
slotted = [i for i in food if i["meal_slot"]]
check("每天都有餐廳", len({i["day_index"] for i in food}) >= 14, f"{len(food)} 家、{len(slotted)} 家標了餐期")
late = [i for i in slotted if i["meal_slot"] == "lunch" and i["planned_start"] > "14:00"]
# 排太滿的那一天可能真的沒有「準時吃飯又不擠掉東西」的排法。
# 所以這裡守的不是「絕不遲到」，是**遲到一定要講** —— 靜靜排一頓 16:33 的午餐，
# 畫面上看起來跟排得很好完全一樣。
unspoken = []
for i in late:
    day = next(d for d in plan["days"] if d["day_index"] == i["day_index"])
    if not [w for w in day["warnings"] if i["name"] in w and "超過" in w]:
        unspoken.append((i["day_index"], i["name"], i["planned_start"]))
check("遲到的餐都有講出來", not unspoken, f"{len(late)} 家遲到、{len(unspoken)} 家沒講")
for i in late:
    day = next(d for d in plan["days"] if d["day_index"] == i["day_index"])
    said = [w for w in day["warnings"] if "超過" in w and "時段" in w]
    print(f"      Day {i['day_index']} {i['name']} {i['planned_start']}"
          f" → 警告：{said[0][:46] if said else '（沒有）'}")
holds = [m for d in plan["days"] for m in d["meals"]]
dupes = [d["day_index"] for d in plan["days"]
         if {m["slot"] for m in d["meals"]} & {i["meal_slot"] for i in d["items"] if i["meal_slot"]}]
check("沒有同一餐算兩次", not dupes, f"重複的天：{dupes}")
gaps = itinerary_agent.meal_gaps(tid)
# 補不上是可能的（那附近真的沒有查到有評分的餐飲店），但**不准靜靜補不上** ——
# 收尾要把每一個補不上的餐期跟理由講出來，使用者才知道要自己按「找餐廳」。
explained = {(f["day"], f.get("slot")) for f in (result.get("meals_failed") or [])}
unexplained = [(g["day_index"], m["slot"]) for g in gaps for m in g["missing"]
               if (g["day_index"], m["slot"]) not in explained
               and (g["day_index"], None) not in explained]
check("補不上的餐都有講出來", not unexplained,
      f"{len(gaps)} 天還缺餐、{len(unexplained)} 個沒講")
if unexplained:
    print("      沒講的:", unexplained, "| 有講的:", explained)
    print("      缺口:", [(g["day_index"], [m["slot"] for m in g["missing"]]) for g in gaps])
for f in (result.get("meals_failed") or [])[:3]:
    print(f"      Day {f['day']} {f.get('slot') or ''}：{f['reason'][:60]}")

print("\n=== 3. 時間帳 ===")
bad = [d["day_index"] for d in plan["days"] if d["totals"]["free_min"] is None]
check("每天都有時間帳", not bad, f"缺的：{bad}")
overfull = [d["day_index"] for d in plan["days"] if d["totals"]["free_min"] < 0]
check("沒有負的自由時間", not overfull, f"{overfull}")
home = [d for d in plan["days"] if d["totals"]["home_by"]]
check("回住宿時間算得出來", len(home) >= 14, f"{len(home)}/15 天")
check("每天都有 basis", all(d["totals"]["basis"] for d in plan["days"] if d["items"]))

print("\n=== 4. 地圖 ===")
m = itinerary.map_data(tid)
check("每天都有地圖網址", all(d["embed_url"] for d in m["days"]),
      f"{sum(1 for d in m['days'] if d['embed_url'])}/15")
multi = [d for d in m["days"] if len([p for p in d["points"] if p["kind"] != "anchor"]) > 1]
check("多站不給大眾運輸", all("transit" not in (d["embed_modes"] or []) for d in multi))
check("多站預設開車", all(d["embed_mode"] == "driving" for d in multi))
check("每段都有轉乘連結", all(d["transit_legs"] for d in multi))
check("深連結都在", all(d["maps_link"] for d in m["days"]))
check("bounds 算得出來", m["bounds"] is not None)

print("\n=== 5. 找餐廳（候選）===")
# 故意清掉一天的餐，看候選找不找得回來
day3 = next(d for d in plan["days"] if d["day_index"] == 3)
for i in day3["items"]:
    if i["kind"] == "food":
        itinerary.delete_item(i["id"])
itinerary.schedule_day(tid, 3, optimise=False)
opts = itinerary_meals.options(tid, day_index=3)
cands = [c for meal in opts["meals"] for c in meal["candidates"]]
check("找得到候選", len(cands) >= 2, f"{len(cands)} 家")
# 排序是**每一餐各自排**的，所以要一餐一餐檢查（把兩餐的候選接起來當然不會有序）。
unsorted_meals = [m["day_index"] for m in opts["meals"]
                  if m["candidates"] != sorted(m["candidates"],
                                               key=lambda c: (-c["score"], c["name"] or ""))]
if not cands:
    print("      缺口:", [(m["day_index"], m["slot"], m.get("query"), m.get("note"))
                          for m in opts["meals"]])
check("候選有評分與價位", all(c["rating"] and c["price"] for c in cands))
check("候選有走路時間", all(c["walk"]["text"] for c in cands))
check("排序有照加權", not unsorted_meals, f"沒排序的：{unsorted_meals}")
if cands:
    picked = itinerary_meals.pick(tid, 3, opts["meals"][0]["slot"], cands[0]["place_id"])
    check("選一家就進行程", not picked.get("error"), picked.get("error", ""))
    after = itinerary_meals.options(tid, day_index=3)
    check("選完那一餐不再是缺口",
          opts["meals"][0]["slot"] not in [m["slot"] for m in after["meals"]])

print("\n=== 6. 進度 ===")
prog = itinerary.progress(tid)
check("進度收尾成 done", prog and prog["status"] == "done", str(prog and prog["status"]))
check("百分比到 100", prog and prog["percent"] == 100, str(prog and prog["percent"]))
check("有結束語", bool(prog and prog["note"]), str(prog and prog.get("note")))

print("\n=== 7. 重跑不會爆 ===")
itinerary.schedule_all(tid)          # 先讓每一天都處在「最佳化過」的狀態
b_plan = itinerary.plan(tid)
itinerary.schedule_all(tid)
a_plan = itinerary.plan(tid)
diffs = []
for bd, ad in zip(b_plan["days"], a_plan["days"]):
    bb = [(i["name"], i["planned_start"]) for i in bd["items"]]
    aa = [(i["name"], i["planned_start"]) for i in ad["items"]]
    if bb != aa:
        diffs.append((bd["day_index"], bb, aa))
check("重排是冪等的", not diffs, f"{len(diffs)} 天不一樣")
for d, bb, aa in diffs[:2]:
    print(f"      Day {d} 前:", bb)
    print(f"      Day {d} 後:", aa)
second = itinerary_agent.generate(tid)
check("沒有空天時不重排", second.get("generated") is False, str(second.get("reason"))[:40])

print(f"\n花費（模擬）：LLM {CALLS['llm']} 次、搜尋 {CALLS['search']} 次、矩陣 {CALLS['matrix']} 次")
print("結果：" + ("全部通過 ✅" if not FAIL else f"{len(FAIL)} 項失敗 ❌ → {FAIL}"))
db.stop()
sys.exit(1 if FAIL else 0)
