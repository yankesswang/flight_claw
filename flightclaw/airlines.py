"""航空公司英文名 → 中文名對照。

fli（Google Flights RPC）回傳的是英文顯示名（Airline enum 的 .value），
聊天助理要給使用者看中文。用查表而不是叫 LLM 翻譯：翻譯是確定性的，
交給 prompt 只會偶爾翻錯（「捷星日本」vs「日本捷星」這種）。
沒收錄的公司原文返回 —— 不會錯，只是沒翻。

Key 以 fli Airline enum 的 .value 為準（例如 'XiamenAir'、"T'way Air"），
另外收了幾個 enum 之外但可能出現在歷史資料的名字（Starlux、Air Premia）。
"""

AIRLINE_ZH = {
    # ---- 台灣 ----
    "EVA Air": "長榮航空",
    "China Airlines": "中華航空",
    "Tigerair Taiwan": "台灣虎航",
    "Starlux Airlines": "星宇航空",
    "STARLUX Airlines": "星宇航空",
    "Uni Airways": "立榮航空",
    "Mandarin Airlines": "華信航空",
    "Far Eastern Air Transport": "遠東航空",
    "TransAsia Airways": "復興航空",
    # ---- 日本 ----
    "Japan Airlines": "日本航空",
    "All Nippon Airways": "全日空",
    "ANA Wings": "全日空（ANA Wings）",
    "Peach Aviation": "樂桃航空",
    "Jetstar Japan": "捷星日本",
    "Zipair": "ZIPAIR",
    "Spring Airlines Japan": "春秋航空日本",
    "Skymark Airlines": "天馬航空",
    "Solaseed Air": "索拉西德航空",
    "Fuji Dream Airlines": "富士夢幻航空",
    "Air Japan": "AirJapan",
    "Japan Air Commuter": "日本空中通勤",
    # ---- 韓國 ----
    "Korean Air": "大韓航空",
    "Asiana Airlines": "韓亞航空",
    "Jeju Air": "濟州航空",
    "Jin Air": "真航空",
    "T'way Air": "德威航空",
    "Air Busan": "釜山航空",
    "Air Seoul": "首爾航空",
    "Eastar Jet": "易斯達航空",
    "Air Premia": "Air Premia",
    # ---- 港澳 ----
    "Cathay Pacific": "國泰航空",
    "Cathay Dragon": "國泰港龍航空",
    "Hong Kong Airlines": "香港航空",
    "Hong Kong Express Airways": "香港快運",
    "Air Macau": "澳門航空",
    "Greater Bay Airlines": "大灣區航空",
    # ---- 中國大陸 ----
    "Air China": "中國國際航空",
    "China Eastern Airlines": "中國東方航空",
    "China Southern Airlines": "中國南方航空",
    "XiamenAir": "廈門航空",
    "Juneyao Airlines": "吉祥航空",
    "Spring Airlines": "春秋航空",
    "Sichuan Airlines": "四川航空",
    "Shandong Airlines": "山東航空",
    "Shanghai Airlines": "上海航空",
    "Shenzhen Airlines": "深圳航空",
    "Hainan Airlines": "海南航空",
    "Beijing Capital Airlines": "北京首都航空",
    "China United Airlines": "中國聯合航空",
    "Tianjin Airlines": "天津航空",
    # ---- 東南亞 ----
    "Singapore Airlines": "新加坡航空",
    "Scoot": "酷航",
    "Jetstar Asia Airways": "捷星亞洲",
    "Jetstar": "捷星航空",
    "Jetstar Pacific Airlines": "捷星太平洋",
    "VietJet Air": "越捷航空",
    "Thai Vietjet Air": "泰國越捷航空",
    "Vietnam Airlines": "越南航空",
    "Bamboo Airways": "越竹航空",
    "Thai Airways": "泰國航空",
    "Thai Smile Airways": "泰國微笑航空",
    "Thai Lion Air": "泰國獅子航空",
    "Lion Air": "獅子航空",
    "Nok Air": "皇雀航空",
    "NokScoot": "酷鳥航空",
    "Bangkok Airways": "曼谷航空",
    "AirAsia": "亞洲航空",
    "AirAsia X": "亞洲航空 X",
    "Thai AirAsia": "泰國亞洲航空",
    "Thai AirAsia X": "泰國亞洲航空 X",
    "AirAsia Philippines": "菲律賓亞洲航空",
    "Indonesia AirAsia": "印尼亞洲航空",
    "Malaysia Airlines": "馬來西亞航空",
    "Batik Air": "巴澤航空",
    "Cebu Pacific": "宿霧太平洋航空",
    "Philippine Airlines": "菲律賓航空",
    "Garuda Indonesia": "嘉魯達印尼航空",
    "Royal Brunei": "汶萊皇家航空",
    # ---- 中東、歐洲 ----
    "Emirates": "阿聯酋航空",
    "Qatar Airways": "卡達航空",
    "Etihad Airways": "阿提哈德航空",
    "Turkish Airlines": "土耳其航空",
    "Saudia": "沙烏地阿拉伯航空",
    "Oman Air": "阿曼航空",
    "Gulf Air": "海灣航空",
    "Kuwait Airways": "科威特航空",
    "Royal Jordanian": "皇家約旦航空",
    "EgyptAir": "埃及航空",
    "Ethiopian Airlines": "衣索比亞航空",
    "Air France": "法國航空",
    "KLM": "荷蘭皇家航空",
    "British Airways": "英國航空",
    "Lufthansa": "漢莎航空",
    "Swiss International Air Lines": "瑞士國際航空",
    "Austrian Airlines": "奧地利航空",
    "Finnair": "芬蘭航空",
    "LOT Polish Airlines": "波蘭航空",
    "Iberia": "西班牙國家航空",
    "Alitalia": "義大利航空",
    "Aegean Airlines": "愛琴海航空",
    "Aeroflot": "俄羅斯航空",
    "Norse Atlantic Airways": "挪威大西洋航空",
    "French Bee": "法國蜂航空",
    "Virgin Atlantic": "維珍航空",
    # ---- 美洲、大洋洲 ----
    "United Airlines": "聯合航空",
    "Delta Air Lines": "達美航空",
    "American Airlines": "美國航空",
    "Air Canada": "加拿大航空",
    "Hawaiian Airlines": "夏威夷航空",
    "Alaska Airlines": "阿拉斯加航空",
    "WestJet": "西捷航空",
    "Copa Airlines": "巴拿馬航空",
    "Qantas": "澳洲航空",
    "Air New Zealand": "紐西蘭航空",
    "Virgin Australia": "維珍澳洲航空",
    "Tigerair Australia": "澳洲虎航",
    "Fiji Airways": "斐濟航空",
    "Air Tahiti Nui": "大溪地航空",
    # ---- 南亞 ----
    "Air India": "印度航空",
    "Air India Express": "印度快運航空",
    "IndiGo": "靛藍航空",
    "Vistara": "Vistara 航空",
    "SriLankan Airlines": "斯里蘭卡航空",
}


