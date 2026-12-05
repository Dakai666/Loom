# 自主引擎與排程

## 設定與流程

`loom/autonomy/daemon.py:AutonomyDaemon` 組裝 TriggerEvaluator、ActionPlanner、
通知與執行路徑。`loom.toml` 的 `[autonomy] enabled` 管引擎姿態；
工作項目從 workspace 的 `autonomy/schedules.toml` 讀取，
不是 `[[autonomy.schedules]]`。

`schedules.py:load_schedules` 讀取 `[[schedules]]`、`[[triggers]]`；
缺檔或壞 TOML 回空清單，個別錯誤技能邊界只拒絕該項。
授權欄位由 `permission_fields.py` 與 `skill_allows.py` 解析。
範本在 `autonomy/schedules.example.toml`。
`notify_thread` 是 schedule／event trigger 的結果與確認投遞 thread ID，預設 0 使用 notifier 的預設通道；
由 daemon.py 轉為 notify_thread_id 傳入 planner context，不等同 chime 的 target.id。

`triggers.py` 定義 cron、event、condition，`evaluator.py` 處理觸發判斷。
cron 是五欄 UTC；event 由具名事件與 emit 路徑觸發。
`planner.py:ActionPlanner.handle` 將 disabled → SKIP、
safe → EXECUTE、guarded 且 notify → NOTIFY、guarded 不 notify → EXECUTE、critical → HOLD。
這是工作項目的入口確認，個別工具仍走 harness。

## Schedule 範例

news-aggregator 與 memory-housekeeping 都是 repo 追蹤的公開技能，位於 `skills/`；
wheel 的 packages 僅含 loom，部署獨立 workspace 時仍須複製需要的技能與資源。
以下節錄 news-aggregator 的能力；啟用後會抓取網路並寫報告，
cron `0 1 * * *` 是 UTC 01:00，不是本地 01:00。

~~~toml
[[schedules]]
name = "morning_briefing"
cron = "0 1 * * *"
intent = "先載入 news-aggregator，依技能抓取晨報，寫入當日 briefing。"
trust_level = "safe"
notify = false
skills = ["news-aggregator"]
allowed_tools = ["write_file"]
scope_grants = [
  { resource = "exec", action = "execute", selector = "python3 skills/news-aggregator/scripts/fetch_news.py", constraints = { absolute_paths = "deny" } },
  { resource = "path", action = "write", selector = "news/current" },
]
attach_outputs = ["news/current/*/*.md"]
~~~

明列 scope_grants 會**取代**技能推導值；此例不包含 archive_news 的 exec，
因此不能同回合假設已獲歸檔能力。省略 scope_grants 才沿用技能完整範圍。
allowed_tools 不授權 run_bash，exec grant 才限制命令形狀。
回合結束撤回本工作項目的暫時宣告及 grants。

## 既有排程設定核對

需要固定能力邊界的活動，可在 workspace 的 SKILL.md 宣告 allows，再用 schedule 的 `skills = [...]` 引用。
保留舊 scope_grants、沒有 skills 的 schedule，若有非空 `legacy_reason`，載入提示為 INFO；
沒有理由仍為 WARNING。理由只說明相容例外，不新增授權，也不能與 skills 同用。
明列 scope_grants 只可收窄技能聯集；不要把舊 grant 追加到推導結果旁而放寬。

rhythm 無 skills 是正式開放時段，其 scope_grants／legacy_reason 忽略，不能套用上述 schedule 提醒；
有 skills 的 rhythm 才採綁定能力契約，見[節律與房間](59-節律與房間.md)。
來源：`loom/autonomy/skill_allows.py:activity_permission_fields`、`loom/autonomy/schedules.py`。

## Chime 與 target

預設 mode 為 `independent`，建立自主 session，再由 NotificationRouter 回報。
`mode = "chime"` 則送到已載入的 Discord thread session：

~~~toml
[[schedules]]
name = "briefing_followup"
cron = "30 1 * * *"
intent = "讀取既有晨報，接續討論。"
trust_level = "safe"
notify = false
skills = ["news-aggregator"]
allowed_tools = []
scope_grants = []
mode = "chime"

[schedules.target]
type = "discord_thread"
id = "REPLACE_WITH_THREAD_ID"
fallback = "skip"
~~~

target.id 必須換成實際已載入 thread；此例清空 grants，只用讀取路徑。
skills、allowed_tools、scope_grants、attach_outputs 等 schedule 欄位必須放在
`[schedules.target]` **之前**，否則 TOML 會把它們放進 target table。
load_schedules 會拒絕錯放的 target.skills，不靜默當成 legacy。

chime 必須與 Discord bot 同一事件迴圈；cold thread 不自動 resume。
fallback 可選 skip 或 independent，後者回到獨立執行；
`system_chime` 包裝攜帶 schedule 與 fired_at。
來源：`loom/autonomy/chime.py`、daemon.py、`loom/platform/discord/bot.py`。

## 記憶維護範例的邊界

原維護模板的核心能力是報告目錄的 write prefix：

~~~yaml
allows:
  write:
    - outputs/self_check
~~~

這只是 SKILL.md 片段；完整公開技能是 `skills/memory-housekeeping/SKILL.md`。
要在活動寫 skills 引用，部署的 workspace 必須有完整有效的技能；repo checkout 已追蹤此技能，單獨安裝 wheel 不會附帶。
流程依序為 memory_health(view="corpus")、memory_prune(dry_run=true)，
需要清理且在授權內才 dry_run=false，最後寫報告。
普查存 snapshot、prune 可能刪資料；allows.write 不授權或隔離 DB 內部效果。

## 竄改偵測與迴圈監督

`loom/autonomy/daemon.py:_check_config_integrity` 對解析後的 schedule registry 算 hash，
與使用者 home 下的 `.loom/schedules.hash` 比對。首次載入記錄；不同時 warning 並更新 hash，
load_config 仍繼續執行。I/O 錯誤也 warning 後 fail-open；
這是變動偵測與審計提示，不是阻止所有未核准變更的強制閘門。

`AutonomyDaemon.start` 同時監督 evaluator、memory maintenance、dream 與 consolidation loops。
daemon 未 stop 而個別 loop 返回、拋錯或內部取消時，記錄後依該 loop 的 backoff 重啟：
5 秒起算、指數增加至最多 300 秒；正常存活至少 300 秒後重設失敗計數。
不同 loop 的等待互不阻塞；stop 以共用 abort signal 取消並收尾。

`_one_dream_at_a_time` 使用 consolidation.py 的 memory_rewrite_lock，
序列化 convergent 與 distill 的記憶改寫 pass，避免同一 session connection 同時改寫。

## 執行紀錄與日常節律

`history.py` 的 trigger_history 負責重啟去重；`fire_record.py` 另寫 trigger_fire ledger outcome，區分 completed、partial、failed、cancelled、skipped、spawned、delivered 與 missed；
turn 正常結束但有工具呼叫失敗（例如技能腳本 exit 1）記為 partial，reason 列出失敗的工具（`tool_failed:run_bash`）；
不能把 daemon 重啟解讀為所有錯過工作都會無條件重播。
`attach_outputs` 以 workspace-relative glob 選擇這輪更新的產物，交由 notifier 投遞。

節律、開放時段與家具另見[節律與房間](59-節律與房間.md)；
dream 排程與 execute gates 見[記憶維護](08-Memory-概述.md)。
