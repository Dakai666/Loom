# Sandbox Runtime

## 啟用 OS 隔離

`loom/core/security/sandbox_runtime.py` 將 native run_bash 接到
`srt`；`loom/platform/cli/tools.py:make_run_bash_tool` 在建立時載入設定。
預設 backend 為 none，不啟動 srt。

~~~toml
[security.sandbox]
backend = "srt"
allow_write = ["."]
deny_read = [".env"]
allowed_domains = ["api.github.com"]
~~~

`srt_available` 檢查 PATH 上的 srt；指定 srt 而缺 binary 會報錯，不靜默降級。
程式提供的安裝提示為 `npm install -g @anthropic-ai/sandbox-runtime`。
實際平台支援依安裝的 srt 與系統而定，本文件不將未執行的平台驗證當通過。

## 欄位與路徑

SandboxSettings 支援 allow_read、deny_read、allow_write、deny_write、
allowed_domains、denied_domains、allowed_sockets、denied_sockets。
每項必須為字串清單，裸字串會拒絕；未知 backend 也拒絕。
`to_srt_json` 產生 filesystem、network、unixSockets 三個區段。
路徑 `.` 綁定 session workspace；設定解析支援使用者 home 展開，
公用文件範例仍應使用 repo-relative 路徑。

`write_settings_file` 以設定 payload hash 產生暫存 JSON，
`wrap_command` 轉為 `srt -s <settings> -c <command>`。
這是 runtime 寫入暫存檔的行為，不能拿來當無副作用的設定驗證。

## Profiles

~~~toml
[security.sandbox.profiles.github]
match_commands = ["gh"]
allowed_domains = ["api.github.com"]
~~~

run_bash 可用 sandbox_profile 選擇，或依首個 executable 的 match_commands 匹配；
同 command 不得同時匹配多個 profile。
profile 會合併 base lists，但啟用還需要本次呼叫具有
`sandbox_profile:use` requirement 與實際授權。
只在工具 args 填名稱不等於批准。

profile 的 `bypass_sandbox = true` 是明確 opt-out：獲准後該呼叫不包 srt。
它不是更寬的 allowlist，也不能對該呼叫承諾 OS 限制仍存在。
來源：sandbox_runtime.py 的 SandboxProfile、select_profile_for_command、
merged_with_profile；tools.py 的 _profile_authorized_for_call、_maybe_wrap。

## 與其他層的分工

`[harness] strict_sandbox` 主要是 shell 工作目錄及既有路徑保護，不等同 kernel-level confinement。
CommandScanner 是 pattern 訊號，allows.exec 是命令形狀邊界；
腳本內部效果要靠可信程式與實際 OS 限制管理。
見[Security](45b-Security-Module.md)與[授權模式](58-授權模式與技能邊界.md)。

## 子行程環境

run_bash（同步、async job、委派的 gh argv）與房間家具命令都以 `loom/core/infra/child_env.py` 的 `child_env()` 啟動：
Loom 所在環境的 `bin`（`sys.prefix/bin`）排在 PATH 最前，在 venv 內另設 `VIRTUAL_ENV` 指向它。
因此技能腳本的 `python3` 一律是 Loom 自己的直譯器，不論 daemon 從哪個 shell、有沒有 activate 啟動（#728）。
技能腳本不需自行調整 `sys.path`。
