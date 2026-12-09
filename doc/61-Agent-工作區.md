# Agent 工作區

Loom Agent 的身分、設定與金鑰放在自己的工作區，不放在程式碼 checkout 裡，
也不看啟動時的 cwd（#702 S1）。從任何資料夾啟動 CLI、Discord daemon，
或日後的 Orca bot，讀到的都是同一份 `SOUL.md`、`loom.toml`、`.env`。

## 位置

| 來源 | 路徑 |
|---|---|
| 預設 | `~/.loom/workspace/` |
| 覆寫 | 環境變數 `LOOM_WORKSPACE`（唯一的覆寫方式） |

`loom workspace path` 會印出目前的工作區路徑。程式碼只從
`loom/core/agent_workspace.py:agent_workspace()` 取這個路徑（用到時才算，不在 import 時快取）。

選 `~/.loom/workspace/` 而不是 `~/.loom/`：`~/.loom/` 還放著記憶與 ledger
資料庫、OAuth token（`chatgpt-auth.json`、`auth.json`）和技能信任紀錄。
下一片要讓她的 shell 在工作區內放行，工作區不能把這些一起包進去。
覆寫用環境變數，不用 `loom.toml` 的 key，因為 `loom.toml` 本身就在工作區裡。

## 兩個根

| 根 | 是什麼 | 誰用 |
|---|---|---|
| Agent 工作區 | Loom Agent 自己的檔案 | `load_loom_config`、`_load_env`、`PromptStack`（SOUL／Agent）、技能掃描第一順位 |
| Session workspace（`LoomSession.workspace`） | 這次工作的專案，等於啟動時的 cwd | 檔案工具的相對路徑、`run_bash` 的 cwd、approval、技能 allows |

檔案工具可以用**絕對路徑**碰到 agent 工作區（例如改 `Agent.md`），相對路徑一律指 session workspace。
這沒有擴大可觸及的範圍：搬家前這些檔案本來就在 session workspace 裡。
approval 仍把 agent 工作區當成 session workspace 以外的地方，照樣會詢問。
系統提示會告訴她工作區在哪裡。

## 內容（S1）

| 路徑 | 說明 |
|---|---|
| `SOUL.md`、`Agent.md`（含 `*.bak*`） | 身分層；`[identity]` 的相對路徑在工作區內解析 |
| `loom.toml`（含 `*.bak*`） | 執行設定；所有 `--config` 的預設值 |
| `.env` | 金鑰；不再讀 cwd 或 checkout 的 `.env`，專案自己的 `.env` 蓋不掉她的 |
| `_archive/`、`backups/` | 她的封存與設定備份 |
| `skills/`（可選） | 她自己的技能，掃描順序第一 |

`[identity]` 的 `personality`／`personalities_dir` 仍相對 checkout 解析：內附的人格
和本地塔羅技能改寫的人格都在 `personalities/`，等本地技能搬家時一起處理。

### 技能掃描順序

同名時第一個找到的勝出（`skill_roots()`）：

1. `<agent 工作區>/skills/`：她自己的技能
2. `<Loom checkout>/skills/`：內附技能，以及還沒搬家的本地技能
3. `~/.loom/skills/`：跨 agent 共用的使用者層技能

啟動 cwd 底下的 `skills/` 不再被掃描：別的專案的技能不是她的。

### 技能信任紀錄

`~/.loom/skill_hashes/` 的紀錄 key 是「根的標籤＋根內的相對路徑」，例如
`workspace:pet-cat/checks.py`、`repo:news-aggregator/checks.py`。
工作區或 checkout 換位置時，信任會跟著走。在不同根或根以外的同名副本，各有各的紀錄（#700）。
舊版以絕對路徑當 key 的紀錄，第一次載入時若 hash 相符就會自動複製到新的 key。
技能跨根搬家（repo → 工作區）時，用 `skill_checks.carry_trust(old, new)` 把紀錄帶過去。

## 還留在 checkout 的東西（下一片）

活動是透過 session workspace 的相對路徑、grant 或技能 `allows` 碰到這些檔案的
（例如 `python3 skills/pet-cat/pet.py`、`news/current`、`autonomy/circadian/dreams`）。
approval 也會把 session workspace 以外的路徑當硬邊界。所以這些要等下一片一起搬。
下一片會讓 approval 認得 agent 工作區，並決定 `run_bash` 的 cwd：

- `autonomy/schedules.toml`、`autonomy/circadian/`（rhythm、room、daily_weave、journal、dreams、proposals）
- 本地技能（gitignore 的 `skills/*`）與 `personalities/` 的本地人格
- `news/`、`outputs/`、`diary/`、`reading/`、`tmp/`、`.discord_downloads/`
- room.toml 家具指令的 cwd

daemon 現在從 cwd 的 `autonomy/schedules.toml` 讀排程，跟 rhythm／room 一致，
不再跟著 `loom.toml` 所在的資料夾走。

## 搬家

一次性指令，先停掉 Loom（CLI、Discord daemon）：

~~~bash
loom workspace migrate            # dry run：列出會搬的項目
loom workspace migrate --apply    # 先備份，再搬
~~~

- 來源預設是 Loom 執行時所在的 checkout，可用 `--source` 指定。
- 目的地已有同名檔案時，直接停止，任何東西都不會動。
- `--apply` 先把所有要搬的項目複製到 `~/.loom/backups/workspace-migrate-<時間>/`，再搬進工作區（保留權限，`.env` 仍是 600）。
- 重跑時已沒有東西可搬，什麼也不做。

新安裝：`mkdir -p ~/.loom/workspace`，把 `loom.toml.example`、`SOUL.md.example`、
`Agent.md.example` 複製進去並去掉 `.example`。`.env` 也放在同一個地方。