def zh(name: str | None) -> str | None:
    """英文顯示名 → 中文；沒收錄就原文返回。"""
    if not name:
        return name
    return AIRLINE_ZH.get(name, name)


# 廉價航空（LCC）。Key 與 AIRLINE_ZH 同源（fli Airline enum 的 .value）。
# 只列 LCC，沒列到的一律視為傳統／全服務航空 —— 判斷有爭議的（如 Bamboo Airways、
# Thai Smile、Bangkok Airways、Fuji Dream）保守歸類為傳統航空，之後看實際狀況再調。
AIRLINE_LCC = {
    "Tigerair Taiwan",
    "Peach Aviation", "Jetstar Japan", "Zipair", "Spring Airlines Japan",
    "Skymark Airlines", "Solaseed Air", "Air Japan",
    "Jeju Air", "Jin Air", "T'way Air", "Air Busan", "Air Seoul",
    "Eastar Jet", "Air Premia",
    "Hong Kong Express Airways", "Greater Bay Airlines",
    "Spring Airlines", "China United Airlines",
    "Scoot", "Jetstar Asia Airways", "Jetstar", "Jetstar Pacific Airlines",
    "VietJet Air", "Thai Vietjet Air", "Thai Lion Air", "Lion Air",
    "Nok Air", "NokScoot", "AirAsia", "AirAsia X", "Thai AirAsia",
    "Thai AirAsia X", "AirAsia Philippines", "Indonesia AirAsia",
    "Batik Air", "Cebu Pacific",
    "Norse Atlantic Airways", "French Bee",
    "WestJet", "Tigerair Australia",
    "IndiGo",
}


def is_lcc(name: str | None) -> bool:
    """是否為廉價航空。沒收錄一律視為傳統航空（保守預設）。"""
    if not name:
        return False
    return name in AIRLINE_LCC
