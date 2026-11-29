# Async Jobs 與 Scratchpad

## JobStore

`loom/core/jobs/store.py:JobStore` 是 session 內、同一 asyncio loop 的背景工作 registry。
run_bash、fetch_url 等有支援的工具可用 `async_mode=true` 提交工作，立即取得 job_id；
不是每個工具都接受此參數。

Job 的狀態為 pending → running → done／failed／cancelled，
另記 submitted_at、started_at、finished_at、result_ref、result_summary、error、cancel_reason。
`submit` 的 coro_factory 回傳 result_ref／result_summary／error 三元組；
例外轉為 failed，取消是合作式 asyncio cancel。

| 工具 | 用途 |
|---|---|
| jobs_list | 列出 session 的工作 |
| jobs_status | 查指定 job |
| jobs_await | 等候完成 |
| jobs_cancel | 取消工作 |
| scratchpad_read | 讀取已保存內容 |

factories 位於 `loom/platform/cli/tools.py`，組裝與 turn-boundary 注入在 `loom/core/session.py`。
Session 在 turn 邊界收割完成通知，避免模型靠反覆查詢猜進度；
stop 會處理仍執行的工作。這不是可跨程序恢復的持久 job queue。

## Scratchpad 與 JIT

`loom/core/jobs/scratchpad.py:Scratchpad` 在 session 內保存 str/bytes，
回傳 `scratchpad://` ref。
read 支援 offset、limit、grep；filter 後再按行分頁，grep 結果保留原行號，普通分頁以 footer 回報來源行範圍。
grep 為字面子字串；這不是 shell grep，也不是大型檔案搜尋 API。

`JITRetrievalMiddleware` 在 `loom/core/harness/middleware.py` 將超過 24,000 chars 的工具輸出
存入 scratchpad，模型先看提示與 ref，再按需讀取。
inline_only 工具不外溢；async metadata 的 job 回覆另有處理。
原始輸出仍先供 lifecycle post-validator 使用，故 JIT 不影響效果驗證的輸入。

## 子代理交接

`loom/core/agent/subagent.py` 實作 spawn_agent 與 child session。
父方提供 goal、可用工具等邊界；child 仍經 harness，屬無人值守 origin。
正常以 end_turn 的文字作成果回傳；空內容或 provider 錯誤須依 failure 結果處理。
沒有 result_write／task_done 的額外交付儀式；長成果可以保存在 scratchpad 再讀取。
