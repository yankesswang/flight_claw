#!/usr/bin/env python3
"""Generate data/city_costs.csv — the on-the-ground half of 「整趟要花多少」.

Why a generator and not a hand-typed CSV: a flight price is *observed*, but
「一天吃三餐大概多少」 is a judgement about a place. Judgements belong somewhere
they can be read and argued with, and 152 hand-typed rows cannot be. So the
country baseline lives here as one table with a stated basis, the cities that
genuinely differ from their country get an explicit override with a reason,
and the CSV is the build product. Edit this file, re-run, commit both.

Everything is **TWD**, and everything is a range, never a point:

  food_low / food_high      per person per day, 三餐（低＝超商/路邊攤/食堂，
                            高＝一餐坐下來吃）
  transport                 per person per day, 市區大眾運輸
  activity                  per person per day, 門票與雜支的中位數
  transfer                  per person one-way, 機場↔市區（用當地真的會搭的
                            那條線，名字寫在 transfer_label）
  stay_p25/p50/p75          per room per night, 3★+ 雙人房、非旺季

`confidence` is load-bearing, not decoration. `high` = 作者實際去過或該地
物價資料密集；`medium` = 有可靠的公開物價參考；`low` = 由同區域鄰國推得。
trip_cost.py 會把 low 的城市畫成更寬的區間，而不是假裝跟 high 一樣準。

這些數字**不會**被拿去跟機票價格混在一起變成一個「總價」而不說明來源 ——
每一項都帶著 basis（observed / estimated）走完整條路到 UI 上。
"""

from __future__ import annotations

import csv
import os

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "..", "data", "city_costs.csv")
CITIES_CSV = os.path.join(HERE, "..", "data", "cities.csv")

UPDATED_ON = "2026-08"

