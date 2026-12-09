# Loom

<p align="center">
  <img src="assets/readme-hero.svg" alt="Loom — threads woven into shape" width="640"/>
</p>

> *A single thread may seem insignificant, but when many threads are precisely interwoven, they can be woven into any shape.*

Loom 是以 harness 為核心的 Agent 框架：讓工具行動經過一致的授權與驗證，保留可查詢的原始經歷，並讓 Loom Agent 透過明確記憶、技能、排程與節律持續工作。CLI、Discord、HTTP API 與 MCP 共用核心能力，模型與平台可以替換。

核心價值是讓行動有邊界、記憶找得到、執行過程可追查。功能現況依程式碼與 [開發者索引](doc/SUMMARY.md) 說明，不將研究稿或歷史遷移當成可用介面。

## 架構速覽

| 子系統 | 職責 |
|---|---|
| Platform | CLI、Discord、HTTP API 與互動呈現 |
| Cognition | Provider 路由、模型層級、上下文預算與提示詞 |
| Harness | 工具 registry、授權、前置檢查、執行與驗證 |
| Memory | 原始會話、明確 facts、文件索引與統一召回 |
| Tasks / Jobs | 任務清單、持續追蹤與背景工作 |
| Autonomy | 排程、chime、每日節律及房間訊號 |
| Notification / MCP | 通知投遞與外部工具連接 |
| Ledger / Telemetry | 執行證據、事件時間線與健康統計 |

完整流程見 [系統架構](doc/02-系統架構.md)，程式碼位置見 [目錄結構](doc/03-目錄結構.md)。

## 安裝與啟動

需要 Python 3.11 以上。從原始碼安裝：

~~~bash
git clone https://github.com/Dakai666/Loom.git
cd Loom
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
mkdir -p ~/.loom/workspace
cp loom.toml.example ~/.loom/workspace/loom.toml
~~~

Windows 可改用 `.venv\Scripts\Activate.ps1` 啟用虛擬環境。
設定、`SOUL.md`、`Agent.md`、`.env` 放在 agent 工作區（預設 `~/.loom/workspace/`，可用 `LOOM_WORKSPACE` 覆寫），不放在 checkout；見 [Agent 工作區](doc/61-Agent-工作區.md)。舊 checkout 裡已有這些檔案時，用 `loom workspace migrate` 搬過去。

最小 Anthropic 啟動方式，將 placeholder 換成自己的 API key：

~~~bash
export ANTHROPIC_API_KEY="REPLACE_WITH_YOUR_KEY"
loom chat --model claude-sonnet-4-6
~~~

若要使用 ChatGPT plan，先用實際帳號登入並查看模型 catalog：

~~~bash
loom auth chatgpt login
loom auth chatgpt models
loom chat --model chatgpt/MODEL_SLUG
~~~

MODEL_SLUG 必須換成 catalog 中的模型名稱。
ChatGPT plan、Codex 與 OpenAI API 的憑證及路由不同，見 [模型與認證](doc/13-Cognition-概述.md)。

選裝 Discord、MCP 或 HTTP API：

~~~bash
python -m pip install -e '.[discord,mcp,api]'
~~~

Discord 需要 DISCORD_BOT_TOKEN、DISCORD_CHANNEL_ID、DISCORD_USER_ID：

~~~bash
loom discord start
~~~

常用續接：

~~~bash
loom sessions list
loom chat --resume
~~~

啟動會建立 session、DB 與執行紀錄；預設路徑、環境變數及其他 provider 見 [設定](doc/37-loom-toml-參考.md)。
自主引擎的啟用與排程見 [Autonomy](doc/19-Autonomy-概述.md)。

## 文件地圖

| 主題 | 功能說明 |
|---|---|
| 定位與核心價值 | [Loom 總覽](doc/00-總覽.md) |
| 完整索引 | [SUMMARY](doc/SUMMARY.md) |
| 架構與來源位置 | [系統架構](doc/02-系統架構.md) · [目錄結構](doc/03-目錄結構.md) |
| 工具執行與擴充 | [Harness](doc/04-Harness-概述.md) · [Tool Registry](doc/07-Tool-Registry.md) |
| 模式、allows 與 scope | [授權模式與技能邊界](doc/58-授權模式與技能邊界.md) |
| 技能載入、hash 與 checks | [技能載入與信任](doc/10-Skill-Genome.md) |
| 記憶寫入與維護 | [Memory](doc/08-Memory-概述.md) |
| recall、refs 與文件 collection | [Memory Search](doc/11-Memory-Search.md) |
| 模型、tiers、context 與回顧 | [Cognition](doc/13-Cognition-概述.md) |
| 身份與人格 | [Prompt Stack](doc/26-Prompt-Stack.md) |
| 任務與持續追蹤 | [Task Engine](doc/17-Task-Engine.md) |
| 背景工作、scratchpad 與子代理 | [Async Jobs](doc/18-Task-Scheduler.md) |
| 排程與 chime | [Autonomy](doc/19-Autonomy-概述.md) |
| 開放時段、daily weave 與家具 | [節律與房間](doc/59-節律與房間.md) |
| 新聞 current 與歸檔 | [新聞工作流](doc/60-新聞工作流.md) |
| 通知與確認 | [Notification](doc/23-Notification-概述.md) |
| CLI 與 Session | [命令](doc/33-CLI-命令.md) · [生命週期](doc/35-Session-管理.md) |
| Discord | [Discord 平台](doc/36b-Discord-Bot-平台.md) |
| Web、圖片與天氣 snapshot | [Web Tools](doc/36-Web-Tools.md) |
| MCP client/server、tool_effects | [MCP](doc/31b-MCP-Server-實作.md) |
| 設定與環境變數 | [loom.toml 參考](doc/37-loom-toml-參考.md) |
| 命令檢查與 OS 隔離 | [Security](doc/45b-Security-Module.md) · [Sandbox](doc/55-Sandbox-Runtime.md) |
| Ledger 與健康統計 | [Telemetry](doc/48-Agent-Telemetry.md) |
| 開發與靜態核對 | [測試指南](doc/42-測試指南.md) |

## Further Reading

- [MCP 規格](https://modelcontextprotocol.io/)
- [Anthropic Sandbox Runtime](https://github.com/anthropic-experimental/sandbox-runtime)
- 本機實作入口：[pyproject.toml](pyproject.toml)、[loom/core/session.py](loom/core/session.py)、[loom.toml.example](loom.toml.example)

## Version History

| 版本 | 日期 | 重點 |
|---|---|---|
| **v0.5.2.0** | 2026-11-27 | 授權模式收斂、技能 allows 與 MCP 效果宣告化 |

套件版本以 [pyproject.toml](pyproject.toml) 為準。
重要架構變化及 PR 對照見 [精簡開發歷程](docs/DEVELOPMENT-HISTORY.md)；
完整發布紀錄見 [GitHub Releases](https://github.com/Dakai666/Loom/releases)。

## License

MIT
