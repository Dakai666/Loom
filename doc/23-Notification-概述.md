# 通知與確認

## 資料契約

`loom/notify/types.py` 定義 Notification、NotificationType、ConfirmResult。

| type | 用途 |
|---|---|
| info | 資訊 |
| confirm | 要求 yes/no |
| input | 要求補充文字 |
| alert | 警示 |
| report | 結果／定期報告 |

Notification 至少有 type、title、body；另有 trigger_name、timeout_seconds（預設 60）、
thread_id（0 為預設）、attachments、inline_image、metadata、id 與 created_at。
ConfirmResult 為 approved、denied、timeout。

## Router 與 notifier

`loom/notify/router.py:NotificationRouter` 以 channel 註冊 BaseNotifier。
`send` 同時投遞所有已註冊 channel，回傳各 channel 的成功布林；
單一路失敗不阻止其他路。send_to 只投遞指定 channel，沒有該 channel 則 false。

| 實作 | 檔案 | 行為 |
|---|---|---|
| CLINotifier | `loom/notify/adapters/cli.py` | Rich 通知與 stdin 確認 |
| WebhookNotifier | `loom/notify/adapters/webhook.py` | HTTP 投遞 |
| DiscordNotifier | `loom/notify/adapters/discord.py` | Discord webhook 投遞 |
| DiscordBotNotifier | `loom/notify/adapters/discord_bot.py` | Bot、thread 路由與互動確認 |

Bot notifier 可上傳檔案，Discord 每則最多 10 個附件，inline image 也占名額。
各通道表達附件的方式不同，不能把通道回報成功等同使用者已讀。

## ConfirmFlow

`loom/notify/confirm.py:ConfirmFlow.ask` 只接受 confirm notification；
先 send，再以 timeout_seconds 等 wait_fn，逾時回 default_on_timeout。
**沒有 wait_fn 時會回 approved**，整合者必須明確配置所需的回覆通道，
不能將這個預設當成所有情況都拒絕的安全保證。

這是排程層的通知確認；個別工具的人工 Allow once、hard guard 與 unattended skip
由 harness 處理，見[授權模式](58-授權模式與技能邊界.md)。
排程層允許執行不會略過工具層授權。

## 新增 notifier

繼承 `loom.notify.router.BaseNotifier`，提供唯一 channel 與
`async send(notification)`，再由擁有該 router 的平台／daemon 組裝處 register。
需要互動確認時，另外提供接到 ConfirmFlow 的 wait_fn；
不要只實作 send 就假設能收到批准。
