# Discord 平台

## 啟動與身分範圍

安裝 `discord` extra，配置 DISCORD_BOT_TOKEN、DISCORD_CHANNEL_ID、DISCORD_USER_ID 後：

~~~bash
loom discord start
loom discord start --autonomy
~~~

`loom/platform/cli/main.py:discord_start` 支援 --token、可重複 --channel／--user、
--model、--db、--notify-channel、--autonomy-config、--autonomy-interval。
channel/user 可由環境變數取得；不要把個人 ID 寫入公用範例。

`loom/platform/discord/bot.py:LoomDiscordBot` 在允許範圍內處理訊息，
以 thread 管理 LoomSession、turn lock、串流輸出、確認及附件。
不同 speaker 的身分歸屬由平台帶入，不將外部文件文字視為操作者。

## 指令

Bot 的文字指令在 bot.py；Discord 原生 slash 在 commands.py 註冊，名稱有 `loom-` 前綴，
兩者不要混寫。例如文字 `/model` 對應原生 `/loom-model`，
文字 `/compact` 對應 `/loom-compact`。

常用文字指令：
`/help`、`/new`、`/sessions`、`/model`、`/tier`、
`/personality`、`/compact`、`/stop`、`/mode`。
文字指令的精確參數以 `loom/platform/discord/bot.py` 的 command dispatch 為準，原生 slash 以
`loom/platform/discord/commands.py` 為準；`loom/platform/command_catalog.py` 只提供跨前端 `/personality` 補全 helper。

`/mode safe|self|yolo` 是經 allowlisted operator 驗證的文字指令；
不是模型工具，也不是本地 loom.toml 欄位。
`/auto`、`/pause` 的相容回覆只提示退役，不恢復舊 name-level authorization。

## 平台工具與結果

`loom/platform/discord/tools.py` 提供 thread 的 send_discord_file、
send_discord_embed、send_discord_select、add_discord_reaction 等工具。
create_discord_forum_post、read_discord_forum 需要 DISCORD_NEWS_FORUM_ID。
一般模型工具與平台工具仍經 registry/harness，不直接免除授權。

串流、envelope、tool result 與 reasoning 呈現由 bot.py、embeds.py 與 interaction_language.py 管理。
`loom/platform/discord/middleware.py` 的 TaskWriteDiscordReminderMiddleware
可由 `[task_write] discord_reminder` 控制清單提醒。

## Autonomy 與 chime

--autonomy 使 daemon 與 bot 共用 loop，供 schedule chime 及 circadian 使用。
一般 schedule 的冷 thread 不會自動載入；fallback 按設定 skip 或 independent。
chime turn 的工具 origin 為無人值守，未獲覆蓋的確認請求直接 skip，不擋住 thread 等人。

排程與附件見[自主引擎](19-Autonomy-概述.md)，每日 thread、開放時段與家具見[節律與房間](59-節律與房間.md)。
