# 記憶寫入、治理與維護

## 現行資料模型

`loom/core/memory/store.py:SQLiteStore` 初始化 SQLite/WAL schema。
`facade.py:MemoryFacade` 組合寫入與查詢；session 在 start 時建立 governor，
不是由模型決定是否啟用治理。

| 資料 | 實作 | 用途 |
|---|---|---|
| Semantic facts | `semantic.py` | 明確的 key/value 記憶、來源、confidence、domain、temporal |
| Relationships | `relational_bridge.py` | 三元組儲存在 semantic_entries 的 rel: key；沒有獨立現行 relational store |
| Skills metadata | `procedural.py` | 可載入技能的 catalog 與歷史 metrics |
| Session history | `session_log.py` | 對話、工具輸入輸出、turn 狀態及子代理 trace |
| Episodic legacy rows | `episodic.py` | 保留歷史讀取；現行 parent/child 不再產生 episodic 經歷 |
| Document projection | `documents.py` | 設定 collection 內 Markdown 的可檢索 section 與版本 |

原始經歷的來源是 SessionLog。保留舊 schema 或 reader 不代表 automatic extraction、TTL、
TaskReflector、CounterFactual 或 confidence EMA producer 仍存在。
召回與 refs 見[Memory Search](11-Memory-Search.md)。

## 明確寫入

`memorize` 的 tool factory 在 `loom/platform/cli/tools.py`，
透過 MemoryFacade.memorize 與 MemoryGovernor.governed_upsert 寫入；
key/value、confidence 及 domain/temporal 要反映實際事實。
`relate` 透過 facade 與 bridge 寫三元組，同樣回報治理後結果。

`GovernedWriteResult` 的 written、trust_tier、adjusted_confidence、
contradictions_found、resolution 才是寫入結果。
呼叫工具不等於必定 admission；拒絕、kept、superseded 或 replaced 要依實際結果解讀。

## Governor 與衰減

`governance.py` 管理來源 trust tier、admission 與 contradiction；
`contradiction.py` 決定保留／取代／supersede。
admission 包含資訊量、重複檢查及可用時的 embedding 相似度，不把 rank 或 cosine 當真實性證明。

`lifecycle.py` 使用 domain、temporal、source 與 `updated_at` 計算有效 confidence；召回仍記錄 `last_accessed_at`，但讀取不延長保留期限。
維護先刪除符合條件的既有封存列，再降級；本輪新封存列最早下一輪才可刪除，且不重設 `updated_at`。不是所有資料都套同一個固定 TTL。
`[memory.lifecycle]` 控制 daemon sweep；`[memory.governance]` 調整 admission 與 decay 閾值。
鍵的來源與範例見[設定](37-loom-toml-參考.md)。

## 健康與普查

`health.py:MemoryHealthTracker` 記錄 memory operation 的成功、失敗與健康；
`census.py` 提供 corpus 結構統計。
`memory_health(view="corpus")` 會儲存當日 census snapshot，不能當成純唯讀工具。
`memory_prune(dry_run=true)` 預覽，false 才清理；它目前註冊為 SAFE，但仍可封存及刪資料。
工具文字回報 examined／pruned／retained，沒有 archived/deleted 分拆時不可自行編造。

來源：`loom/platform/cli/tools.py:make_memory_health_tool`、
`loom/core/memory/maintenance.py:make_memory_prune_tool`、
`loom/core/memory/semantic.py:prune_decayed`。

## 夢與全庫維護

`loom/core/cognition/consolidation.py`、`distillation.py` 實作 daemon 使用的收斂與蒸餾；
`big_dream.py` 是 `loom memory big-dream` 的全庫操作。
`loom/autonomy/daemon.py` 依 `[memory.consolidation_dream]` 與 `[memory.distill_dream]` 排程。
execute 開關控制是否允許寫入；原始記憶的 provenance 與合併結果由實作維護。

夢不是一般 agent tool；不要呼叫已移除的 dream_cycle／convergent_dream／distill_dream。
CLI 大夢會涉及資料寫入、備份及模型呼叫，參數及預設 preview 見[CLI](33-CLI-命令.md)。

## Attention

`[memory.attention] enabled = true` 時才註冊 memory_attend；
`attention.py` 的 prepared／shelved 清單記錄 agent 選擇關注的事實及版本 hash。
prepared brief 只取符合狀態與目前有效內容的項目，不是每 turn 自動把全部 facts 注入。
