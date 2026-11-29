# Session 生命週期與續接

## LoomSession

`loom/core/session.py:LoomSession` 是 CLI、Discord、autonomy 與 MCP 共用的 runtime。

| 階段 | 主要責任 |
|---|---|
| 建構 | 讀設定、建立 registry、permissions、context budget、jobs 與平台共用狀態 |
| `start()` | 開 DB、governor、session log、ledger，載入 prompt/skills/MCP，組裝 pipeline |
| `stream_turn()` | 組合本回合輸入，串流模型回應，dispatch 工具，處理結果與 turn 結束 |
| `stop()` | 取消／收尾工作、卸 checks 與 open-slot grants、關閉連線及存儲 |

工具請求與 response events 供平台呈現，核心不依賴特定 UI。
`LoomSession.start` 的 startup diagnostic 檢查 wiring，失敗會顯示及記錄，不直接中止啟動。
這與已退役的技能自我診斷不是同一功能。

## SessionLog 與續接

`loom/core/memory/session_log.py` 保存 sessions、messages 與工具 trace。
CLI 支援：

~~~bash
loom chat --resume
loom chat --session SESSION_ID
loom chat --name "文件核對"
loom sessions list --limit 20
loom sessions show SESSION_ID
~~~

SESSION_ID 使用實際 list 結果；resume 載入保存訊息並修補 tool-call/result 配對。
`sessions rm SESSION_ID` 會刪該 session 及 messages，是資料刪除命令。
模型切換、tier 切換及 title 更新會同步目前 session metadata；續接不代表重跑先前工具。

來源：`loom/platform/cli/main.py` 的 chat、sessions_*，
`loom/core/session.py` 的訊息 sanitize 與模型切換路徑。

## Turn 與歷史

Session log 保存原始經歷；子代理 trace 可由統一 recall 找回。
tool outputs 的呈現可被 JIT 分頁與舊訊息 mask 縮短，不等於原始經歷被寫成語義摘要。
`_smart_compact` 只管理模型上下文。

重複工具呼叫由 `loom/core/harness/repeat_guard.py` 與 session loop 提醒／終止；
它不是工具效果正確性的 verifier。
end_turn、取消、provider error 與 tool failure 要按各自記錄判斷，不把未知 outcome 補成失敗。

## 平台差異

CLI 由單一 LoomApp 處理輸入、串流、confirm 與 footer；
Discord 按 thread 管理 session，chime 與使用者 turn 共用鎖但保留 origin。
MCP 提供工具介面，autonomy 可選獨立 session 或 chime。
相關入口見[CLI](33-CLI-命令.md)、[Discord](36b-Discord-Bot-平台.md)、[自主引擎](19-Autonomy-概述.md)。
