# Harness 與工具生命週期

## Session 的 middleware 次序

`loom/core/session.py:LoomSession.start` 依下列次序建立 `MiddlewarePipeline`，executor 位於最內層：

| 外至內 | 責任 | 原始碼 |
|---|---|---|
| JITRetrievalMiddleware | 長輸出存 scratchpad，保留可讀取 ref | `loom/core/harness/middleware.py` |
| LifecycleMiddleware | 建立 ActionRecord、觀察結果、post-validation 與 rollback | 同上 |
| TraceMiddleware | 工具 trace callback | 同上 |
| SchemaValidationMiddleware | 驗證 JSON schema，回傳可修正的參數錯誤 | `loom/core/harness/validation.py` |
| LegitimacyGuardMiddleware | 覆寫前內容上下文等必要檢查 | `loom/core/harness/middleware.py` |
| BlastRadiusMiddleware | Mode、scope、hard guards、分類器與平台 confirm | 同上 |
| LifecycleGateMiddleware | 執行前 precondition checks 與 abort gate | 同上 |

回傳結果反向穿過外層。JIT 在 Lifecycle 外面，確保 validator 看完整輸出後才縮成 ref。
`LogMiddleware` 類別仍存在，但此 session 管線不加入它，避免與 stream_turn 的 ToolBegin/ToolEnd 重複呈現。

## 呼叫與結果

`ToolCall` 攜帶 tool_name、args、trust_level、session_id、origin、capabilities 與 metadata。
`ToolResult` 以 success、output、error、failure_type 與 metadata 表達機械或語意結果。
失敗時模型可讀的結果由共用 render helper 組合，不能只看空 output 就推定成功。

SchemaValidation 可處理可修復的參數形狀並提供錯誤訊息；
不應自行繞過管線直接呼叫 executor。註冊介面見[Tool Registry](07-Tool-Registry.md)。

## Action Lifecycle

`loom/core/harness/lifecycle.py:ActionState` 的正常狀態：

~~~text
DECLARED → AUTHORIZED → PREPARED → EXECUTING → OBSERVED
         → VALIDATED → COMMITTED → MEMORIALIZED
~~~

確認會經 AWAITING_CONFIRM；拒絕、前置檢查失敗、取消或超時會進 DENIED、ABORTED、TIMED_OUT。
狀態紀錄是執行 trace，不是永久語義記憶；現行 session 不再把每次工具結果自動提煉為 fact。

`ToolDefinition.precondition_checks` 必須全部通過才 dispatch。
機械成功後若 post_validator 判失敗，結果降為 `semantic_failure`；
有 rollback_fn 才能進行回滾，沒有宣告 rollback 不表示工具效果可逆。
`VerifierResult` 可攜帶 passed 與 reason；舊 bool validator 仍支援。

## 取消

`loom/core/infra/abort.py:AbortController` 以 asyncio.Event 實作 signal，
提供 abort、reset、aborted 與 bind；turn loop 與 lifecycle gate 消費取消狀態。
`bind()` 回傳可供 callback 使用的 bound method。

取消是合作式控制，不能承諾撤回已送出的網路請求或已寫入的資料。
背景工作另見[Async Jobs](18-Task-Scheduler.md)。

## 授權與實際效果

三種 permission_mode、allows、scope ceiling 及無人值守 skip 見[授權模式](58-授權模式與技能邊界.md)。
檔案覆寫會在 write_file 寫入端再次核對讀取快照，不能只依 middleware 的先前判定。
Shell 掃描與 OS sandbox 分別見[Security](45b-Security-Module.md)、[Sandbox](55-Sandbox-Runtime.md)。
