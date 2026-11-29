# Ledger 與健康觀察

## AgentLedger

`loom/core/ledger/store.py:LedgerStore` 使用獨立於 memory store 的事件 DB；
預設位置由 `_default_db_path` 在使用者 home 的 `.loom` 下決定。
`[ledger] enabled = true` 時 session 注入 LedgerEmitter，
turn、tool lifecycle、permission decision、memory operation 等事件共用時間線。

| 模組 | 用途 |
|---|---|
| `loom/core/ledger/schema.py` | Event 與 typed payload |
| `loom/core/ledger/emitter.py` | Append 事件、correlation context |
| `loom/core/ledger/replay.py` | Turn／tool／memory／permission 重建 |
| `loom/core/ledger/envelope_view.py` | 執行 envelope projection |
| `loom/core/ledger/pull.py` | 查詢事件 |

ledger 是操作證據，不是每次模型敘述的事實保證。
enabled=false 時保留舊資料；不因停用自動刪庫。

## ledger_query

`loom/platform/cli/tools.py:make_ledger_query_tool` 提供主 session 的 SAFE 查詢工具。
接受一條唯讀 SQL、limit 預設 50 且最大 200，
限制輸出 cell 與總長度，並作 secrets 遮罩及查詢 deadline。
未通過查核的 SQL 會失敗，不提供任意 sqlite shell；
subagent 不取得此工具。

permission_mode_change 與 approval_review 等事件可用來核對決策來源；
工具失敗、取消及 unattended skip 應按事件 outcome 區分。

## Agent telemetry

`loom/core/infra/telemetry.py:AgentTelemetryTracker` 在記憶體記錄 hot-path 指標，
定期將 dimension/session 的 JSON snapshot 存入 agent_telemetry。
`[telemetry] enabled` 控制註冊，persist_interval 控制 flush 頻率。
目前維度包括 tool_call、context_layout、runtime_identity、context_budget、
session_turns、loaded_skills；具體註冊由 `LoomSession.start` 決定。

`agent_health` 顯示目前狀態與可用歷史。
context_layout 以 provider 回報的 input_tokens 為總量，再作層級歸因，是估計而非 tokenizer 精確拆分。
舊 memory_compression snapshot 可明確查讀，但現行 tracker 不產生該維度。
retention_days 在範例仍標 reserved，不能宣稱已自動執行歷史清除。

記憶 operation health 與 corpus census 是不同資料，見[記憶維護](08-Memory-概述.md)。
