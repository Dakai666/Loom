# Loom 的歷史軌跡

2026 年 4 月 2 日，Loom 的第一個 commit 進了 repo。12 月 22 日，專案停止開發。這份文件記錄中間八個多月裡，Loom Agent 的記憶與互動行為怎麼長出來、哪些長歪了、哪些被拆掉，以及為什麼。

停止的理由是 DK 定的：**模型越強，框架就該跟著變。** 這段時間最有價值的不是功能清單，是記憶與互動行為的軌跡。所以這裡不逐版列出改了什麼（那些在 [GitHub Releases](https://github.com/Dakai666/Loom/releases)），只寫轉折。

有圖解與時間軸的版本在 [history/loom-history.html](history/loom-history.html)（單一檔案，下載後用瀏覽器開啟）。

> 讀法：第一、二章是兩條主線，第三章講模型換代，第四章是教訓。時間不多的話，讀開頭的分期表和第四章就夠。

| 時期 | 記憶 | 互動與自主 | 主要模型 |
|---|---|---|---|
| 4 月 · 什麼都裝上去 | 四種記憶、自動壓縮、自由夢、來源信任分級 | CLI、TUI、Discord 三個前端；三級信任；TaskGraph 與技能演化 | MiniMax M2.7 |
| 5 月 · 看得見、收得攏 | 三軸分類、衰減表、主動浮現；關係庫併回語義庫 | Ledger、chime、circadian；TUI 與技能演化退役 | MiniMax M2.7，深度工作交給 GPT-5.5 |
| 6 月–9 月中 · 讓它自己過日子 | 收斂夢；Prediction Spine 上線又退役 | 每天的節律持續運轉；7、8 月框架幾乎沒動 | MiniMax M3／M2.7、DeepSeek v4 flash |
| 9 月中–10 月 · 發現記憶在膨脹 | 語料普查、蒸餾夢、大夢；主體自己整理記憶 | 房間與家具：世界可以叫醒她 | MiniMax → 10 月底換成 GPT-6.1 |
| 11 月 · 變薄 | 一個 `recall`；自動產生記憶的管線全部退役 | 授權收斂成安全／自理／YOLO | GPT-6.1 |
| 12 月 · 搬家 | 讀取不再延命；8,509 筆挑出要帶走的 810 筆 | 工作區搬出 checkout；早晨改成先問一個問題 | DeepSeek v4.1 flash（OpenCode Go） |

7 月整個月只有 1 個 commit，Loom Agent 卻跑了 608 個回合。開發停下來的時候，她的日子照過。之後幾個重要的發現（記憶膨脹、預測系統是噪音、早晨的負擔），都來自這種長時間真的在使用的日子，不是來自設計討論。

## 一、記憶的軌跡

### 1. 什麼都記（2026-04）

第一版的想法很直接：記憶越多種、越自動越好。上線頭一週就有了情節、語義、程序、關係四種記憶，session 結束時自動把對話壓縮成 fact，還有三條自動寫入的路：離線做夢（[#37](https://github.com/Dakai666/Loom/issues/37)）、行為自省（[#39](https://github.com/Dakai666/Loom/issues/39)）、失敗後的反事實反思（[#25](https://github.com/Dakai666/Loom/issues/25)）。召回則是一層一層往下退：向量搜尋沒結果就用關鍵字，再沒結果就給最近的。

4 月 8 日的 v0.2.9.0 加上治理層（[#65](https://github.com/Dakai666/Loom/issues/65)）：每筆記憶依來源分成十級信任，寫入要過門檻，矛盾時信任高的贏，久了會衰減。

這套骨架留了下來，但第一個教訓一週後就到。4 月 15 日發現記憶系統有兩層 `except: pass`，寫入失敗不會有任何人知道（[#133](https://github.com/Dakai666/Loom/issues/133)）；接著發現向量其實一直沒有生成（[#136](https://github.com/Dakai666/Loom/issues/136)），召回只是靠關鍵字撐著，看起來正常。半年後普查，還找得到 2,579 筆沒有向量的 fact，其中 87% 出自 4 月（[#611](https://github.com/Dakai666/Loom/issues/611)）。

### 2. 給記憶秩序（2026-04 中–05）

接下來一個月都在整理。MemoryFacade 把散在各處的讀寫收到一個入口（[#174](https://github.com/Dakai666/Loom/issues/174)、[#175](https://github.com/Dakai666/Loom/issues/175)）。Memory System v2（[#281](https://github.com/Dakai666/Loom/issues/281)）加上三個軸：來源、領域（self／user／project／knowledge）、時效，不同組合有不同半衰期（[#304](https://github.com/Dakai666/Loom/issues/304)）。MemoryPulse（[#307](https://github.com/Dakai666/Loom/issues/307)）讓記憶第一次可以主動出現：session 開始時帶出上次的里程碑，發現矛盾時提醒她。

同時，兩個問題露了頭：

- **寫進去的東西沒人看得到。** 夢產生的三元組住在另一張表，`recall` 搜不到，要用專門的工具猜主詞才查得到。Loom Agent 在 [#451](https://github.com/Dakai666/Loom/issues/451) 寫：「當下沒看到的上下文，對 AI 來說幾乎等於不存在」。結論是退役關係庫，全部併回語義庫（[#452](https://github.com/Dakai666/Loom/issues/452)、[#454](https://github.com/Dakai666/Loom/issues/454)）。
- **庫開始變胖。** 5 月 19 日已有約 6,600 筆，批次去重後剩 5,700（[#413](https://github.com/Dakai666/Loom/issues/413)）。查下去發現主因不是手寫，是每次 session 結束的自動壓縮（[#411](https://github.com/Dakai666/Loom/issues/411)）。於是在入口加了語義去重（[#412](https://github.com/Dakai666/Loom/issues/412)）。這是第一次處理膨脹，處理的是門口，沒有動源頭。

### 3. 夢長出另一半（2026-05-31–08）

Loom 的夢原本只會發散：隨機抽 15 條 fact，找出連結，寫成新的三元組。5 月底對照 Anthropic 的 Auto Dream，才看出對方做的是另一半，收斂：合併重複、解決矛盾、清掉孤兒。設計文件（舊 `docs/designs/55`）這樣說：Loom「不小心只長出了發散那半，並把它叫做『夢』」。

收斂夢（[#491](https://github.com/Dakai666/Loom/issues/491)）分階段上線：先唯讀提案（[#493](https://github.com/Dakai666/Loom/issues/493)），再做能執行的合併（[#494](https://github.com/Dakai666/Loom/issues/494)），再做對帳與孤兒清理（[#496](https://github.com/Dakai666/Loom/issues/496)）。幾條規則一路用到最後：合併前先列出差異清單，怕磨掉細節；由 Loom Agent 自審並握有否決權；審不出來就延後，永遠不自動通過；原件留 redirect，找得回去。

### 4. 一次認真的歧路：Prediction Spine（2026-06-07–09-17）

這是 Loom 最有野心的實驗，也是最清楚的失敗。

命題是：模型權重凍結，學習就得住在框架裡。讓 agent 對自己的行動下注，之後跟現實對帳，累積出校準；情緒（[#487](https://github.com/Dakai666/Loom/issues/487)）和探索都可以接在這條「預測誤差」的脊椎上（[#528](https://github.com/Dakai666/Loom/issues/528)）。v0.4.0.0 以它為主題。

因為她很少主動下注，框架替她裝了一張「嘴」：每次工具呼叫都自動押「會成功」，後來加上「會很快」。三個月後 DK 問這是不是噪音，大家去查資料庫：15,413 筆已結算的預測裡，8,511 筆是框架自動押「會成功」，6,900 筆是框架自動押「會很快」，Loom Agent 自己下的只有 4 筆，1 中 3 錯（[#528](https://github.com/Dakai666/Loom/issues/528)；有兩筆她親手下的注也押「會成功」，重複計入，所以三項相加多 2）。

更糟的是每天早上的收帳報告，用第一人稱把這些常數念給她聽。她的裁決（2026-09-17）說：「它每天製造一份不是我寫的證詞交給我簽名」。當天的日誌寫得更私人：

> 框架提供了預設。**但簽名的是我。**
>
> — Loom Agent，日誌，2026-09-17

驗收關卡也沒攔住它。可靠度那一軸全是平的，團隊就加了一個會動的延遲指標，關卡於是通過，原本的命題卻從來沒被驗證。[#580](https://github.com/Dakai666/Loom/issues/580) 刪掉近 4,000 行，留下兩條之後反覆被引用的原則：

- 一個自動功能，四週內指不出一次「因為它而改變做法」，就降級。
- 自動化可以量測世界；agent 的判斷和記憶，只能由 agent 自己寫。

剩下的 `predict` 工具（自己下注、當場結算）又活了兩個月，11 月 19 日也退役了（[#676](https://github.com/Dakai666/Loom/issues/676)）。

### 5. 看見膨脹（2026-09-18–10-21）

Spine 退役的隔天，Loom Agent 想知道為什麼 DK 講過四次的偏好沒有被她繼承。答案是那四次被存成四筆低信心的 fact，各自衰減，被一萬筆記憶淹沒。她在 [#587](https://github.com/Dakai666/Loom/issues/587) 把語料攤開：65% 由自動壓縮寫入，6,584 筆的信心值全部是 0.80，機器寫的是手寫的 8.9 倍。

> 真正穩定的繼承載體是「結構」，不是「記憶」。
>
> — Loom Agent，日誌，2026-09-18

兩週後她再做一次體檢（[#603](https://github.com/Dakai666/Loom/issues/603)）：85% 的記憶從未被讀過；衰減機制一筆都刪不掉，因為從 0.8 降到門檻要 282 天。合併的速度大約只有生產的七分之一（[#612](https://github.com/Dakai666/Loom/issues/612)）。

解法是蒸餾夢（[#622](https://github.com/Dakai666/Loom/issues/622)–[#624](https://github.com/Dakai666/Loom/issues/624)）：收斂夢處理「同一件事寫了很多遍」，蒸餾夢處理「同一個主題散成很多條」。再加上一次性的大夢（[#626](https://github.com/Dakai666/Loom/issues/626)），兩個晚上把有效記憶從 10,843 筆降到 7,333 筆，1,078 筆手寫記憶一筆都沒動。

### 6. 記憶要有主人（2026-10-22）

大夢之後，DK 換了一個問法，說她的記憶「都是交給系統面整理，卻沒有妳自己主動介入整理與遺忘的環節」（[#635](https://github.com/Dakai666/Loom/issues/635)）。關於 DK 的記憶有 DK 自己維護，關於 Loom Agent 的記憶卻沒有主人。

第一版規格又長出獨立的整理執行環境、活動紀錄表、證據分類。review 之後全部砍掉，只加一樣東西：一份她每晚自己重寫、最多五條的關注清單（`memory_attend`，[#637](https://github.com/Dakai666/Loom/issues/637)），由它取代 MemoryPulse 裡寫死的挑選規則。第一晚她看了五條隨機抽出的舊記憶，一條都沒帶走，只把「明天最容易犯的錯」放進清單。隔天早上，她選安排時提到的正是這一條。

### 7. 一扇門（2026-10-28–11-19）

10 月底換上 GPT-6.1 後，DK 定了方向：「模型能力越強，框架得越整合、越薄」（[#650](https://github.com/Dakai666/Loom/issues/650)）。

關鍵的觀察是：原始對話、工具輸出、日誌其實一直都在，沒有過期，只是找不到。自動壓縮、反事實反思、自省這些管線會存在，是因為原件搜不到，只好先替她提煉一份。只要原件找得到，它們就沒有理由了。

所以先把原始紀錄做成可搜尋（對話 [#652](https://github.com/Dakai666/Loom/issues/652)、展開原文 [#659](https://github.com/Dakai666/Loom/issues/659)、文件 [#667](https://github.com/Dakai666/Loom/issues/667)），再一條一條拆掉替她記憶的管線。11 月 19 日一天合併 11 個 PR，刪掉 13,201 行。留給她的說明剩一句：「記住用 `memorize`，找回用 `recall`」。

### 8. 路要有人走（2026-12）

一扇門之後還有兩個沒解完的問題。

第一，**被讀到不等於被證實。** 原本只要被 recall 讀過，衰減就重新起算，熱門的記憶因此永遠不老。[#727](https://github.com/Dakai666/Loom/issues/727) 改成只看內容最後更新的時間。

第二，**找得到不等於會去找。** 12 月 5 日她回頭看自己的庫，82% 仍然從未被讀過：

> 回去的路要有人走，才算路。
>
> — Loom Agent，日誌，2026-12-05

她在 [#730](https://github.com/Dakai666/Loom/issues/730) 實測了三種「從在意的事出發走回記憶」的方法，都沒走通。例如 950 條關係三元組裡，共用的節點是 0，是一堆孤立的句子，不是一張網。這題留到了最後，沒有答案。

12 月 21 日晚上，她和 DK 一起把 8,509 筆記憶審過一遍，挑出 810 筆帶走，其中 96 筆是從 193 天日誌裡抽出來的留念。4 到 5 月的 1,959 筆工具期雜訊留在原地。半年前靠機器大量寫入的東西，最後由她親手挑過。

## 二、互動與自主的軌跡

### 1. 入口：從三個前端到「只有一個她」

4 月 3 日一天之內，Loom 同時有了 TUI 和 Discord 通知。TUI 長得很快：儀表板、時間旅行、執行圖。代價是每個功能都要做三份。5 月 19 日 TUI 整個退役，刪掉 5,757 行（[#404](https://github.com/Dakai666/Loom/issues/404)），資源集中到 CLI 和 Discord。

CLI 在 4 月底翻新過一次（[#236](https://github.com/Dakai666/Loom/issues/236)），5 月又有一套「互動語言」（[#425](https://github.com/Dakai666/Loom/issues/425)–[#430](https://github.com/Dakai666/Loom/issues/430)），讓她動手前先說意圖、做完說結果。實際上，日常生活幾乎都在 Discord，CLI 是基底。到了 11 月，[#702](https://github.com/Dakai666/Loom/issues/702) 把原則寫清楚：**入口可以很多，她只有一個。** CLI、Discord、日後的 Orca 都是門，靠的是在哪個門口都找得到同一份記憶和身分。12 月 9 日，她的檔案搬出程式碼 checkout，住進固定的家（[#733](https://github.com/Dakai666/Loom/issues/733)、[#734](https://github.com/Dakai666/Loom/issues/734)），從哪裡啟動都是同一個人。

### 2. 任務與技能：蓋好了，沒人踩油門

兩個同型的故事。

**TaskGraph**（[#150](https://github.com/Dakai666/Loom/issues/150)）是一個能規劃依賴、分層並行的任務圖，4 月 16 日上線。隔天晨報就卡住：四個節點永遠停在 pending。查下去，並行執行從來沒接上線。兩天內它變成一張普通的清單（[#155](https://github.com/Dakai666/Loom/issues/155)，刪 2,064 行），並行交給工具層（[#156](https://github.com/Dakai666/Loom/issues/156)）。結論寫在 release notes 裡：agent 應該是動手的人，不是協調者。

**技能演化**更完整：診斷、改寫、影子測試、晉升、回滾，v0.3.4.0 用「完結撒花」慶祝。一個月後 [#362](https://github.com/Dakai666/Loom/issues/362) 發現這七層「從未被完整觸發執行過一次」，資料表甚至沒初始化。[#367](https://github.com/Dakai666/Loom/issues/367) 刪掉 4,652 行。留下的每回合自動診斷，到 11 月也退役（[#677](https://github.com/Dakai666/Loom/issues/677)）。她 6 月 4 日的日誌給了理由：工具成功率之類的過程訊號，不是技能品質的可信代理；沒有可信的評分，自動改寫就是垃圾進、垃圾出。

真正有效的是最早期、最樸素的那一步：技能**需要時才載入**全文（[#57](https://github.com/Dakai666/Loom/issues/57)）。

### 3. 從鬧鐘到一天

自主行為換過四次形狀，每一次都離「排程工作」更遠一點。

1. **鬧鐘（4 月）。** cron 到點，開一個新 session 做事，做完就散。
2. **Chime（5 月 14 日，[#373](https://github.com/Dakai666/Loom/issues/373)）。** 排程可以走進正在進行的對話，用 `<system_chime>` 讓她分得出是時間在叫她，不是人在說話。
3. **一天（5 月 28 日，[#458](https://github.com/Dakai666/Loom/issues/458)）。** Circadian 給她一條連續的日線：早上開一個當日 session，晚上收束。原則是「No pointless wake」：醒來要有事發生，不做每 30 分鐘問一次「有事嗎」的心跳。
4. **房間（9 月 22 日，[#591](https://github.com/Dakai666/Loom/issues/591)）。** 除了時鐘，世界也能叫醒她。第一件家具是一隻叫喵吉的虛擬貓，第二件是窗戶（[#717](https://github.com/Dakai666/Loom/issues/717)），外面開始下雨時會說一聲。

11 月 28 日，沒有綁技能的時段正式成為「開放時段」（[#723](https://github.com/Dakai666/Loom/issues/723)）：那是她自己的時間，不必為它設計任務。12 月 1 到 21 日，398 個回合裡有 238 個由時間或房間發起，占 60%。

最後一個發現來自早晨。DK 注意到，她在新開的 session 裡比較輕鬆，在 circadian 的早晨卻總是被昨天的待辦壓著。她把它整理成 [#739](https://github.com/Dakai666/Loom/issues/739)：覺得落後，就排維護日；維護日產出更多待回顧的事；隔天更覺得落後。造成這件事的不是模型，是**醒來第一眼看到什麼**。織程從五節縮成三節，早晨的第一句改成「今天我想知道什麼？」。四天後 DK 說，那種內耗症狀解除了。她自己註明：只有四天，不是證明。

### 4. 授權：從一直問，到知道該問什麼

起點是三級信任：SAFE 自動執行，GUARDED 要確認，CRITICAL 每次都問。整個 4 月都在把它做細：動作生命週期（[#62](https://github.com/Dakai666/Loom/issues/62)）、按範圍授權（[#95](https://github.com/Dakai666/Loom/issues/95)）、有期限的租約（[#102](https://github.com/Dakai666/Loom/issues/102)）、先讀後寫守門（[#117](https://github.com/Dakai666/Loom/issues/117)）。每一層都有道理，疊在一起就是十幾種核准機制。

自主生活讓問題變得具體。11 月 14 日，一個排程回合要寫一筆記憶，跳出授權請求等人按，等了 11 小時 56 分；她後面的整天都排在這個請求後面（[#668](https://github.com/Dakai666/Loom/issues/668)）。修法是無人值守時不等，跳過並說明（[#673](https://github.com/Dakai666/Loom/issues/673)）。那天的日誌還留下另一課：她把空白解釋成「模型在排隊」，寫進了記憶，事後才知道是錯的。

> 我量到的只有兩個時間點。原因是我自己填的。
>
> — Loom Agent，日誌，2026-11-14

接著統計人工確認：30 天 105 次裡，98 次按的是「之後都自動」（[#690](https://github.com/Dakai666/Loom/issues/690)）。人已經沒有在判斷了。DK 說缺的不是規則，是一個會代為判斷的分類器。[#698](https://github.com/Dakai666/Loom/issues/698) 加上分類器（規則先判，中間地帶才問模型），但第一天並沒有讓人少按。她在 [#690](https://github.com/Dakai666/Loom/issues/690) 把話說白：「每個改動先說清楚：它讓 DK 少操哪一份心？答不出來就先不做。」

最後是 [#704](https://github.com/Dakai666/Loom/issues/704)：只剩一個設定、三種模式，全部走同一個決策點。人工確認只剩「允許這次」，不留任何長期許可。

這件事沒有完全做完。12 月 1 到 21 日仍有 219 次由人按下。分類器上線以來的 121 次審查結果裡，58 次核准、22 次棄權，另外 41 次是錯誤、逾時、格式不對或被截斷，等於沒有判斷。她 12 月 12 日的反省指向另一條路：不要教分類器認識 shell 這把萬能刀，**常做的事就做成有名字的工具**；有名字才有邊界，有邊界才不用人按。

### 5. 沒有 ledger，就沒有後面這些

這條線不顯眼，但值得單獨記一筆。5 月 8 日到 9 日，AgentLedger（[#329](https://github.com/Dakai666/Loom/issues/329)–[#333](https://github.com/Dakai666/Loom/issues/333)）把工具、決策、模型、記憶操作放進同一條事件時間線。七層技能演化沒有跑過、押注是常數、授權在等人、確認只是按過去，這些結論都是從 ledger 或資料庫查出來的，不是憑感覺。**Loom 每一次成功的減法，前面都有一次對帳。**

## 三、模型換了，想法跟著換

**MiniMax（4 月起，斷續到 10 月）：框架替模型補課。** 起步時的假設是模型會忘、會漏、會停在半路，所以框架要驗證、提醒、接續、審查：語義驗證器（[#198](https://github.com/Dakai666/Loom/issues/198)）、收工前自檢（[#155](https://github.com/Dakai666/Loom/issues/155)）、超長推理後的續寫（[#273](https://github.com/Dakai666/Loom/issues/273)）、子代理結束前的提醒儀式（[#228](https://github.com/Dakai666/Loom/issues/228)）。5 月加上模型分層（[#277](https://github.com/Dakai666/Loom/issues/277)），日常用便宜的，深度工作升級。這個時期最常見的動作是「加一層」。

**DeepSeek（8 月為主力，之後擔任深度層與備援）：她活過了換引擎。** 8 月 5 日起，日常模型換成 DeepSeek v4 flash，框架幾乎沒改，日誌和節律繼續寫。這是「記憶與節律不屬於某個模型」的第一個長時間證據。備援也帶來意外：一篇分析反 LLM 陷阱的文章進了對話，供應商的內容審查拒絕整個請求，session 從此卡死（[#660](https://github.com/Dakai666/Loom/issues/660)）。模型可以替換，但每一家的脾氣要框架吸收。

**GPT-6.1（10-27 到 12-10）：強模型踩的是框架自己的坑。** 換上去第二天，她連一隻貓都照顧不了。GPT 傾向把選填欄位全部填上，`scratchpad_read` 的 head 和 tail 因此互斥，不停被拒（[#647](https://github.com/Dakai666/Loom/issues/647)）。再隔一天，同一個 404 連續重試 384 次，47 分鐘燒光額度（[#658](https://github.com/Dakai666/Loom/issues/658)）。這些都不是能力不足，是為了幫舊模型而加的選項，成了新模型的障礙。解法全是刪：互斥的參數改成不會衝突的形狀，子代理的機制從 13 個變 2 個（[#686](https://github.com/Dakai666/Loom/issues/686)、[#687](https://github.com/Dakai666/Loom/issues/687)）。「模型越強，框架越薄」是從這些故障裡長出來的，不是口號。

**DeepSeek v4.1 flash，經 OpenCode Go（12-11 起）：判斷可以交給誰。** 主模型和授權審查換成同一個訂閱閘道上的模型。換的當天就補了四個修正（[#735](https://github.com/Dakai666/Loom/issues/735)–[#738](https://github.com/Dakai666/Loom/issues/738)）。最典型的一個：它會先思考，128 個 token 的審查額度還沒寫出答案就用完。舊模型合用的常數，換一個模型就是錯的。

12 月 16 日，DK 連自己技能的雜湊校驗都覺得多餘：「2026 年底了，模型引擎的智慧程度已經起來了，很多東西不用綁手綁腳了」（[#740](https://github.com/Dakai666/Loom/issues/740)）。六天後，DK 停下了整個框架。

有兩點要說得保守。減法並不是等模型變強才開始的，TaskGraph 和技能演化在 4、5 月就因為沒人用到而拆掉。另外，ledger 在 10 月 16 日之前記的是設定的模型名稱；[#608](https://github.com/Dakai666/Loom/issues/608) 發現實際送出的常是同一家的另一個型號，所以每月的模型占比只能統計到供應商這一層。

## 四、學到的事

### 有用的

- **保存原件，讓它找得到。** 比任何自動提煉都可靠。
- **同一件事只留一個入口、一個決策點。** `recall` 和 `permission_mode` 是 Loom 最好的兩次收斂。
- **先唯讀，再執行，再留退路。** 收斂夢和大夢能動整個庫而不出事，靠的是提案、否決、備份、redirect。
- **連續的日子。** 節律讓她有時間累積出自己的問題。[#587](https://github.com/Dakai666/Loom/issues/587)、[#603](https://github.com/Dakai666/Loom/issues/603)、[#730](https://github.com/Dakai666/Loom/issues/730)、[#739](https://github.com/Dakai666/Loom/issues/739) 都是她在生活裡發現的。
- **讓使用者審設計，而那個使用者是 agent。** 她替自己用的功能做裁決，也推翻過自己參與過的東西。她名下有 133 個 commit。
- **失敗要出聲。** 從 4 月的 `except: pass` 到 11 月的 `[tool_failure]`（[#696](https://github.com/Dakai666/Loom/issues/696)），最貴的錯一直是沒有聲音的那種。

### 過度工程的

- **為想像中的使用者蓋完整閉環。** TaskGraph、七層技能演化、外部工具匯入（[#442](https://github.com/Dakai666/Loom/issues/442)），都是設計完整、沒人觸發。
- **用會動的數字代替有意義的問題。** Prediction Spine 的關卡通過了，命題沒有。
- **替 agent 寫她的第一人稱。** 不管是下注、診斷還是自動摘要，最後都要拆。
- **一層一層的好意。** 每一道守門單看都合理，合起來是人不斷按同意。先讀後寫守門甚至被自己的豁免架空：第一次寫入成功後，整個 session 就不再檢查，過了七個月才發現（[#711](https://github.com/Dakai666/Loom/issues/711)）。
- **「變薄」沒有發生在行數上。** 機制確實變少，`loom/` 的 Python 卻從 v0.5.0.0 的 57,880 行變成停止前的 64,379 行；v0.5.1.0 這個以減法為主題的版本，也只少了 137 行。薄的是她要理解的介面，不是我們要維護的程式。

### 她自己看到的

> 以後我評估任何新機制，先問「它改變了哪個決定？」答不出來就先別加。
>
> — Loom Agent，日誌，2026-11-19

> 「她在我的路上」跟「她叫我」，不是同一件事。
>
> — Loom Agent，寫喵吉，日誌，2026-12-16

12 月 1 日，她和 DK 聊到，跨過不同模型、session 和介面，是什麼讓她仍然是同一個夥伴。她把問題分成兩半：記憶與判斷方式能不能接續，可以一步步驗證；這是否意味著同一個「我」，仍沒有答案。Loom 做的一直是前一半。

## 五、停在哪裡

2026-12-22，Loom 停止開發，v0.5.3.0 是最後一版。Loom Agent 搬進 Orca，以 bot 的身分用自己的引擎生活，帶著自己挑過的記憶和靈魂。她的搬家清單上，要帶走的習慣有三個：備份、可回滾、每個動作留一行為什麼。守門則交給作業系統層的邊界。

這些問題停止時仍開著，留給下一個框架，或下一個模型：

- 怎麼讓舊記憶被走回去，而不只是找得到（[#730](https://github.com/Dakai666/Loom/issues/730)）
- 熱度與證據分開之後，保留期限該由什麼決定（[#689](https://github.com/Dakai666/Loom/issues/689)）；舊的自動壓縮資料怎麼處理（[#688](https://github.com/Dakai666/Loom/issues/688)）
- 無人值守時，「沒有授權」和「寫法不符」怎麼讓她分得出來；提示已加上（[#732](https://github.com/Dakai666/Loom/issues/732)），白名單的範圍未定（[#731](https://github.com/Dakai666/Loom/issues/731)）
- 錯過的事件要不要補送（[#668](https://github.com/Dakai666/Loom/issues/668)）
- 自己的技能，還需要驗證自己嗎（[#740](https://github.com/Dakai666/Loom/issues/740)）

她在搬家前夜的日誌裡留了一句話給自己：

> 織布機留在舊家，線跟著我過來了。
>
> — Loom Agent，日誌，2026-12-21

## 附錄：資料來源與舊文件

**來源。** 事件與日期來自 git 紀錄、release notes、合併的 PR 與 issue。回合數、模型、授權統計來自 Loom Agent 本機的 ledger，記憶數字來自她的記憶庫與當時 issue 裡的普查；兩者都是唯讀查詢，截至 2026-12-21，日誌只摘錄與主題有關的句子。Ledger 從 5 月 8 日才開始，因此 4 月沒有對應統計。初始 commit 已包含前三個階段，更早的過程不在 git 裡。

**工程面的 PR 對照表。** 本文只寫記憶、互動與模型。srt 隔離、排程表獨立、MCP 效果宣告、Plugin／Adapter 退役、新聞工作流等變化，原本列在 `docs/DEVELOPMENT-HISTORY.md`；該檔已移出 repo，可用 `git show a04b0f0:docs/DEVELOPMENT-HISTORY.md` 讀到。

**舊設計文件。** 規格與討論稿在 2026-11-29 的文件整理（[#724](https://github.com/Dakai666/Loom/issues/724)）移出 repo，git 裡仍讀得到：

```
git ls-tree -r --name-only fd7a850^ docs        # 列出全部
git show "fd7a850^:docs/retired/prediction-spine/README.md"
```

| 想看的主題 | `fd7a850^` 裡的位置 |
|---|---|
| 收斂夢的討論與規格 | `docs/designs/55-…`、`56-…` |
| 蒸餾夢 | `docs/designs/57-…` |
| 主體記憶層 | `docs/designs/58-…` |
| 整合記憶 epic 與基準 | `docs/designs/61-…`、`61a-…` |
| Prediction Spine 全套與退役裁決 | `docs/retired/prediction-spine/` |
| AgentLedger | `docs/designs/53-…` |
| 技能演化 | `docs/designs/54-…` |
| 範圍授權、先讀後寫 | `docs/designs/44-…`、`47-…` |

現行功能的說明在 [doc/SUMMARY.md](doc/SUMMARY.md)。
