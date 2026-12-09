# CLI 命令

## 入口與安裝

`pyproject.toml` 將 `loom` 指向 `loom.platform.cli.main:cli`。
需要 Python 3.11 以上，extras 有 dev、api、discord、mcp。
所有下列命令均依 `loom/platform/cli/main.py` 的 Click decorators 整理；
ChatGPT 子命令另在 `chatgpt_cli.py`。

~~~bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
~~~

啟動對話需要可用 provider 與 credentials，見[模型](13-Cognition-概述.md)及[設定](37-loom-toml-參考.md)。

## 互動與保存

| 命令 | 參數 | 效果 |
|---|---|---|
| loom chat | --model、--db、--resume、--session ID、--name、--mode | 建立或續接 session，進入互動 CLI |
| loom sessions list | --db、--limit（20） | 列 session |
| loom sessions show ID | --db | 重播保存訊息 |
| loom sessions rm ID | --db | 刪 session 及其訊息 |
| loom reflect | --session、--db、--legacy-episodic | Session outcome 與歷史技能 health 報告 |

--resume 取最近 session，--session 指定 ID；
--mode 接 safe／self／yolo 或安全／自理，預設自理。
一般 --db decorator 預設使用者 home 的 `.loom/memory.db`；
不是每個命令都會用 `[memory] db_path` 覆蓋此預設。

CLI 回合內常用 `/help`、`/model`、`/personality`、`/tier`、`/mode`、
`/compact`、`/stop`；完整 CLI dispatch 在 `loom/platform/cli/main.py`，Discord 的文字／原生 slash 分派分別在
`loom/platform/discord/bot.py`、`loom/platform/discord/commands.py`；
`loom/platform/command_catalog.py` 只提供跨前端 `/personality` 名稱發現與補全 helper。
原 Textual TUI 入口已移除，prompt_toolkit LoomApp 是現行 CLI。

## 記憶與技能維護

| 命令 | 主要參數 | 效果 |
|---|---|---|
| loom memory list | --db、--limit（20） | 顯示近期 semantic facts |
| loom memory health | --db | 開啟 memory store 檢查 |
| loom memory big-dream | --db、--execute、--batch（20）、--max-passes（50）、--skip-consolidation、--yes | 一次全庫收斂及蒸餾 |
| loom memory retire-skill-diagnostics | 必填 --db；--execute、--output-dir | 預覽舊診斷精確 manifest，execute 才備份／匯出／刪除 |
| loom skill weekly | --days（7）、--output-dir、--no-write | 從 ledger 產生技能週報 |

big-dream 預設不寫記憶，但仍可能使用模型；--execute 之外，
各寫入階段仍須 `[memory.consolidation_dream] execute`／`[memory.distill_dream] execute` gate。
--yes 只略過確認，不略過 gate、備份或自審。
這個命令的預設 DB 才明確從 agent 工作區的 loom.toml 讀 `[memory] db_path`。

weekly 預設寫 `outputs/self_check`；--no-write 只控制報告輸出，
不能把整個命令宣稱成完全不開 DB 或不建立檔案的靜態檢查。
`loom diagnostic` 與舊自動技能演化命令不是現行介面。

## Agent 工作區

| 命令 | 參數 | 用途 |
|---|---|---|
| loom workspace path | — | 印出 agent 工作區路徑 |
| loom workspace migrate | --apply、--source | 預設 dry run；--apply 先備份再把身分／設定／金鑰從 checkout 搬進工作區 |

autonomy 與 discord 的 `--config`／`--autonomy-config` 預設是工作區的 loom.toml，見 [Agent 工作區](61-Agent-工作區.md)。

## 平台與自主引擎

| 命令 | 主要參數 | 效果 |
|---|---|---|
| loom autonomy start | --config、--model、--db、--interval（60） | 前景 daemon |
| loom autonomy status | --config | 列排程狀態 |
| loom autonomy emit EVENT | --config、--model、--db | 發事件並執行適用觸發器 |
| loom discord start | --token、--channel、--user、--model、--db、--autonomy／--no-autonomy、--autonomy-config、--autonomy-interval、--notify-channel | Discord bot，可共用 daemon |
| loom api start | --host（0.0.0.0）、--port（8000）、--db、--reload | FastAPI server |
| loom mcp serve | --db、--model | Loom MCP stdio server |
| loom mcp connect SERVER_SPEC | --trust（safe／guarded）、--db、--model | 啟動外部 MCP server 並列工具 |

daemon、emit、Discord、API 與 MCP 命令都可建立 runtime／連線或寫入資料，並非文件驗證方式。
HTTP API 的實際 routes 在 `loom/platform/api/server.py:create_app`。

## 認證

- `loom auth openai`：--api-key、--skip-codex-login、--env-file；互動設定可更新 .env。
- `loom auth xai`：--no-browser、--timeout；xAI OAuth。
- `loom auth chatgpt`：未帶子命令等同 login；另有 login、accounts、use、logout、models、verify。
- `loom auth chatgpt login`：--account 指定既存帳號或標籤、--new-account 新增帳號／workspace、--label 設本地名稱、--no-browser 只顯示登入網址、--timeout 等待 callback（預設 180 秒）。
- `loom auth chatgpt verify`：可重複 --model SLUG 或選 --all-models；--account 選帳號、--output 寫 JSON 結果。會使用真實 plan allowance，provider 錯誤時停止，不是單純 catalog 查詢。

credentials 與 provider route 的分工見[模型](13-Cognition-概述.md)。
