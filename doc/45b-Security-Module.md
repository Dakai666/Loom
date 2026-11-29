# Security：命令檢查與寫入上下文

## Shell 檢查

`loom/core/security/command_scanner.py:CommandScanner` 對命令字串作 pattern 掃描，
攔截或警告 pipe-to-shell、反向 shell、編碼 payload、敏感環境變數外送等常見形狀。
`self_termination_guard.py:SelfTerminationGuard` 專注於終止 Loom 自身程序與部分持久化模式；
不把一般 kill 命令全部視為自我終止。

共用 `GuardVerdict` 回傳 is_blocked、description 等資訊，
native run_bash 在 `loom/platform/cli/tools.py` 使用這些檢查。
這些 pattern 是 tripwire 與審計訊號；不是可隔離任意混淆 shell 或腳本的安全邊界。
真正 OS 級限制見[Sandbox](55-Sandbox-Runtime.md)。

## 讀取與覆寫

`loom/core/harness/middleware.py:LegitimacyGuardMiddleware` 與
`loom/core/infra/file_permissions.py` 管理讀取／探測快照，
`loom/platform/cli/tools.py` 的 write_file 在實際寫入前再次核對。

新建路徑可透過 probe_file 或 read_file（不存在結果）建立上下文；
覆寫既有檔案必須先在本 session 讀內容，且之後 bytes 未變。
只列父目錄不等於讀過該檔，對存在檔案只 probe 也不等於看過內容。
寫入端 recheck 可發現讀取後被別人修改，拒絕時應重新讀取再評估。

這是協調原生檔案工具的 guard，不是檔案系統 transaction；
shell 與可信腳本的內部寫入不因此自動取得相同保證。

## Hard guards 與外部輸入

`loom/core/harness/approval.py:hard_boundary` 檢查 workspace、secret、
控制／政策檔及 skill guard 等風險，所有 permission_mode 都保留。
技能 checks 的完整性與原生寫入後的人工 retrust 另見[技能信任](10-Skill-Genome.md)。

`loom/autonomy/input_trust.py` 列外部家具可用的第一方工具，
runtime 的 `external_call_allowed` 再驗證實際 executor 與有界 journal_append。
政策缺席、驗證例外或非第一方實作不會自動放行；
外部文字也不能把開放時段變成可自由派發子代理的本地回合。
來源與入口差異見[節律與房間](59-節律與房間.md)。