# ---------- 國家基準 ----------
# (food_low, food_high, transport, activity, transfer, transfer_label,
#  transfer_min, stay_p25, stay_p50, stay_p75, confidence)
#
# 幣別換算基準（2026-08 概值）：JPY 0.21 / KRW 0.024 / THB 0.95 / USD 32 /
# EUR 35 / GBP 41 / SGD 24 / MYR 7.2 / VND 0.0013 / IDR 0.002 / PHP 0.57 /
# TWD 1。換算後取整到十位，因為這是預算不是報價。
COUNTRY = {
    # ---- 東北亞 ----
    "日本":      (500, 1400, 200, 400, 630, "機場快線／利木津巴士", 60, 2400, 3400, 4800, "high"),
    "韓國":      (400, 1100, 130, 350, 300, "機場鐵路 AREX／利木津", 60, 1900, 2800, 4000, "high"),
    "台灣":      (300,  900, 100, 300, 160, "機場捷運", 40, 1600, 2400, 3400, "high"),
    # ---- 東南亞 ----
    "泰國":      (200,  750,  90, 300, 250, "機場快線／計程車", 45, 1300, 2000, 3000, "high"),
    "越南":      (180,  650,  80, 250, 260, "機場計程車／Grab", 35, 1100, 1700, 2600, "high"),
    "新加坡":    (350, 1200, 150, 450, 200, "地鐵 MRT", 40, 3000, 4200, 6000, "high"),
    "馬來西亞":  (200,  700, 100, 280, 260, "KLIA Ekspres／Grab", 40, 1200, 1900, 2900, "high"),
    "印尼":      (200,  700, 110, 280, 280, "機場鐵路／Grab", 50, 1300, 2000, 3200, "medium"),
    "菲律賓":    (220,  750, 110, 280, 300, "機場計程車／Grab", 45, 1300, 2100, 3200, "medium"),
    "汶萊":      (250,  800, 120, 250, 300, "機場計程車", 20, 1800, 2600, 3600, "low"),
    "寮國":      (170,  600,  90, 220, 200, "機場計程車", 20,  900, 1500, 2300, "low"),
    "緬甸":      (170,  600,  90, 220, 220, "機場計程車", 40,  900, 1500, 2300, "low"),
    # ---- 南亞中東 ----
    "印度":      (180,  700, 100, 260, 300, "機場地鐵／Uber", 45, 1200, 2000, 3200, "medium"),
    "尼泊爾":    (180,  600,  90, 250, 250, "機場計程車", 30,  900, 1500, 2400, "low"),
    "斯里蘭卡":  (180,  620,  90, 260, 350, "機場巴士／計程車", 60, 1000, 1700, 2700, "low"),
    "馬爾地夫":  (900, 2600, 200, 800,1800, "接駁快艇／水上飛機", 45, 5000, 9000,16000, "medium"),
    "阿聯":      (500, 1600, 180, 600, 350, "地鐵紅線／計程車", 35, 2600, 3900, 5800, "medium"),
    "卡達":      (500, 1600, 170, 550, 320, "多哈地鐵", 25, 2600, 3900, 5800, "medium"),
    "以色列":    (550, 1700, 200, 550, 300, "機場鐵路", 25, 3000, 4400, 6400, "medium"),
    "土耳其":    (300, 1000, 130, 350, 300, "機場地鐵 M11／HAVAIST", 70, 1600, 2500, 3800, "medium"),
    # ---- 大洋洲 ----
    "澳洲":      (600, 1800, 240, 600, 500, "機場線／SkyBus", 30, 3200, 4600, 6600, "medium"),
    "紐西蘭":    (550, 1700, 230, 580, 450, "SkyDrive 機場巴士", 45, 3000, 4300, 6200, "medium"),
    # ---- 北美 ----
    "美國":      (650, 2000, 260, 700, 500, "機場捷運／共乘", 45, 3800, 5500, 8000, "medium"),
    "加拿大":    (600, 1800, 240, 620, 420, "Canada Line／UP Express", 35, 3200, 4600, 6600, "medium"),
    # ---- 中南美 ----
    "墨西哥":    (300, 1000, 120, 350, 350, "機場計程車（授權櫃檯）", 45, 1600, 2500, 3800, "low"),
    "巴西":      (330, 1100, 140, 350, 380, "機場巴士／Uber", 50, 1700, 2700, 4000, "low"),
    "阿根廷":    (300, 1000, 120, 330, 380, "機場巴士 Tienda León", 50, 1600, 2500, 3800, "low"),
    "智利":      (350, 1100, 140, 350, 350, "機場巴士", 40, 1800, 2700, 4000, "low"),
    "秘魯":      (280,  950, 120, 330, 330, "機場授權計程車", 45, 1500, 2300, 3500, "low"),
    "哥倫比亞":  (270,  900, 120, 320, 330, "機場授權計程車", 40, 1500, 2300, 3500, "low"),
    "巴拿馬":    (330, 1100, 130, 330, 350, "機場計程車", 40, 1800, 2700, 4000, "low"),
    # ---- 歐洲（西歐／北歐偏高，中東歐偏低）----
    "英國":      (600, 1900, 300, 700, 600, "機場快線／地鐵", 45, 3500, 5200, 7600, "medium"),
    "愛爾蘭":    (550, 1700, 260, 600, 350, "機場巴士", 40, 3200, 4700, 6800, "low"),
    "法國":      (550, 1800, 250, 650, 420, "RER B／機場巴士", 45, 3400, 5000, 7200, "medium"),
    "德國":      (500, 1600, 230, 550, 350, "S-Bahn", 35, 3000, 4400, 6400, "medium"),
    "荷蘭":      (550, 1700, 240, 600, 200, "NS 機場鐵路", 20, 3400, 5000, 7200, "medium"),
    "比利時":    (520, 1600, 230, 550, 300, "機場鐵路", 25, 3100, 4600, 6600, "low"),
    "盧森堡":    (600, 1800, 200, 550, 150, "機場巴士（市區免費）", 25, 3600, 5200, 7400, "low"),
    "瑞士":      (800, 2400, 320, 750, 350, "機場鐵路", 15, 4500, 6500, 9200, "medium"),
    "奧地利":    (500, 1600, 220, 550, 350, "CAT／S7", 30, 3000, 4400, 6400, "medium"),
    "義大利":    (480, 1600, 200, 600, 480, "Leonardo Express／Malpensa Express", 40, 2900, 4300, 6300, "medium"),
    "西班牙":    (420, 1400, 190, 500, 200, "機場地鐵", 35, 2600, 3900, 5700, "medium"),
    "葡萄牙":    (380, 1300, 180, 450, 180, "機場地鐵", 30, 2300, 3500, 5100, "medium"),
    "希臘":      (380, 1300, 170, 450, 350, "機場地鐵 M3", 45, 2300, 3500, 5100, "medium"),
    "馬爾他":    (400, 1300, 160, 430, 130, "X 系列機場巴士", 30, 2400, 3600, 5200, "low"),
    "賽普勒斯":  (400, 1300, 170, 430, 300, "機場巴士", 40, 2400, 3600, 5200, "low"),
    "捷克":      (330, 1100, 150, 400, 150, "AE 巴士／119 路", 40, 2000, 3000, 4400, "medium"),
    "波蘭":      (300, 1000, 140, 380, 130, "機場鐵路 SKM", 25, 1800, 2700, 4000, "medium"),
    "匈牙利":    (320, 1050, 140, 400, 160, "100E 機場巴士", 40, 1900, 2900, 4200, "medium"),
    "斯洛維尼亞":(350, 1150, 150, 400, 300, "機場巴士", 45, 2100, 3100, 4600, "low"),
    "克羅埃西亞":(350, 1150, 150, 420, 250, "機場巴士", 30, 2100, 3100, 4600, "low"),
    "羅馬尼亞":  (280,  950, 130, 350, 130, "機場鐵路", 25, 1700, 2600, 3800, "low"),
    "保加利亞":  (270,  900, 120, 330, 100, "機場地鐵", 30, 1600, 2500, 3600, "low"),
    "塞爾維亞":  (280,  950, 130, 350, 150, "A1 機場巴士", 35, 1700, 2600, 3800, "low"),
    "波士尼亞":  (270,  900, 120, 330, 150, "機場計程車", 20, 1600, 2500, 3600, "low"),
    "蒙特內哥羅":(300, 1000, 130, 350, 200, "機場計程車", 20, 1800, 2700, 4000, "low"),
    "北馬其頓":  (260,  880, 120, 320, 180, "機場巴士", 30, 1600, 2400, 3600, "low"),
    "科索沃":    (250,  850, 120, 320, 180, "機場計程車", 25, 1500, 2300, 3400, "low"),
    "阿爾巴尼亞":(260,  880, 120, 330, 180, "機場巴士", 30, 1600, 2400, 3600, "low"),
    "愛沙尼亞":  (400, 1300, 170, 430, 100, "4 號電車", 20, 2400, 3600, 5200, "low"),
    "拉脫維亞":  (380, 1250, 160, 420, 100, "22 號巴士", 25, 2300, 3400, 5000, "low"),
    "立陶宛":    (360, 1200, 160, 410, 100, "88 號巴士", 25, 2200, 3300, 4800, "low"),
    "芬蘭":      (600, 1900, 260, 600, 200, "環狀鐵路 I／P 線", 30, 3400, 5000, 7200, "medium"),
    "瑞典":      (600, 1900, 260, 600, 450, "Arlanda Express", 20, 3400, 5000, 7200, "medium"),
    "挪威":      (700, 2200, 300, 650, 500, "Flytoget 機場快線", 25, 3800, 5500, 8000, "medium"),
    "丹麥":      (650, 2000, 280, 620, 200, "機場地鐵 M2", 15, 3600, 5200, 7600, "medium"),
    "冰島":      (750, 2400, 300, 800, 900, "Flybus（機場距市區 50km）", 50, 4200, 6000, 8800, "medium"),
    # ---- 非洲 ----
    "南非":      (300, 1000, 150, 400, 350, "Gautrain／機場接送", 30, 1800, 2800, 4200, "low"),
    "埃及":      (250,  850, 120, 400, 300, "機場計程車（跳表）", 45, 1500, 2400, 3600, "low"),
    "摩洛哥":    (250,  850, 120, 350, 250, "機場鐵路", 35, 1500, 2400, 3600, "low"),
    "肯亞":      (300, 1000, 150, 500, 350, "機場計程車", 45, 1800, 2800, 4200, "low"),
    "衣索比亞":  (250,  850, 130, 350, 300, "機場計程車", 30, 1500, 2400, 3600, "low"),
    "奈及利亞":  (300, 1000, 160, 350, 400, "機場計程車", 50, 1800, 2800, 4200, "low"),
}

