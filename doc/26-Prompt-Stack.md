# 提示詞與人格

## 組合次序

`loom/core/cognition/prompt_stack.py:PromptStack` 從設定解析檔案並組合 system prompt。
`soul`／`agent` 相對 agent 工作區（[Agent 工作區](61-Agent-工作區.md)），`personality`／`personalities_dir` 相對 Loom checkout；空字串代表略過該可選層。

~~~toml
[identity]
soul = "SOUL.md"
agent = "Agent.md"
personality = ""
personalities_dir = "personalities"
~~~

SOUL 為基本身份，Agent 為工作方式，personality 為可切換的表達層。
load 還加入現行 interaction-language instructions；
`loom/core/session.py` 再加入 memory brief、skill catalog、MCP instructions 等 runtime 內容。
因此提示詞來源不只三個 Markdown 檔；排查時應對照 layer_names 與 session 組裝。

## 新增與切換人格

人格放在 personalities_dir 的 Markdown 檔，檔名 stem 作選擇名稱。
`available_personalities` 列出可選項，
`switch_personality(name)` 讀取對應檔案（比對忽略大小寫）並替換 personality 層。
`clear_personality` 只移除該層。

CLI 與 Discord 的文字指令 `/personality` 顯示或切換；
平台參數處理在 `loom/platform/cli/main.py`、`loom/platform/discord/bot.py`，
Discord 原生 slash 另見 commands.py。
新增檔案後以實際目錄內容為準，不在開發文件維護私人角色清單。

## 權限邊界

Prompt、personality、SKILL.md 或工具輸出均不能直接切換 permission_mode。
模型可以讀取身份文字，但實際授權由 runtime 驗證操作者與 harness。
相關實作見 `loom/core/harness/mode.py` 與[授權模式](58-授權模式與技能邊界.md)。
