# 任務清單與持續追蹤

## TaskList

`loom/core/tasks/tasklist.py` 定義有序的 TaskList 與 TaskNode；
`loom/platform/cli/tools.py` 的 `make_task_write_tool` 提供模型工具 `task_write`。

每次送完整 todos，整份取代；不是逐節點 patch，也不根據相依圖自動排程。

~~~json
{
  "todos": [
    {"id": "inspect", "content": "查閱現行設定載入器", "status": "completed"},
    {"id": "document", "content": "更新功能頁", "status": "in_progress",
     "done_when": "設定鍵與來源相符，連結可解析"},
    {"id": "verify", "content": "檢查文件連結", "status": "pending"}
  ]
}
~~~

狀態只有 pending、in_progress、completed。
replace 會驗證非空且不重複的 id、非空 content 與有效 status，成功才換清單。
done_when 是可選的驗收描述；框架不自動執行驗收，也不因 completed 判斷磁碟產物已存在。

成果用一般檔案工具寫入；清單只記步驟。
Session 的 self-check 會提醒尚未完成的項目，但不能把提醒當測試或正確性證明。
整合來源：`loom/core/session.py`、`loom/core/tasks/manager.py`。

## Pursuits

`loom/core/tasks/pursuit.py` 提供跨 session 的追蹤項目，
工具入口為 pursuit_list、pursuit_read、pursuit_write。
這是可持續的追蹤資料，不等於 TaskList 的回合內 todos；
是否允許寫入仍由工具自身效果、宣告及 permission_mode 判斷。

背景 coroutine 與完成事件另見[Async Jobs](18-Task-Scheduler.md)。
