# 設定與環境變數

## 載入位置

`loom/core/config.py:load_loom_config` 只讀 agent 工作區的 `loom.toml`
（`loom_config_path()`，預設 `~/.loom/workspace/loom.toml`），缺檔回空 dict。
`loom/core/session_support.py:_load_env` 只讀 agent 工作區的 `.env`；
cwd 與 checkout 的 `loom.toml`／`.env` 都不讀。見 [Agent 工作區](61-Agent-工作區.md)。
不同入口的 CLI 參數可能覆蓋設定，尤其 --db 的 decorator 預設；
不能只看範例就推定所有命令都消費相同鍵。

`loom.toml.example` 是完整起點，以下只列現行 consumer 已讀取的重點鍵。
不要把範例中的保留欄位、舊註解或未實作規劃當有效行為。

## 基本 session 與模型

~~~toml
[identity]
soul = "SOUL.md"
agent = "Agent.md"
personality = ""
personalities_dir = "personalities"

[cognition]
default_model = "claude-sonnet-4-6"

[cognition.tiers]
1 = "minimax-m3.1-flash"
2 = "deepseek-v4-pro"
default_tier = 1
reminder_after_turns = 10

[harness]
strict_sandbox = false
mask_age_turns = 20

[ledger]
enabled = true
~~~

這是形狀範例，tier 模型各自仍需 credentials。
`[cognition] fallback_model` 是額度備援，
reasoning_effort 是支援模型的預設 effort；
review_model 選自動核准分類器的模型，允許的 provider 前綴由
`loom/core/harness/approval.py:review_model`／`plan_model_chat` 驗證。

`[providers.<name>]` 的 base_url、default_model 與 provider 專屬鍵，
實際由 `loom/core/session.py:build_router` 決定；不保證所有 provider 共用同一 schema。
ChatGPT、Codex、xAI 與本地服務見[模型](13-Cognition-概述.md)。

harness.mask_age_turns 管舊工具結果的上下文 mask；strict_sandbox 管 shell 的 cwd 與舊工作區保護，
不是 OS sandbox。permission_mode 沒有 TOML key，改用 --mode 或 /mode。
來源：session.py 建構與[授權模式](58-授權模式與技能邊界.md)。

## 記憶

| 區段 | 目前讀取的重點鍵 | Consumer |
|---|---|---|
| memory | db_path | session.py、CLI 大夢入口 |
| memory.documents | collections | `loom/core/memory/documents.py:collections_from_config` |
| memory.governance | admission_threshold、semantic_decay_threshold、dup_window_days、dup_lookback_limit、dup_similarity_threshold、semantic_dup_window_days | `loom/core/memory/governance.py` |
| memory.lifecycle | enabled、interval_hours、min_gap_minutes、threshold | `loom/autonomy/maintenance.py`、`loom/core/memory/lifecycle.py` |
| memory.attention | enabled | session.py、`loom/core/memory/attention.py` |
| memory.distill_dream | enabled、interval_hours、execute、max_neighbourhoods、min_similarity、corpus_limit | `loom/autonomy/daemon.py`、`loom/core/cognition/distillation.py` |
| memory.consolidation_dream | enabled、interval_days、execute、corpus_limit、max_clusters、max_review_clusters | daemon.py、`loom/core/cognition/consolidation.py` |
| embeddings | provider、base_url、model、api_key_env；Ollama 的 num_ctx | session.py、`loom/core/memory/embeddings.py` |

execute 是寫入許可，enabled 是排程是否執行，不能互換；
distill 的 execute 僅 literal true 啟用。
memory.documents 的範例與同步限制見[召回](11-Memory-Search.md)。

## 平台、自主與安全

| 區段 | 作用與來源 |
|---|---|
| autonomy.enabled | 引擎開關；`loom/autonomy/daemon.py` |
| autonomy.circadian | enabled、timezone、start、sleep、session_prefix；`circadian/lifecycle.py` |
| task_write.discord_reminder | Discord 清單提示；`loom/platform/discord/middleware.py` |
| telemetry | enabled、persist_interval、dimensions；session.py 與 infra/telemetry.py |
| cli.transient_hints | CLI hint 呈現；`loom/platform/cli/main.py` |
| security.sandbox | backend 與 allow/deny lists、profiles；`loom/core/security/sandbox_runtime.py` |
| mcp.servers | transport、trust_level、tool_effects；`loom/extensibility/mcp_client.py` |

工作表放 `autonomy/schedules.toml` 的 schedules／triggers，
節律放 `autonomy/circadian/rhythm.toml` 的 anchors，
家具放 `autonomy/circadian/room.toml`。
格式見[排程](19-Autonomy-概述.md)、[節律](59-節律與房間.md)與[MCP](31b-MCP-Server-實作.md)。