# ---------- 城市級覆寫 ----------
# 只有「跟自己國家的基準真的不一樣」才列在這裡，每一筆都要說得出理由。
# 值是要覆寫的欄位；沒列到的欄位沿用國家基準。
CITY = {
    # 東京：交通貴、機場遠，住宿是全日本最高帶
    "TYO": {"transport": 260, "transfer": 630, "transfer_label": "成田特快 N'EX／京成 Skyliner（羽田則約 NT$130）",
            "transfer_min": 60, "stay_p25": 2800, "stay_p50": 4000, "stay_p75": 5800},
    "OSA": {"transfer": 300, "transfer_label": "南海 Rapi:t／JR 關空快速", "transfer_min": 45,
            "stay_p25": 2300, "stay_p50": 3300, "stay_p75": 4600},
    "SPK": {"transfer": 230, "transfer_label": "JR 快速 Airport（新千歲→札幌）", "transfer_min": 40,
            "stay_p25": 2200, "stay_p50": 3200, "stay_p75": 4600},
    "OKA": {"transfer": 60, "transfer_label": "沖繩都市單軌電車（Yui Rail）", "transfer_min": 15,
            "stay_p25": 2200, "stay_p50": 3200, "stay_p75": 4800},
    "FUK": {"transfer": 55, "transfer_label": "福岡市地下鐵（機場→博多 5 分）", "transfer_min": 10,
            "stay_p25": 2100, "stay_p50": 3000, "stay_p75": 4300},
    "NGO": {"transfer": 190, "transfer_label": "名鐵 μ-SKY", "transfer_min": 30},
    "HIJ": {"transfer": 300, "transfer_label": "廣島機場利木津巴士", "transfer_min": 50},
    "KMQ": {"transfer": 250, "transfer_label": "小松機場巴士（→金澤）", "transfer_min": 40},
    "SDJ": {"transfer": 140, "transfer_label": "仙台機場鐵道", "transfer_min": 25},
    # 首爾：仁川遠、金浦近，取仁川
    "SEL": {"transfer": 300, "transfer_label": "AREX 直通列車（仁川→首爾站）", "transfer_min": 45,
            "stay_p25": 2100, "stay_p50": 3000, "stay_p75": 4300},
    "PUS": {"transfer": 130, "transfer_label": "釜山地鐵輕電鐵＋1／2 號線", "transfer_min": 45,
            "stay_p25": 1700, "stay_p50": 2500, "stay_p75": 3600},
    "CJU": {"transfer": 100, "transfer_label": "600 號利木津巴士", "transfer_min": 30,
            "stay_p25": 1700, "stay_p50": 2600, "stay_p75": 3800},
    # 東南亞：曼谷／峴港／清邁與國家基準有實際差距
    "BKK": {"transfer": 130, "transfer_label": "機場快線 ARL（→帕亞泰）", "transfer_min": 30,
            "stay_p25": 1400, "stay_p50": 2200, "stay_p75": 3400},
    "CNX": {"transfer": 150, "transfer_label": "機場計程車（市區 15 分）", "transfer_min": 15,
            "food_low": 170, "food_high": 620, "stay_p25": 1100, "stay_p50": 1700, "stay_p75": 2600},
    "HKT": {"transfer": 300, "transfer_label": "機場巴士／計程車（→巴東 45 分）", "transfer_min": 50,
            "stay_p25": 1600, "stay_p50": 2600, "stay_p75": 4200},
    "USM": {"transfer": 250, "transfer_label": "蘇梅機場接駁（機場在島上）", "transfer_min": 20,
            "stay_p25": 1800, "stay_p50": 3000, "stay_p75": 5000},
    "KBV": {"transfer": 200, "transfer_label": "機場巴士（→喀比鎮／奧南）", "transfer_min": 45},
    "DAD": {"transfer": 200, "transfer_label": "機場計程車／Grab（市區 10 分）", "transfer_min": 12,
            "stay_p25": 1000, "stay_p50": 1600, "stay_p75": 2600},
    "SGN": {"transfer": 220, "transfer_label": "機場計程車／Grab（→第一郡）", "transfer_min": 35},
    "HAN": {"transfer": 300, "transfer_label": "機場計程車／86 號巴士", "transfer_min": 45},
    "DPS": {"transfer": 300, "transfer_label": "機場計程車（→水明漾／庫塔）", "transfer_min": 40,
            "stay_p25": 1500, "stay_p50": 2500, "stay_p75": 4500},
    "SIN": {"transfer": 60, "transfer_label": "地鐵東西線（樟宜→市區）", "transfer_min": 45},
    "KUL": {"transfer": 400, "transfer_label": "KLIA Ekspres（28 分直達）", "transfer_min": 30},
    "LGK": {"transfer": 200, "transfer_label": "機場計程車（定額）", "transfer_min": 20},
    "PEN": {"transfer": 200, "transfer_label": "機場計程車／Grab", "transfer_min": 30,
            "stay_p25": 1000, "stay_p50": 1600, "stay_p75": 2500},
    "MNL": {"transfer": 350, "transfer_label": "機場計程車（塞車風險高）", "transfer_min": 60},
    "CEB": {"transfer": 250, "transfer_label": "機場計程車（→宿霧市／麥克坦）", "transfer_min": 45},
    # 南亞中東
    "DXB": {"transfer": 250, "transfer_label": "杜拜地鐵紅線", "transfer_min": 35},
    "MLE": {"transfer": 1800, "transfer_label": "度假島快艇／水上飛機（依島而定，可能更貴）",
            "transfer_min": 45},
    "IST": {"transfer": 300, "transfer_label": "M11 地鐵／HAVAIST 巴士（新機場離市區 40km）",
            "transfer_min": 70},
    # 大洋洲
    "SYD": {"transfer": 500, "transfer_label": "機場鐵路 Airport Link（含機場站附加費）", "transfer_min": 20},
    "MEL": {"transfer": 480, "transfer_label": "SkyBus（→南十字星站）", "transfer_min": 30},
    "AKL": {"transfer": 450, "transfer_label": "SkyDrive 機場巴士", "transfer_min": 45},
    # 北美
    "NYC": {"transfer": 500, "transfer_label": "AirTrain＋地鐵（JFK）", "transfer_min": 60,
            "stay_p25": 4500, "stay_p50": 6500, "stay_p75": 9500},
    "SFO": {"transfer": 350, "transfer_label": "BART", "transfer_min": 35,
            "stay_p25": 4200, "stay_p50": 6000, "stay_p75": 8600},
    "LAX": {"transfer": 600, "transfer_label": "共乘 Uber/Lyft（大眾運輸不實用）", "transfer_min": 50},
    "SEA": {"transfer": 200, "transfer_label": "Link 輕軌 1 號線", "transfer_min": 40},
    "HNL": {"transfer": 400, "transfer_label": "Skyline 輕軌／機場接送（→威基基）", "transfer_min": 40,
            "stay_p25": 4500, "stay_p50": 6500, "stay_p75": 9500},
    "YVR": {"transfer": 300, "transfer_label": "Canada Line", "transfer_min": 30},
    "YTO": {"transfer": 400, "transfer_label": "UP Express（皮爾遜→聯合車站）", "transfer_min": 25},
    # 歐洲
    "LON": {"transfer": 600, "transfer_label": "Heathrow Express／Piccadilly 線（便宜很多）",
            "transfer_min": 50, "stay_p25": 3800, "stay_p50": 5600, "stay_p75": 8200},
    "PAR": {"transfer": 420, "transfer_label": "RER B（CDG→市區）", "transfer_min": 45},
    "ROM": {"transfer": 480, "transfer_label": "Leonardo Express（FCO→Termini）", "transfer_min": 32},
    "MIL": {"transfer": 480, "transfer_label": "Malpensa Express", "transfer_min": 50},
    "VCE": {"transfer": 350, "transfer_label": "ATVO 巴士／水上巴士 Alilaguna", "transfer_min": 25,
            "stay_p25": 3400, "stay_p50": 5000, "stay_p75": 7400},
    "AMS": {"transfer": 200, "transfer_label": "NS 火車（Schiphol→中央車站 15 分）", "transfer_min": 20},
    "BCN": {"transfer": 200, "transfer_label": "Aerobús／L9 地鐵", "transfer_min": 35},
    "KEF": {"transfer": 900, "transfer_label": "Flybus（機場距雷克雅維克 50km）", "transfer_min": 50},
    "TOS": {"transfer": 350, "transfer_label": "機場巴士（極光季旺季房價再往上）", "transfer_min": 15,
            "stay_p25": 4200, "stay_p50": 6000, "stay_p75": 9000},
    # 非洲
    "CAI": {"transfer": 300, "transfer_label": "機場計程車（建議叫車 App）", "transfer_min": 45},
    "CPT": {"transfer": 350, "transfer_label": "MyCiTi 機場巴士", "transfer_min": 30},
}

