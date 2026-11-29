# 開發歷程

| 階段 | 改變與原因 | 對照 |
|---|---|---|
| 2026-05 | 工具生命週期、scope 與可選 srt 隔離逐步落地，將工具的授權、執行與結果觀察集中到 harness；CLI 改用 prompt_toolkit，移除 Textual TUI | #29、#45、#50、#404；現況見 [Harness](../doc/04-Harness-概述.md) |
| 2026-05–06 | Ledger 統一事件時間線；排程工作表獨立出 loom.toml，避免工作項目修改與系統姿態共用欄位；circadian 以日常 thread 承接節律 | #316、#329–#332、#444、#459–#463；見 [Ledger](../doc/48-Agent-Telemetry.md)、[節律](../doc/59-節律與房間.md) |
| 2026-09–10 | 記憶維護加入收斂／蒸餾與寫前備份；停止未能影響決策的 Prediction Spine 自動層，避免將 heartbeat 訊號當 agent 信念 | #580、#603、#613、#622–#626；見 [記憶維護](../doc/08-Memory-概述.md) |
| v0.5.1.0，2026-11 | 以原始 session log、工具輸出、文件 collection 與明確記憶作統一 recall；移除自動 session fact extraction、技能診斷／演化與 predict，讓 agent 自己決定記什麼 | #650、#676–#687；見 [召回](../doc/11-Memory-Search.md)、[技能](../doc/10-Skill-Genome.md) |
| v0.5.2.0，2026-11 | 授權收斂為安全／自理／YOLO與單次人工允許；恢復讀後覆寫契約，新增 ledger_query 與 OpenCode Go provider | #691–#712、#720；見 [授權](../doc/58-授權模式與技能邊界.md)、[模型](../doc/13-Cognition-概述.md) |
| v0.5.2.0，#708 收斂 | 家具、節律與 schedule 以技能 allows 表達能力；共享天氣與外部輸入閘門；Plugin／Adapter 退役、MCP tool_effects 宣告化、工具漂移提示與 news/current 歸檔 | #714–#719；見 [MCP](../doc/31b-MCP-Server-實作.md)、[節律](../doc/59-節律與房間.md)、[新聞](../doc/60-新聞工作流.md) |
| 2026-11，後續修正 | 新聞改多源四軌、取消每日封面圖；無 skills 節律正式成為開放時段，技能可提供當回合正向能力並隨卸載撤回 | #722、#723；見 [新聞](../doc/60-新聞工作流.md)、[開放時段](../doc/59-節律與房間.md) |

這份摘要依 git log、合併 PR 與原 v0.5.2.0 release notes 整理。
歷史設計、遷移片段、一次性驗證報告及原始 release notes 由 git history 保存；
當前功能契約以 [doc/SUMMARY.md](../doc/SUMMARY.md) 指向的說明與程式碼為準。
完整發布紀錄見 [GitHub Releases](https://github.com/Dakai666/Loom/releases)。

版本升級時，授權與技能邊界核對見 [授權模式](../doc/58-授權模式與技能邊界.md)，
MCP 效果宣告見 [MCP](../doc/31b-MCP-Server-實作.md)，新聞讀寫位置見 [新聞工作流](../doc/60-新聞工作流.md)。
