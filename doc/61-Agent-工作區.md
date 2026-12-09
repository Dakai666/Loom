# Agent 工作區（她的家）

Loom Agent 的身分、設定、金鑰，以及她的生活（作息、排程、日誌、織程、新聞、本地技能），
都放在自己的工作區，不放在程式碼 checkout 裡，也不看啟動時的 cwd（#702 S1、S1b）。
從任何資料夾啟動 CLI、Discord daemon，或日後的 Orca bot，讀到的都是同一個家。

## 位置

| 來源 | 路徑 |
|---|---|
| 預設 | `~/.loom/workspace/` |
| 覆寫 | 環境變數 `LOOM_WORKSPACE`（唯一的覆寫方式） |

`loom workspace path` 會印出目前的工作區路徑。程式碼只從
`loom/core/agent_workspace.py:agent_workspace()` 取這個路徑（用到時才算，不在 import 時快取）。

選 `~/.loom/workspace/` 而不是 `~/.loom/`：`~/.loom/` 還放著記憶與 ledger
資料庫、OAuth token（`chatgpt-auth.json`、`auth.json`）和技能信任紀錄。
她的 shell 在家裡放行（見下），家不能把這些一起包進去。
覆寫用環境變數，不用 `loom.toml` 的 key，因為 `loom.toml` 本身就在工作區裡。

## 兩個根，回合決定基準

| 根 | 是什麼 |
|---|---|
| 家（`agent_workspace()`） | Loom Agent 自己的檔案與生活 |
| Session workspace（`LoomSession.workspace`） | 這次工作的專案，等於啟動時的 cwd |

**回合的基準**（`agent_workspace.turn_base(origin, session_workspace)`）：

| 回合 | 基準 |
|---|---|
| 生活回合：`origin` 是 `chime`（作息錨點、房間喚醒）或 `autonomy`（排程） | 家 |
| 其他回合：CLI、Discord 對話、subagent | session workspace |

基準就是這個回合的相對路徑落點：檔案工具、`run_bash` 的 cwd、`write_file` 的 grant
selector、approval、Discord 附檔，全部一致。家還不存在時（新安裝、測試）生活回合
也留在 session workspace。

- 兩個根都算「裡面」：approval 不把家判成 `outside_workspace`；檔案工具的**絕對路徑**
  在兩個根裡都會照原樣使用（生活回合要讀專案、對話回合要碰家，都用絕對路徑）。
- 她的 schedules、rhythm、技能都寫相對路徑（`news/current/…`、`python3 skills/pet-cat/pet.py`），
  生活回合以家為基準，所以搬家後這些文字**不用改**。
- 系統提示會告訴她家在哪裡、生活回合在家裡跑。

## 家裡的 shell

DK 的原則：「她在自己家裡用 bash 都沒問題，碰到程式碼或外面才擋。」
（`approval.home_shell`）

一個指令的每一段都符合下面條件時，直接放行（無人值守也放行，不問 Luna）：

- 每個路徑（字面與解析後、glob 展開後）都在家裡；`cd` 只能 `&&` 接續。
- 程式是規則認得的：讀檔類（`cat`、`ls`、`grep`、`find`、`head`、`sed -n`、`jq`…）、
  `mkdir`、`cp`、`mv`、`rm`、`rmdir`、`touch`、`tee`，以及重導向寫檔。

家裡仍然擋（照現行規則，無人值守時跳過）：

| 什麼 | 為什麼 |
|---|---|
| `.env`、其他隱藏路徑、credential 名稱或內容 | 金鑰；`.env` 另外在 srt sandbox 的 `denyRead` |
| `*.toml`（`loom.toml`、`schedules.toml`、`room.toml`…；個人 `rhythm.toml` 例外） | 授權與排程的 policy |
| `SOUL.md`、`Agent.md`、`AGENTS.md`、`CLAUDE.md`、`SKILL.md` | 控制她行為的文件 |
| `skills/` 底下任何東西 | 技能的程式、`allows`、checks：exec grant 會執行它們 |
| 含上述任何一個的資料夾（`rm -r`、`mv`）、家本身 | 同上 |
| 直譯器或腳本（`python3 x.py`、`sh x.sh`）、`ln` | 她能在家寫檔，寫完再執行就繞過所有 guard；技能腳本照舊靠 `allows.exec` grant |

碰到家以外（repo 程式碼、`~/.loom` 的資料庫與 token、`/tmp`…）完全照現行規則：
讀取在 session workspace 裡照舊放行，寫入、刪除、對外照舊詢問或跳過。

個人內容的 auto-allow（`write_file`）也改成認家裡的路徑：
`<家>/autonomy/circadian/journal/`、`daily_weave/`、`daily_weave.md`，以及
`<家>/autonomy/circadian/rhythm.toml`（必須字面與解析後都是這個檔）。
專案裡同名的檔案不再算她的個人內容。

srt sandbox：`allowWrite` 一律加上家（生活回合要寫得進去），`denyRead` 一律加上 `<家>/.env`。

## 內容

| 路徑 | 說明 |
|---|---|
| `SOUL.md`、`Agent.md`（含 `*.bak*`） | 身分層；`[identity]` 的相對路徑在家裡解析 |
| `loom.toml`（含 `*.bak*`） | 執行設定；所有 `--config` 的預設值 |
| `.env` | 金鑰；不讀 cwd 或 checkout 的 `.env` |
| `_archive/`、`backups/` | 她的封存與設定備份 |
| `autonomy/schedules.toml` | 排程登記；daemon 從家裡讀，不看 cwd |
| `autonomy/circadian/{rhythm,room}.toml` | 作息與房間 |
| `autonomy/circadian/{daily_weave.md,daily_weave/,journal/,dreams/,proposals/}` | 織程、日誌、夢、提案；harness 的預設路徑都在家 |
| `skills/` | 她的本地技能，掃描順序第一 |
| `personalities/` | 她的人格（塔羅技能每天改寫的那份）；內附人格留在 checkout |
| `news/`、`outputs/`、`diary/`、`reading/` | 晨報、自我檢查與文件、日記、閱讀；`[memory.documents]` 的 collection 也以家為根 |

