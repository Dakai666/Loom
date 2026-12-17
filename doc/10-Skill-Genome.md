# 技能載入與信任

## 發現與載入

`loom/core/session.py:_auto_import_skills` 依 `loom/core/agent_workspace.py:skill_roots()` 的順序掃描 SKILL.md，同名時第一個勝出：agent 工作區 `skills/` → checkout `skills/` → `~/.loom/skills/`。結果用來建立 catalog 與程序記憶 metadata。檢查模組的信任紀錄以「根＋相對路徑」為 key，見 [Agent 工作區](61-Agent-工作區.md)。
`loom/platform/cli/skill_tools.py` 提供 `load_skill`、`unload_skill` 與 `skill_review`；
完整技能本文按需載入，不把每份全文都塞入初始 system prompt。

`loom/core/memory/procedural.py:SkillGenome` 保留 name、body、version、tags、
precondition_check_refs 與 model_tier。confidence、success_rate、usage_count 是歷史快照；
不能把這些 reader 描述為仍在自動更新 EMA、自我演化或自動產生新技能。

技能檔基本形狀：

~~~yaml
---
name: news-aggregator
description: 新聞抓取與 briefing 工作流
model_tier: 1
precondition_checks:
  - ref: checks.scripts_only_bash
    applies_to: [run_bash]
    description: 限制為技能腳本呼叫
allows:
  exec:
    - python3 skills/news-aggregator/scripts/fetch_news.py
  write:
    - news/current
---
~~~

這是現有新聞技能的精簡節錄，非完整替代檔。
`allows` 是自主活動的能力邊界，`precondition_checks` 是工具執行前的 Python gates，兩者用途不同；
規則見[授權模式與技能邊界](58-授權模式與技能邊界.md)。

## checks 的首次核准與掛載

`SkillCheckManager` 位於 `loom/core/harness/skill_checks.py`。
每個 ref 為 `module.function`，解析本技能的 `module.py`，取得 callable，再掛到 applies_to 的 ToolDefinition.precondition_checks。

`skill_tools.py:_mount_skill_checks` 先查 semantic triple
`skill_checks:<name>`／`approved`；尚未核准時，有人值守才透過平台 confirm 顯示 refs 與目標工具。
無人值守載入仍可回傳技能本文，但不等待確認、不掛尚未核准的 checks；
後續 attended load 可以再問，不能只因全文已去重便略過核准。

預設載入新技能卸掉前一技能的 checks，`keep_existing=true` 才保留。
即使新技能沒有 checks，也會呼叫 activate，避免舊 checks 留在下一技能。
`unload_skill(name)` 依函式身分移除掛載，無 name 則列清單；session stop 呼叫 unmount_all。
開放時段的 grants 也隨相關卸載撤回，見[節律與房間](59-節律與房間.md)。

## SHA-256 信任紀錄

`resolve_callable` 在執行模組前先呼叫 `_verify_or_record_hash`：

| 狀態 | 行為 |
|---|---|
| 首次載入、沒有紀錄 | 計算模組 SHA-256 並記錄 |
| 紀錄與目前內容一致 | 允許解析 callable |
| 內容變更、hash 不符 | 照常載入並掛上 checks；log warning，紀錄改成新 hash（舊值存 `backups/`），`load_skill` 交給 session 寫一筆 ledger `skill_file_changed`（#740） |
| 驗證紀錄 I/O 等錯誤 | warning 後照常載入，不擋 |

#740 之前 hash 不符會拋 `SkillIntegrityError`、整組 checks 掛不上（#700 的 pet chime 就是這樣斷的）。
現在只留痕不擋：同一次變更只記一筆，之後的載入比對新 hash。

紀錄 root 是 `skill_checks.py` 的 `_HASH_DIR`（由使用者 home 加上 `.loom/skill_hashes`），不是 repo 內設定。
舊格式例如 `<skill>_checks.sha256` 只依技能目錄名；現行 `_record_path` 加入 resolved absolute module path 的 hash，
檔名形如 `<skill>_checks.<path-key>.sha256`，避免同名技能副本共用信任。
符合的 legacy record 可複製到該模組專屬紀錄。

人工經原生 write_file 確認修改可信 check module 時，
`trust_offer_for_write` 產生從既有可信 bytes 出發的 diff。
`retrust_approved_write` 只在實際寫入符合核准內容且舊紀錄仍一致時更新 hash；
模型自動核准、一般 grant 或無人值守不等同此人工 diff 核准。
`SkillCheckManager.refresh_hash` 也是可用的程式介面，應限人工 review 之後使用。

hash 驗證針對被 import 的 check module，不是整份 SKILL.md 或所有腳本簽章；
首次掛載核准、內容 hash 信任、allows 授權應分開理解。

## 使用觀察

`loom/core/skill_review/` 由 ledger 查詢技能 activation 與工具紀錄，產出結構觀察。
`loom skill weekly --no-write` 可選擇輸出到 stdout；預設會寫週報。
它不給技能自動評分、不產生 mutation 或 promotion；CLI 參數見[命令](33-CLI-命令.md)。
