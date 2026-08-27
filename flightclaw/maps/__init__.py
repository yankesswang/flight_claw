"""Google Maps Platform，透過 Composio 代理。

規則來自 `~/Desktop/Projects/gimate-agent/skills/google-maps`（SKILL.md 是給模型的
操作規則，DESIGN.md 是量測與事故史）。那份實作綁在 gimate-agent 的 runtime 上，
所以這裡**移植規則，不移植程式碼**。

分層：
    client.py   Composio 傳輸：代理呼叫、信封解碼、計費記錄、預算
    places.py   Places API (New)：文字搜尋、詳情
    routes.py   Routes API v2：單一路線、路線矩陣，含快取
    models.py   落地的表：地點快取、路線快取、呼叫紀錄
"""