`loom skill weekly` 的相對 `--output-dir`、`loom memory big-dream` 的夢報告、
`news-aggregator` 的 `archive_news.py`，都寫到家裡。

`[identity]` 的 `personality`：相對路徑若在家裡找得到就用家裡的，否則用 checkout 的；
`/personality` 的清單先列家裡的 `personalities/`，再列內附的。

### 技能掃描順序

同名時第一個找到的勝出（`skill_roots()`）：

1. `<家>/skills/`：她自己的技能
2. `<Loom checkout>/skills/`：內附技能（git 追蹤的）
3. `~/.loom/skills/`：跨 agent 共用的使用者層技能

啟動 cwd 底下的 `skills/` 不被掃描：別的專案的技能不是她的。

### 技能路徑跨根解析

`skills/<名字>/…` 是技能檔案與位置無關的名字。`run_bash` 與房間家具的指令裡，
**腳本位置**（`argv[0]`，或 `python`／`python3` 後的第一個字）若是這種寫法、
而目前 cwd 底下沒有這個技能，就照技能掃描順序換成它實際所在的絕對路徑再執行
（`agent_workspace.resolve_skill_command`）。只改腳本位置；串接、重導向的指令不改。

- 生活回合在家裡跑內附的 `news-aggregator`（還在 checkout）照樣可以。
- Discord 對話（cwd＝checkout）叫 `python3 skills/pet-cat/pet.py status` 也找得到家裡的喵吉。
- grant、approval、技能 checks.py 看到的都是原本的相對寫法，所以 `allows.exec`、
  rhythm 的 `scope_grants`、#731 的白名單都不用改寫。

技能 `allows` 也跨根：`read_skill_allows(name, workspace)` 先找 `workspace/skills/<name>`，
再照技能掃描順序找；`allows.exec` 的腳本以技能實際所在的根檢查，`allows.write`
相對於活動的基準（家）。open-slot 的 allows 認的是技能掃描順序找到的那個技能。

### 技能信任紀錄

`~/.loom/skill_hashes/` 的紀錄 key 是「根的標籤＋根內的相對路徑」，例如
`workspace:pet-cat/checks.py`、`repo:news-aggregator/checks.py`。
工作區或 checkout 換位置時，信任會跟著走。在不同根或根以外的同名副本，各有各的紀錄（#700）。
舊版以絕對路徑當 key 的紀錄，第一次載入時若 hash 相符就會自動複製到新的 key。
技能跨根搬家（repo → 家）時，`loom workspace migrate` 用 `skill_checks.carry_trust(old, new)`
把每個 `.py` 的紀錄帶過去；搬完的技能不需要重新核准，之後被改過仍會被擋。

## 搬家

一次性指令。**先停掉 Loom**（CLI、Discord daemon）：

~~~bash
loom workspace migrate            # dry run：列出會搬的項目與要檢查的引用
loom workspace migrate --apply    # 先備份，再搬
loom workspace verify             # 搬完核對
~~~

- 來源預設是 Loom 執行時所在的 checkout，可用 `--source` 指定。
- 會搬：S1 的身分／設定／金鑰；`autonomy/` 與 `autonomy/circadian/` 底下未被追蹤的項目
  （`*.example*` 留在 repo）；git 未追蹤的 `skills/*` 與 `personalities/*`；
  `news/`、`outputs/`、`diary/`、`reading/`。checkout 不是 git repo 時，技能與人格不搬（分不出內附與本地）。
- 不搬：程式（`loom/`、`tests/`、`scripts/`、`mcp_servers/`、`dist/`…）、資料庫（`*.db*`）、`tmp/`、內附技能。
- 是**移動**：搬完舊位置不留副本，同一天的日誌只有一份。
- 目的地已有同名檔案時，直接停止，任何東西都不會動。
- 偵測到 Loom daemon 或 `loom chat` 還在跑時，`--apply` 拒絕執行。
- `--apply` 先把要搬的項目依原本的相對路徑複製到 `~/.loom/backups/workspace-migrate-<時間>/`，
  再把每個本地技能的信任紀錄帶到新位置，然後搬，最後改寫引用。
- 引用（schedules／rhythm／room／搬過去的 SKILL.md）：
  - 指向 checkout 舊位置的**絕對路徑**：自動改寫成家的路徑（原檔在備份裡）。
  - 生活回合在家裡會找不到的**相對路徑**（第一段只存在 checkout，`skills/<名字>` 除外）：列出來人工確認。
- 重跑時沒有東西可搬，什麼也不做。

`loom workspace verify` 檢查：關鍵檔在家裡、舊位置沒有殘留、日誌只在一處且每天一個檔
（列出沒有日誌的日子）、`~/.loom/pursuits` 與 `~/.loom/memory.db` 還在、
家裡的 `SOUL.md`／`Agent.md` 不是空的也不是內附範本、每個本地技能的 checks 信任仍然有效。
有任何失敗就以 1 結束。

新安裝：`mkdir -p ~/.loom/workspace`，把 `loom.toml.example`、`SOUL.md.example`、
`Agent.md.example` 複製進去並去掉 `.example`；`autonomy/` 的 `*.example*` 也複製到
`~/.loom/workspace/autonomy/` 對應位置。`.env` 也放在同一個地方。
