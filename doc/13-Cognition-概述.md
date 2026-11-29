# 模型、上下文與回顧

## Router

`loom/core/cognition/router.py:LLMRouter` 按模型前綴選 provider，
`loom/core/session.py:build_router` 依設定、credentials 與明確 requested model 建立 provider。

| 模型前綴 | Provider |
|---|---|
| `MiniMax-`、`minimax-` | MiniMax |
| `claude-` | Anthropic |
| `gpt-`、`openai/` | OpenAI API |
| `chatgpt/` | ChatGPT plan Responses |
| `codex/` | Codex Responses |
| `xai/` | xAI Responses |
| `deepseek-` | DeepSeek |
| `openrouter/` | OpenRouter |
| `opencode-go/`（別名 `opencode/`） | OpenCode Go |
| `ollama/`、`lmstudio/` | 本機服務 |

未知前綴依 router 的已註冊預設處理；有前綴不代表 credentials 已配置。
`get_default_model` 讀 `[cognition] default_model`，缺值才回 MiniMax-M3.1-Flash。
`/model` 切換必須能解析到已註冊 provider。

## ChatGPT plan 與 Codex

ChatGPT plan 使用 Loom 自己的登入流程，與 OPENAI_API_KEY 及 Codex credentials 分開：

~~~bash
loom auth chatgpt login
loom auth chatgpt accounts
loom auth chatgpt models
loom auth chatgpt verify --model MODEL_SLUG
loom chat --model chatgpt/MODEL_SLUG
~~~

MODEL_SLUG 使用目前帳號 catalog 實際提供的名稱。models 可能更新 catalog，
verify 會發出真實模型請求；不是離線測試。
`chatgpt_auth.py` 實作 PKCE/OIDC、帳號選擇、credential lock 與 token refresh；
`chatgpt_capabilities.py` 及 `chatgpt_provider.py` 區分 catalog 宣告與實測能力。
音訊能力不能因 catalog 宣告就視為此 route 已支援。

可用 `[providers.chatgpt]` 設 enabled、account、default_model、reasoning_effort、
timeout、first_event_timeout、idle_event_timeout。
credential root 由 `chatgpt_auth.default_auth_path` 依 LOOM_HOME 或使用者 home 的 `.loom` 決定。
一般 API key 走 `gpt-`／`openai/`，Codex 明確使用 `codex/`，不隱式混用計費路線。

程式入口：`loom/platform/cli/chatgpt_cli.py`、`loom/core/cognition/chatgpt_auth.py`、
`chatgpt_provider.py`、`codex_responses_provider.py`、`openai_auth.py`。

## Tier、effort 與額度 fallback

`loom/core/tier_manager.py` 讀 `[cognition.tiers]` 的整數模型映射，
default_tier 與 reminder_after_turns。
技能 model_tier、回合工具 request_model_tier／clear_model_tier 及操作者 `/tier` 共同管理目前層級。
節律每個 phase 另帶 model_tier，不讓深度 phase 的層級無聲延續到下一 phase。

`[cognition] reasoning_effort` 是一般設定；
支援時可用 set_reasoning_effort 作 session override，優先於一般設定。
不同 provider 支援的 effort 由各實作驗證，不假設所有模型有同一組值。

`[cognition] fallback_model` 配合 router 內建的 quota cooldown，
在 typed quota failure 時暫用已配置的備援模型。
cooldown 依 provider 在 process 內共用；不把每個一般 HTTP 錯誤都解讀成 quota。
來源：router.py 的 `set_quota_fallback` 與 session.py 的 build_router。

## ContextBudget

`loom/core/cognition/context.py` 追蹤 token 與 wire block 兩種壓力。
預設 token threshold 為 0.80，block threshold 為 0.85；
provider 有 usage 時以本次總 input/output 更新，不把各輪總上下文重複累加。
模型 context window 由 `loom/core/session_support.py:_resolve_context_window` 解析。

`LoomSession._smart_compact` 縮短舊對話上下文，與 semantic memory 寫入是不同機制。
自動提煉 session facts 已移除；context compaction 不應描述為替 agent 自動記憶。

## ReflectionAPI

`loom/core/cognition/reflection.py:ReflectionAPI` 是現行唯讀介面，由 session 與 loom reflect 使用：

| 公開方法 | 回傳用途 |
|---|---|
| `recent_tool_calls()` | 最近 n 筆工具紀錄，最新優先，附來源與時間 |
| `session_summary()` | 會話訊息、工具與已知／未知結果摘要 |
| `skill_health_report()` | 活躍技能的歷史 confidence、usage_count、success_rate、tags，依 confidence 排序 |
| `failure_summary()` | 只計已知失敗，另外列 unknown_outcomes |
| `tool_success_rate()` | 以已知 outcome 作分母；全未知工具的 rate 為 None |

`loom reflect --session ID` 顯示報告；未指定 session 時只顯示技能 health。
來源採**整批擇一**，不按時間混併：預設使用 session_log；
明確指定 `--legacy-episodic` 且整個 session 的 log 沒有任何已知工具 outcome 時，
才以可取得的 legacy episodic 替代。較新的 unknown row 不會蓋過較舊的已知 log outcome 而啟動 fallback。
未知 outcome 不硬算失敗；skill_health_report 讀歷史快照，不代表自動評分 producer 已恢復。

此 API 不再驅動 TaskReflector、CounterFactual、自我診斷技能演化或 session-end confidence 更新。
技能週報的現行角色見[技能](10-Skill-Genome.md)。
