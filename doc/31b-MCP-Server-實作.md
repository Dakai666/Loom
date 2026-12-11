# MCP Client 與 Server

## 連入外部服務

安裝 `mcp` extra 後，由 `loom/extensibility/mcp_client.py`
讀取 `loom.toml` 的 `[[mcp.servers]]`，session start 連線並註冊
`<server>__<tool>` 名稱。

~~~toml
[[mcp.servers]]
name = "search"
type = "http"
url = "http://127.0.0.1:7077/mcp"
trust_level = "guarded"
tool_effects = { web_search = "public_search", understand_image = "media_read" }
~~~

這是設定結構範例，需自行提供該服務及所列工具。
type 支援 stdio、http（Streamable HTTP）、sse；
省略時有 command 推導為 stdio，有 url 推導為 http。
stdio 使用 command／args／env，遠端使用 url／headers。
各字串支援 `${VAR}`、`${VAR:-default}`，以 .env 優先、process environment 次之；
缺必要變數的 server 會跳過並 warning。

server 的 MCP instructions 可加入 system prompt，單 server 上限 4,000 chars。
client pool 在同一 event loop 共用連線；disconnect 與 teardown 由 session 收尾管理。

## 宣告式 tool_effects

這是本地 loom.toml 對已知效果的宣告，不信任 remote annotations，
也不再用工具名稱 suffix 猜效果。

| 值 | resolver / 判定 |
|---|---|
| `public_search` | network:connect 到 mcp:<server>；safe 與無人值守經分類器；self 且 DK 在場時規則直接放行（需非空 trusted intent）；敏感查詢仍有 hard guard |
| `media_read` | 同一 network scope；self 的 attended 日常讀取規則可處理，路徑／secret／routine ceiling 仍生效 |

`_parse_tool_effects` 只接受有效 tool name 與這兩種 effect。
未知／錯型條目忽略並 warning；server 暴露工具後，未對上的宣告也 warning。
工具名稱或描述命中 mutating keywords 時拒絕套用唯讀 effect，不因設定宣告而降級。
GUARDED MCP 工具缺宣告時保持 undeclared_effects 拒絕自動核准，
轉既有人工確認／unattended skip 路徑；不因 server 被設定便視為可信唯讀。

來源：mcp_client.py 的 `make_mcp_effect_scope_resolver`、`connect_and_list_tools`；
`loom/core/harness/approval.py` 的 DECLARED_MCP_EFFECTS 與 hard_boundary。

## 既有服務設定核對

升級或新增服務後，將已知唯讀工具的 tool_effects 放在它所屬的 `[[mcp.servers]]`，
使用 server 暴露的原工具名，不含本地 server__ 前綴，並核對未匹配宣告的 warning。
未宣告或被 mutating keyword 拒絕的 GUARDED 工具不會自動核准；無人值守可能因此 skip。
不能為了消除警告而替實際寫入工具宣告唯讀 effect。

舊 `[plugins]`、`[adapter]`、`[adapters]` 不再載入，只會 WARNING；可從部署設定移除，
需要的外部能力以 MCP 重建。此行為由 `loom/core/config.py:_warn_retired_config_keys` 與 mcp_client.py 實作。

## 對外提供 Loom 工具

~~~bash
loom mcp serve
~~~

CLI 先建立 LoomSession，再把 registry 與 pipeline 傳給
`loom/extensibility/mcp_server.py:run_mcp_server`，以 stdio 暴露。
SAFE 與 GUARDED 工具可列出；GUARDED 標 `x-loom-guarded`，CRITICAL 不暴露。
呼叫以 `origin="mcp"` 經同一 harness，外部 client 仍需正確處理確認與回傳。

run_mcp_server 的可選 pipeline 缺席時仍有 legacy direct-executor fallback 並 warning；
這不是 CLI 正常組裝路徑，不應將該 helper 當成無條件強制安全的服務端邊界。

## 擴充狀態

現行外部擴充入口是 MCP；舊 Python Plugin／Adapter 系統已移除。
`loom/core/config.py` 對 plugins、adapter、adapters 舊鍵作一次性 WARNING，不載入內容。
原生工具註冊見[Tool Registry](07-Tool-Registry.md)。
