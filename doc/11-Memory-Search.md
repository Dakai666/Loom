# 統一召回與文件索引

## recall 的三種用法

工具入口在 `loom/platform/cli/tools.py:make_recall_tool`，
核心為 `loom/core/memory/search.py:MemorySearch`，由 `MemoryFacade` 暴露。

~~~text
recall(query="部署 決策", limit=5)
recall(ref="log:<session-id>#<turn>")
recall(since="2026-11-01", until="2026-11-02", limit=10)
~~~

第一種按內容找候選；第二種展開前次結果實際提供的 ref，示意 placeholder 不可直接當真實 ref 使用；
第三種沒有 query 時以時間窗列出經歷。確切時間字串解析在 make_recall_tool。

| type | 召回來源 |
|---|---|
| `all` | 記憶、技能、對話／工具輸出及有設定的 documents |
| `semantic` | 語義記憶 |
| `skill` | 技能 metadata |

查詢會分 route 蒐集 lexical 與可用的 embedding 候選，以 reciprocal rank fusion 合併。
不是舊文件所述「向量失敗才 FTS、FTS 失敗才 recency」單一路徑。
CJK 檢索投影在 `recall_index.py`；跨 session/fork 重複處理由 search.py 實作。
結果的 Coverage 說明已搜索的來源、排除條件與降級，不代表全庫都完整掃完。

## 時間與版本

since/until 在記憶上限制 record time，在對話上限制 event time；
技能和文件沒有可信事件時間，設定時間窗時排除這兩類。
需要找文件中的日期時，將日期當內容 query，不用 mtime 冒充事件時間。
MemorySearch 的程式介面仍有 domain/temporal filter，只縮小 memory route；模型 recall 工具已移除這兩個參數，避免猜錯分類而漏找結果。

結果會提供 `mem:`、`skill:`、`log:`、`doc:` 等 refs；
應使用實際回傳的完整版本 ref，再展開驗證內容。
semantic ref 帶 value hash，可辨識查詢後值是否更新；document ref 可帶 digest，
避免把舊 section 無聲當成新版。刪除、更新、搬移及 out-of-scope 狀態由 expand 回報。

實作：`MemorySearch.recall`、`window`、`expand`、`_fuse` 與 `DocumentIndex.expand`。

## 文件 collection

設定範例：

~~~toml
[memory.documents]
collections = { notes = "notes", journal = "autonomy/circadian/journal" }
~~~

`loom/core/memory/documents.py:collections_from_config` 解析 collection；
`DocumentIndex` 索引受允許範圍內的 Markdown，以 H1–H3 切 section，保留版本與 current projection。
collection 路徑相對 workspace；索引不會把文件內容寫成 semantic facts。

每次 recall 的同步有預算：40 個重新讀取檔案、4 MiB、0.5 秒，
單檔 2 MiB，discovery 每次最多 20,000 entries，較大目錄分次續掃。
因此搜尋回報 partial／pending 等 coverage 時，不能宣稱結果代表完整目錄。
變動與移除採指紋及檔案身分檢查；symlink、超界 root 與不安全路徑不能當正常索引內容。

文件版本、FTS 與短字查詢排名各有對應資料結構；
任何 ranking score 都只是候選排序，不是事實可信度。

## Index 與 access

`loom/core/memory/index.py:MemoryIndex` 提供啟動用的精簡記憶導覽，
不取代查詢與 ref 展開。
`mark_accessed` 只應記錄實際展示的 memory hits；要自行裁切結果的 caller 應先停用自動標記，
再對真正使用項目更新存取資訊。
