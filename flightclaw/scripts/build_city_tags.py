#!/usr/bin/env python3
"""Generate data/city_tags.csv — what each destination is *for*.

「想看雪／賞楓／海邊／美食」 cannot be derived from coordinates or from a price
series. It is travel knowledge, so it is written down, in one place, with a
vocabulary small enough to stay consistent across 151 cities.

Two columns are load-bearing beyond the tags:

  nonstop_from  哪些出發地有直飛。爬到的價格是「最便宜的組合」，裡面可能含
                轉機，所以「要直飛」這個條件沒辦法從價格資料反推 —— 只能是
                查證過的知識。沒把握的城市留空，UI 顯示「直飛未確認」而不是
                猜一個「有」。

  suits         family／senior。不是行銷詞：family＝有樂園或親子設施且移動距離
                短，senior＝市區平坦、大眾運輸電梯普及、醫療可及、不需要長時
                間步行或爬坡。這兩個標籤會直接影響推薦，所以寧可少給。

Edit this file, re-run, commit both. 標籤字彙固定在 TAGS，新增前先想清楚它
跟現有的哪一個不同 —— 字彙一膨脹，篩選就開始失準。
"""

from __future__ import annotations

import csv
import os

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "..", "data", "city_tags.csv")
CITIES_CSV = os.path.join(HERE, "..", "data", "cities.csv")

TAGS = {
    "beach": "海邊", "snow": "雪與滑雪", "foliage": "賞楓", "sakura": "賞櫻",
    "aurora": "極光", "food": "美食", "city": "都會", "nature": "自然風景",
    "onsen": "溫泉", "shopping": "購物", "history": "古蹟歷史",
    "theme_park": "主題樂園", "island": "島嶼", "desert": "沙漠",
    "wildlife": "野生動物", "diving": "潛水浮潛",
}

# 國家層級的預設標籤。城市覆寫會整個取代，不是疊加 —— 疊加會讓每個城市都
# 長得一樣，篩選就失去意義。
COUNTRY = {
    "日本": "food,onsen,sakura,foliage,city",
    "韓國": "food,city,shopping",
    "台灣": "food,city,nature",
    "泰國": "food,beach,history,city",
    "越南": "food,beach,history,nature",
    "新加坡": "city,food,shopping,theme_park",
    "馬來西亞": "food,city,beach,nature",
    "印尼": "beach,island,nature,diving",
    "菲律賓": "beach,island,diving,nature",
    "汶萊": "history,nature",
    "寮國": "history,nature",
    "緬甸": "history,nature",
    "印度": "history,food,city",
    "尼泊爾": "nature,history",
    "斯里蘭卡": "nature,beach,wildlife,history",
    "馬爾地夫": "beach,island,diving",
    "阿聯": "city,shopping,desert",
    "卡達": "city,desert,shopping",
    "以色列": "history,city",
    "土耳其": "history,food,city",
    "澳洲": "city,nature,beach,wildlife",
    "紐西蘭": "nature,wildlife",
    "美國": "city,shopping,nature",
    "加拿大": "nature,city",
    "墨西哥": "history,beach,food",
    "巴西": "beach,city,nature",
    "阿根廷": "city,food,nature",
    "智利": "nature,city",
    "秘魯": "history,nature,food",
    "哥倫比亞": "city,food,nature",
    "巴拿馬": "city,beach,nature",
    "英國": "city,history,shopping",
    "愛爾蘭": "city,history,nature",
    "法國": "city,food,history,shopping",
    "德國": "city,history,food",
    "荷蘭": "city,history",
    "比利時": "city,history,food",
    "盧森堡": "city,history",
    "瑞士": "nature,snow,city",
    "奧地利": "city,history,snow",
    "義大利": "history,food,city",
    "西班牙": "city,food,history,beach",
    "葡萄牙": "city,food,history,beach",
    "希臘": "history,beach,island",
    "馬爾他": "history,beach,island",
    "賽普勒斯": "beach,history,island",
    "捷克": "history,city,food",
    "波蘭": "history,city",
    "匈牙利": "history,city,onsen",
    "斯洛維尼亞": "nature,history",
    "克羅埃西亞": "history,beach,nature",
    "羅馬尼亞": "history,nature",
    "保加利亞": "history,nature,snow",
    "塞爾維亞": "city,history",
    "波士尼亞": "history,nature",
    "蒙特內哥羅": "beach,nature,history",
    "北馬其頓": "history,nature",
    "科索沃": "history,nature",
    "阿爾巴尼亞": "beach,history,nature",
    "愛沙尼亞": "history,city",
    "拉脫維亞": "history,city",
    "立陶宛": "history,city",
    "芬蘭": "aurora,snow,nature,city",
    "瑞典": "city,nature,snow",
    "挪威": "aurora,nature,snow",
    "丹麥": "city,history,food",
    "冰島": "aurora,nature",
    "南非": "wildlife,nature,city",
    "埃及": "history,desert,diving",
    "摩洛哥": "history,desert,city",
    "肯亞": "wildlife,nature",
    "衣索比亞": "history,nature",
    "奈及利亞": "city",
}