FIELDS = ["city_code", "country", "food_low", "food_high", "transport", "activity",
          "transfer", "transfer_label", "transfer_min",
          "stay_p25", "stay_p50", "stay_p75", "confidence", "updated_on"]

KEYS = ["food_low", "food_high", "transport", "activity", "transfer", "transfer_label",
        "transfer_min", "stay_p25", "stay_p50", "stay_p75", "confidence"]


def build() -> list[dict]:
    with open(CITIES_CSV, newline="", encoding="utf-8") as handle:
        cities = list(csv.DictReader(handle))

    rows, missing = [], []
    for city in cities:
        code, country = city["code"], city.get("country") or ""
        base = COUNTRY.get(country)
        if base is None:
            missing.append(f"{code}/{country}")
            continue
        row = dict(zip(KEYS, base))
        row.update(CITY.get(code, {}))
        # 一被覆寫就不是純國家基準了，但也沒有變得更不準 —— confidence 只在
        # 覆寫本身有提到時才動，這裡不自作聰明升級。
        rows.append({"city_code": code, "country": country,
                     "updated_on": UPDATED_ON, **row})

    if missing:
        raise SystemExit("沒有國家基準的城市（請補 COUNTRY）：" + "、".join(missing))
    rows.sort(key=lambda r: r["city_code"])
    return rows


def main():
    rows = build()
    path = os.path.abspath(OUT)
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    print(f"寫入 {len(rows)} 個城市 → {path}")


if __name__ == "__main__":
    main()
