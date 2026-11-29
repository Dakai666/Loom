# Web、視覺與天氣工具

## Web 與檔案視覺

`loom/platform/cli/tools.py` 的 factories 由 LoomSession.start 註冊：

| 工具 | 輸入／條件 | 行為 |
|---|---|---|
| fetch_url | url；可支援 async_mode | 抓取 http/https 內容並回傳可讀結果 |
| web_search | query；需要 BRAVE_SEARCH_KEY | Brave 搜尋；不是無憑證內建服務 |
| see_image | 本地影像路徑 | 產生 provider 可用的視覺輸入 |
| image_generate | `[tools.image]` 啟用且 default_provider 為 openai | 模型產圖與輸出檔案 |
| tts_generate | `[tools.tts]` 啟用且 default_provider 為 xai | 語音產生與輸出檔案 |

圖片轉換與不可讀路徑處理在 `loom/core/cognition/vision.py`；
不能把失效的 file reference 當有效圖片傳給 provider。
網路工具仍有 scope、secret query 與結果驗證，長輸出可進 scratchpad。
外部 MCP 搜尋／媒體工具的本地效果宣告見[MCP](31b-MCP-Server-實作.md)。

## 天氣 snapshot

`loom/weather.py` 提供 `query_weather`、`validate_snapshot`、`format_weather`，
由 `make_weather_tool` 暴露 native weather。
query_weather 接 latitude、longitude、帶 timezone 的 datetime，使用 Open-Meteo；
可注入 fetch 供呼叫端測試，函式本身不寫 cache。

成功 snapshot 僅保留受限欄位：
status、at、latitude、longitude、code、temperature_c、rain_probability，
可另有 day 的 min_c／max_c／rain_max。
validate_snapshot 驗證範圍、WMO code 與時間，不透傳 provider 自由文字。
錯誤／無效資料分為 unknown 或 unavailable；format_weather 回受控格式，不回 raw error body。

## 接入既有 cache 的範例

以下整合自原 journey weather 範例。cache 介面由呼叫方提供 get(key, ttl_seconds)／set(key, value)；
cache 的保存是呼叫方自己的寫入效果，不是 query_weather 隱式副作用。

~~~python
from loom.weather import query_weather, validate_snapshot, format_weather

def make_weather(cache, fetch=None):
    def weather(lat, lng, dt, day=False):
        key = f"weather:v2:{lat:.4f},{lng:.4f}:{dt.isoformat()[:13]}:{dt.utcoffset()}:{day}"
        snapshot = validate_snapshot(cache.get(key, 3600))
        if snapshot["status"] != "ok":
            snapshot = query_weather(lat, lng, dt, fetch=fetch, day=day)
            if snapshot["status"] == "ok":
                cache.set(key, snapshot)
        return format_weather(snapshot)
    return weather
~~~

新 schema 使用 v2 cache key，不把舊 raw API cache 當 snapshot。
room 的外部家具只保存前次觀察與訊號狀態，不需要讓模型讀取任意 API 文字；
輸入信任與喚醒規則見[節律與房間](59-節律與房間.md)。