舊 plugins／adapter／adapters 根鍵只 warning，不載入。
telemetry.retention_days 在範例是保留欄位，不能宣稱目前會自動清除。
memory.skill_deprecation_threshold 在目前 consumer 沒有讀取，不能當成有效調校鍵。
舊 `[reflection]` 自動反思／技能診斷與演化設定不能開回 TaskReflector、CounterFactual、SkillMutator 或 SkillPromoter。
現行 ReflectionAPI 與 loom reflect 是唯讀介面，仍可使用，見[回顧](13-Cognition-概述.md)。
prediction、Plugin 與 TUI 的舊設定也不會恢復已退役功能。

## 其他現行設定

| 區段 | 重點鍵與語意 | Consumer 來源 |
|---|---|---|
| timezone | user：使用者時區；缺值／無效時回 UTC | `loom/core/timezone.py:_ensure_user_zone`、`_load_timezone_config` |
| notify.discord | webhook_url、rest_api_url、username：獨立 autonomy CLI 的 Discord webhook notifier | `loom/platform/cli/main.py:_autonomy_start` |
| tools.image | enabled、default_provider；目前支援 openai | `loom/core/session.py:LoomSession.start` |
| tools.image.openai | enabled（預設 true）、model（gpt-image-2）、auth_mode（auto） | 同上，make_openai_image_generation_tool 組裝 |
| tools.tts | enabled、default_provider；目前支援 xai | `loom/core/session.py:LoomSession.start` |
| tools.tts.xai | enabled、voice_id、language、format、auth_mode、sample_rate、bit_rate | 同上，make_xai_tts_tool 組裝 |
| cognition.context_window_overrides | 模型名 → 正整數 context window，精確且區分大小寫；優先於 provider 與全域 ceiling | `loom/core/session_support.py:_resolve_context_window` |
| cognition.output_max_tokens_overrides | 模型名 → output cap，精確且區分大小寫；優先於全域 output_max_tokens 與 provider native limit | `loom/core/session_support.py:_resolve_output_max_tokens` |
| harness | reasoning_continuation：auto（預設）或 off；零工具且 max_tokens 中止時是否嘗試延續，仍有回合次數上限 | `loom/core/session.py` 的建構及 reasoning continuation 路徑 |
| telemetry | dimensions：指定啟用的維度清單；缺值或空清單回 DEFAULT_DIMENSIONS | `loom/core/session.py` 建構與 `loom/core/infra/telemetry.py` |
| memory.governance | semantic_dup_window_days：embedding 重複檢查時間窗；預設 None 為全庫，lexical 另用 dup_window_days | `loom/core/memory/governance.py:MemoryGovernor` |

全域 `[cognition] context_window` 只對 provider native window 作上限，output_max_tokens 則取代 native output cap；
兩個 overrides 的優先序與驗證不同，不能用未讀取的 max_tokens 鍵代替。
notify.discord 的 webhook_url 優先序為 .env、process environment、TOML；
rest_api_url 優先 TOML，再讀 .env 的 LOOM_API_URL。

## 環境變數

| 變數 | 使用處 |
|---|---|
| ANTHROPIC_API_KEY | AnthropicProvider 註冊 |
| MINIMAX_API_KEY | MiniMaxProvider 註冊 |
| OPENAI_API_KEY | OpenAI API provider；不等同 ChatGPT plan 登入 |
| OPENROUTER_API_KEY | OpenRouterProvider |
| OPENCODE_API_KEY | OpenCode Go provider |
| DEEPSEEK_API_KEY | DeepSeekProvider |
| OLLAMA_BASE_URL、LMSTUDIO_BASE_URL | 本地模型服務 |
| BRAVE_SEARCH_KEY | native web_search 註冊 |
| DISCORD_BOT_TOKEN、DISCORD_CHANNEL_ID、DISCORD_USER_ID | Discord 啟動與 allowlist |
| DISCORD_NEWS_FORUM_ID | 論壇工具註冊 |
| DISCORD_WEBHOOK_URL | 獨立 autonomy CLI 的 Discord webhook notifier，.env 優先於 process environment |
| LOOM_API_URL | 同一 notifier 的 REST API callback URL；由 .env 讀取，TOML rest_api_url 優先 |
| LOOM_HOME | ChatGPT credential store 的 root；不是所有 Loom 資料路徑的統一 override |

provider keys 由 build_router 讀取；Discord 由 main.py 與 platform/discord/ 讀取；
LOOM_HOME 的範圍以 chatgpt_auth.default_auth_path 為準。
token 不應直接寫入公共文件或 MCP headers 範例；MCP 可用環境變數插值。