# 城市覆寫：tags / nonstop_from / suits。nonstop_from 只寫查證得到的。
CITY = {
    # ---- 日本 ----
    "TYO": ("food,city,shopping,sakura,foliage,theme_park", "TPE", "family,senior"),
    "OSA": ("food,city,history,sakura,foliage,theme_park", "TPE", "family,senior"),
    "SPK": ("snow,food,nature,foliage,onsen", "TPE", "family"),
    "OKA": ("beach,island,diving,food,nature", "TPE", "family,senior"),
    "FUK": ("food,city,onsen,shopping,sakura", "TPE", "family,senior"),
    "NGO": ("city,food,history,theme_park", "TPE", "family,senior"),
    "HIJ": ("history,food,nature", "TPE", "senior"),
    "KMQ": ("history,food,foliage,onsen", "TPE", "senior"),
    "SDJ": ("nature,onsen,foliage,food", "TPE", "senior"),
    "AKJ": ("snow,nature,wildlife", "", "family"),
    "HKD": ("food,nature,onsen,city", "", "senior"),
    "KOJ": ("onsen,nature,history", "TPE", "senior"),
    "KMJ": ("history,nature,onsen", "TPE", "senior"),
    "OIT": ("onsen,nature,food", "TPE", "senior"),
    "MYJ": ("onsen,history,nature", "TPE", "senior"),
    "TAK": ("history,food,nature,island", "TPE", "senior"),
    "OKJ": ("history,food,nature", "TPE", "senior"),
    "TOY": ("nature,snow,onsen,foliage", "TPE", ""),
    "KIJ": ("food,snow,nature,onsen", "", ""),
    "FSZ": ("nature,onsen,food", "TPE", "senior"),
    "HSG": ("onsen,history,nature", "TPE", "senior"),
    "KMI": ("beach,nature,onsen", "", ""),
    "KCZ": ("nature,food,history", "", ""),
    "AXT": ("snow,nature,onsen,foliage", "", ""),
    "HNA": ("nature,onsen,foliage", "", ""),
    "FKS": ("onsen,nature,foliage", "", ""),
    "IBR": ("nature,history", "", ""),
    "YGJ": ("nature,history,onsen", "", ""),
    # ---- 韓國 ----
    "SEL": ("food,city,shopping,sakura,foliage", "TPE", "family,senior"),
    "PUS": ("beach,food,city", "TPE", "family,senior"),
    "CJU": ("nature,beach,island", "TPE", "family,senior"),
    # ---- 東南亞 ----
    "BKK": ("food,city,shopping,history", "TPE", "family,senior"),
    "CNX": ("history,nature,food", "TPE", "senior"),
    "HKT": ("beach,island,diving,nature", "TPE", "family"),
    "KBV": ("beach,island,nature,diving", "", "family"),
    "USM": ("beach,island,diving", "", "family"),
    "DAD": ("beach,food,history,nature", "TPE", "family,senior"),
    "HAN": ("food,history,city", "TPE", "senior"),
    "SGN": ("food,city,history", "TPE", "senior"),
    "SIN": ("city,food,shopping,theme_park", "TPE", "family,senior"),
    "KUL": ("city,food,shopping,nature", "TPE", "family,senior"),
    "PEN": ("food,history,beach", "TPE", "senior"),
    "LGK": ("beach,island,nature", "", "family"),
    "DPS": ("beach,island,nature,diving", "TPE", "family"),
    "JKT": ("city,food,shopping", "TPE", ""),
    "SUB": ("city,nature", "", ""),
    "MNL": ("city,food,history", "TPE", ""),
    "CEB": ("beach,island,diving,nature", "TPE", "family"),
    "BWN": ("history,nature", "", ""),
    "VTE": ("history,nature,food", "", ""),
    "RGN": ("history,nature", "", ""),
    # ---- 南亞中東 ----
    "MLE": ("beach,island,diving", "TPE", ""),
    "DXB": ("city,shopping,desert,theme_park", "TPE", "family,senior"),
    "DOH": ("city,desert,shopping,history", "TPE", "senior"),
    "AUH": ("city,desert,theme_park,history", "TPE", "family,senior"),
    "IST": ("history,food,city,shopping", "TPE", "senior"),
    "DEL": ("history,food,city", "TPE", ""),
    "BOM": ("city,food,history", "TPE", ""),
    "KTM": ("nature,history", "", ""),
    "CMB": ("beach,nature,wildlife,history", "", ""),
    "TLV": ("history,beach,city", "", ""),
    # ---- 大洋洲 ----
    "SYD": ("city,beach,nature,wildlife", "TPE", "family,senior"),
    "MEL": ("city,food,nature", "TPE", "family,senior"),
    "BNE": ("beach,nature,wildlife,city", "TPE", "family"),
    "AKL": ("nature,city,wildlife", "TPE", "family,senior"),
    # ---- 北美 ----
    "NYC": ("city,shopping,history,food", "TPE", "senior"),
    "LAX": ("city,beach,theme_park,shopping", "TPE", "family"),
    "SFO": ("city,nature,food", "TPE", "senior"),
    "SEA": ("city,nature,food", "TPE", "senior"),
    "HNL": ("beach,island,nature,diving", "TPE", "family,senior"),
    "YVR": ("nature,city,snow", "TPE", "family,senior"),
    "YTO": ("city,nature,shopping", "TPE", "senior"),
    # ---- 歐洲 ----
    "LON": ("city,history,shopping,food", "TPE", "senior"),
    "PAR": ("city,history,food,shopping", "TPE", "senior"),
    "AMS": ("city,history,nature", "TPE", "senior"),
    "FRA": ("city,history,shopping", "TPE", "senior"),
    "MUC": ("city,history,snow,food", "TPE", "senior"),
    "VIE": ("city,history,food", "TPE", "senior"),
    "ROM": ("history,food,city", "TPE", "senior"),
    "MIL": ("city,shopping,history,snow", "TPE", "senior"),
    "VCE": ("history,city,food", "", "senior"),
    "BCN": ("city,food,history,beach", "", "senior"),
    "MAD": ("city,food,history", "", "senior"),
    "PRG": ("history,city,food", "TPE", "senior"),
    "ZRH": ("nature,snow,city", "TPE", "senior"),
    "GVA": ("nature,snow,city", "", "senior"),
    "KEF": ("aurora,nature", "", ""),
    "TOS": ("aurora,snow,nature", "", ""),
    "HEL": ("aurora,snow,city,nature", "TPE", ""),
    "OSL": ("aurora,nature,snow,city", "", ""),
    "STO": ("city,history,snow,nature", "", "senior"),
    "CPH": ("city,food,history,theme_park", "", "senior"),
    "BUD": ("history,city,onsen", "", "senior"),
    "ATH": ("history,city,beach", "", "senior"),
    "LIS": ("city,food,history,beach", "", "senior"),
    "OPO": ("city,food,history", "", "senior"),
    "EDI": ("history,city,nature", "", "senior"),
    "DUB": ("city,history,nature", "", "senior"),
    "PMI": ("beach,island,nature", "", "family"),
    "HER": ("beach,island,history", "", "family"),
    "RHO": ("beach,island,history", "", "family"),
    # ---- 非洲與中南美 ----
    "CPT": ("nature,wildlife,beach,city", "", ""),
    "JNB": ("wildlife,city,history", "", ""),
    "NBO": ("wildlife,nature", "", ""),
    "CAI": ("history,desert,diving", "", ""),
    "CMN": ("history,city,desert", "", ""),
    "CUN": ("beach,history,diving", "", "family"),
    "MEX": ("history,food,city", "", ""),
    "LIM": ("history,food,city", "", ""),
    "RIO": ("beach,city,nature", "", ""),
    "SAO": ("city,food", "", ""),
    "BUE": ("city,food,history", "", ""),
    "SCL": ("nature,city,food", "", ""),
    "BOG": ("city,food,nature", "", ""),
    "PTY": ("city,beach,history", "", ""),
}

FIELDS = ["city_code", "country", "tags", "nonstop_from", "suits"]


def main():
    with open(CITIES_CSV, newline="", encoding="utf-8") as handle:
        cities = list(csv.DictReader(handle))

    rows, unknown = [], []
    for city in cities:
        code, country = city["code"], city.get("country") or ""
        override = CITY.get(code)
        if override:
            tags, nonstop, suits = override
        else:
            tags = COUNTRY.get(country)
            nonstop, suits = "", ""
            if tags is None:
                unknown.append(f"{code}/{country}")
                continue
        bad = [t for t in tags.split(",") if t and t not in TAGS]
        if bad:
            raise SystemExit(f"{code} 有未定義的標籤：{bad}（請先加進 TAGS）")
        rows.append({"city_code": code, "country": country, "tags": tags,
                     "nonstop_from": nonstop, "suits": suits})

    if unknown:
        raise SystemExit("沒有標籤的城市（請補 COUNTRY）：" + "、".join(unknown))
    rows.sort(key=lambda r: r["city_code"])
    path = os.path.abspath(OUT)
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    print(f"寫入 {len(rows)} 個城市 → {path}")


if __name__ == "__main__":
    main()
