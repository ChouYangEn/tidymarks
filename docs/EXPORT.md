# 把整理好的書籤放回瀏覽器

在「匯出 / 回匯」頁的 **寫回瀏覽器** 卡片，照畫面一步一步按就好。寫之前一定會先自動備份，
不喜歡結果可以一鍵還原；這個程式裡的資料也不會因此刪除。

## 五個步驟

1. **選瀏覽器**：按「找出這台電腦的瀏覽器」，點你要放回去的那一個。每個瀏覽器旁邊會標示：
   - 「已開啟同步」：書籤會跟雲端（Google / Microsoft / Firefox 帳號）同步。
   - 「沒有同步」：書籤只在這台電腦上。
   - 「不確定有沒有同步」：從檔案看不出來，之後的步驟會照「有同步」來提醒你。
   - 「瀏覽器開著」：寫入前要先把它關掉。
2. **選書籤**：
   - 要放哪些：全部 / 目前表格篩選的 / 依標籤挑選。
   - 怎麼放：
     - **只加進去，不動原本的**：選到的書籤放到整理好的位置（瀏覽器裡已經有的會搬過去），其他書籤原封不動。
     - **只加新的書籤（不搬動）**：只把瀏覽器裡還沒有的書籤加進去，原本的一個都不會動。開著同步也安全。
     - **整個換成整理好的版本**：瀏覽器的書籤會變得跟這裡選到的完全一樣，沒選到的會被拿掉。
3. **預覽**：一句話告訴你會發生什麼，例如「會新增 12 個、搬動 30 個、刪除 0 個；會先自動備份，隨時可以一鍵還原」。
4. **準備**：照清單做完，每一項做完按「我做好了」或「幫我檢查」，全部打勾才能按「寫入」。
5. **完成**：重新打開瀏覽器看看。不滿意就先關掉瀏覽器，按「還原成寫回前的樣子」。

## 準備清單會出現哪些事

### 把瀏覽器完全關掉
瀏覽器開著時會在關閉的那一刻把舊書籤存回去，蓋掉我們寫好的。所以要：
1. 關掉所有視窗。
2. 看看螢幕右下角工具列（時間旁邊的 ^ 小箭頭裡）有沒有它的圖示，有的話按右鍵 →「結束」。
3. Edge 常常關了還在背景跑：設定 → 系統與效能，把「啟動加速」和「在 Microsoft Edge 關閉後繼續執行背景延伸模組及應用程式」關掉。
4. 按「幫我檢查」，程式會確認它真的關了。

### 有開同步，又要搬動或刪除書籤時：先暫停同步、清掉雲端的舊書籤
不然 Google / Microsoft 會把雲端上的舊書籤再放回來。

**Edge**（依 [Microsoft 說明：同步設定](https://support.microsoft.com/topic/be529080-f2e9-b642-538f-976956b8da6b)、
[Microsoft 說明：重設雲端資料](https://learn.microsoft.com/deployedge/edge-learnmore-reset-data-in-cloud)）
1. 右上角「⋯」→「設定」→「設定檔」→「同步」，把「我的最愛」關掉。
2. 同一頁找「仍有同步問題嗎？」→「重設同步」。如果問你重設後要不要繼續同步，選不要。等它跑完再關 Edge。

**Chrome（舊式「同步功能已開啟」）**（依 [Google 說明：在 Chrome 中登入及同步處理](https://support.google.com/chrome/answer/185277?hl=zh-Hant)）
1. 右上角頭像 →「同步功能已開啟」→「關閉」（新版 Chrome 叫「登出 Chrome」）。
2. 用 Chrome 打開 `https://chrome.google.com/data`，按「刪除資料」。
   （這會清掉 Google 雲端上的 Chrome 同步資料；這台電腦上的資料不受影響，之後打開同步會再上傳。）

寫完、確認書籤沒問題後，再照原路把同步打開，雲端就會換成整理好的這份。

**不想動同步設定？** 改選「只加新的書籤（不搬動）」，開著同步也不會被蓋掉。

### 新版 Chrome：書籤存在 Google 帳戶裡
新版 Chrome 登入後，書籤是存在「Google 帳戶」裡的（畫面上會顯示「已開啟同步」）。這種情況不用關同步：
整理好的書籤會放在「只存在這台電腦」的區域，帳戶裡原本的書籤不會被改動。確認新的沒問題後，你可以自己在
書籤管理員（Ctrl + Shift + O）刪掉舊的那份。

## Firefox、Tor Browser、DuckDuckGo
這些瀏覽器不直接寫入：最後一步會下載一個檔案，畫面上會列出一步一步的匯入方式。以 Firefox 為例：

- 只加進去 / 只加新的：Ctrl + Shift + O 打開「書籤管理」→「匯入及備份」→「從 HTML 檔案匯入書籤…」→ 選下載的檔案。
- 整個換掉：Ctrl + Shift + O →「匯入及備份」→「還原」→「選擇檔案…」→ 選下載的 .json 檔 →「確定」。
  有開 Firefox 同步的話，其他裝置也會一起換成這份。

---

# 技術說明（開發者）

`/export` 頁依「想做的事」分區：寫回瀏覽器、下載書籤檔（HTML）、匯出表格、交給外部 AI、
備份 / 還原、統計摘要、回匯。本文件說明 **寫回瀏覽器**（`app/services/browser_writeback.py`）。

## 1. 流程

```
選到的書籤（全部 / 目前篩選 / 依標籤值）
   └─ build_desired() ─▶ DesiredTree：根種類(toolbar/menu/other/mobile) → 資料夾樹 → 連結
          └─ WritebackStrategy（依設定檔的 BrowserSource.family 選擇）
                 preview()  只計算：新增 / 搬移 / 改名 / 移除 / 新資料夾 / 移除資料夾
                 apply()    直接寫入（只有 chromium）
                 files()    產生要匯入的檔案（gecko / 其他）
```

- **結構**：`folders` = 每筆書籤的主要資料夾（`bookmarks.folder`，第一段是根名稱）。根種類優先用
  `bookmark_locations.root`（`services/locations.locations_for`，模組不存在時略過），否則依名稱猜
  （`ROOT_NAME_GUESS`），猜不到就放在「放在」選的根（預設其他書籤），保留完整路徑。
  `tags` = `export_io.tag_tree()` 的資料夾。可再包一層外層資料夾。
- 資料夾名稱裡的 `／`（匯入時為了不被當成分層而替換的）寫回瀏覽器時還原成 `/`。
- `javascript:` 小書籤照樣寫回。
- **增量（merge）**：只處理選到的網址。瀏覽器裡已有的那一筆搬到新位置（保留 guid、加入時間、
  meta_info），沒有就新增；可選擇移除同網址的其他副本、刪除被搬空的資料夾。其他書籤不動。
- **只加新的（add）**：只放「本機 + 帳號兩個儲存區都還沒有」的網址；既有節點一律不搬、不改名、不刪
  （`dedupe` / `prune_empty` 強制關閉），而且一定寫本機儲存區。因為只有新 UUID 的節點，同步的初次合併
  無法把它們「搬回去」，開著同步也安全。檔案型瀏覽器等同增量 + `only_new`。
- **覆蓋（replace）**：結果就是我們的樹。網址相同的節點沿用原本的 guid / id / 時間；同路徑的資料夾沿用
  guid。
- 本程式的資料永遠不會因為寫回而刪除。

### API

| 路徑 | 說明 |
|---|---|
| `GET /api/export/browser/targets` | 所有偵測到的設定檔 + `direct`、`stores`、`last_backup`、`friendly`（白話名稱）、`sync`（見下）、`running` |
| `POST /api/export/browser/preview` | 預覽，回傳 `stats`、`samples`、`warnings`、`steps`、`token` |
| `POST /api/export/browser/check` | `{profile, mode}` → 精靈「準備」步驟的清單 `items[{id, title, why, how[], checkable, ok, status}]`、`notes`、`alternative`、`after`、`ready`、`sync`。「幫我檢查」就是再呼叫一次 |
| `POST /api/export/browser/apply` | 需帶預覽拿到的 `token`；選項或瀏覽器檔案在預覽後有變就回 409 + 新預覽 |
| `POST /api/export/browser/file` | 下載檔案（HTML / Firefox JSON 備份） |
| `GET /api/export/browser/backups?profile=` | 該設定檔的備份清單 |
| `POST /api/export/browser/restore` | 還原最近一次（或指定 `backup`）寫回前的備份 |

`mode` 可為 `merge` / `add` / `replace`（舊呼叫端不受影響）。`token` = sha256（正規化後的選項 + 瀏覽器書籤檔的大小/修改時間 + 預覽統計）。所以**不預覽就不能寫入**。

## 2. 各瀏覽器的做法

### Chromium（Chrome / Edge / Brave / Vivaldi / Chromium）：直接寫入

依 Chromium 原始碼 `components/bookmarks/browser/bookmark_codec.cc`、`model_loader.cc`、
`components/bookmarks/common/bookmark_features.cc` 驗證：

- 格式：`{"checksum", "roots": {bookmark_bar, other, synced, ...}, "version": 1}`；節點有
  `id`（字串、>0、不可重複）、`guid`（小寫 UUID）、`date_added` / `date_modified` / `date_last_used`
  （WebKit 時間：1601-01-01 起的微秒字串）、`name`、`type`（`url` / `folder`）、`url`、`children`。
  三個固定根的 UUID 固定（`CHROMIUM_ROOT_UUIDS`）。
- **checksum** = MD5，前序走訪 bookmark_bar → other → synced（根本身也算）：資料夾依序餵
  `id`、標題（UTF-16LE）、`"folder"`；網址餵 `id`、標題（UTF-16LE）、`"url"`、網址。
  原檔有 `checksum_sha256` 時同樣算 SHA-256。瀏覽器自訂的其他根（Edge 的 `workspaces_v2`）接在
  後面一起算，並原封不動保留。已用本機真實的 Chrome / Edge 檔案比對過，算出來和瀏覽器寫的一樣。
  （目前版本的 Chromium 讀檔時其實已不檢查 checksum，但我們仍寫正確值。）
- 新節點的 id 從「本機 + 帳號兩個儲存區」裡最大的 id 往上編，避免兩個檔案 id 衝突。
- **兩個儲存區**：`Bookmarks`（本機；開了完整同步時就是同步的那份）與 `AccountBookmarks`
  （新版 Chrome「只登入、沒開完整同步」時，帳號的書籤）。預設寫 `Bookmarks`——它一定會被讀，
  不存在也沒關係；API 仍接受 `store: "account"`，但精靈不再提供（見「同步偵測」：寫進去會被 Chrome 丟掉）。
- **加密副本**：新版 Chrome 預設（`kEncryptBookmarks`，stage `write_both_read_prefer_encrypted`）
  另存 `EncryptedBookmarks2` / `EncryptedAccountBookmarks2`，**有它時優先讀它**，只寫明文檔會被忽略。
  所以寫入時把對應的加密檔備份後移走；`model_loader.cc` 在加密檔不存在時會改讀明文檔並重建加密檔。
- **瀏覽器開著不寫**：瀏覽器結束時會把記憶體裡的舊書籤寫回檔案。用 `tasklist`（Windows，帶
  `CREATE_NO_WINDOW`）/ `pgrep -x`（其他系統）找程序名稱（`PROCESS_NAMES`）；無法確認時也拒絕。
  Edge / Chrome 關掉視窗後常在背景執行，錯誤訊息會說明怎麼關。
- **一定先備份**：寫入前把該儲存區的全部檔案（明文、`.bak`、加密檔）複製到
  `data/browser_backups/<來源>/<設定檔>/<時間>/` + `manifest.json`（已加入 .gitignore）。
  「還原上次寫回前的書籤」會先把現況再備份一次（`before-restore`），再把檔案放回；備份時不存在、
  但現在存在的檔案（例如瀏覽器之後重建的加密檔）會刪掉，否則瀏覽器會繼續讀它。
- 寫入使用暫存檔 + `os.replace`，不會留下寫一半的檔案。

### 同步（Sync）注意事項

依 `components/sync_bookmarks/` 原始碼：書籤檔裡的 `sync_metadata` 必須和書籤樹一一對應
（`SyncedBookmarkTracker::InitEntitiesFromModelAndMetadata`）。外部改過檔案後一定對不上
（`UNTRACKED_BOOKMARK` / `UNKNOWN_BOOKMARK_ID`），瀏覽器就丟掉同步資料，下次連線做一次
「初次合併」（`BookmarkModelMerger`）：依 UUID、再依名稱/網址把雲端和本機合併。結果是
**雲端還有的書籤會被加回來、搬過位置的書籤可能回到雲端的位置，只有新增的一定留下**
（最後一點是讀原始碼的推論，未實機驗證）。我們寫入時直接拿掉 `sync_metadata`，效果相同但更乾淨。

要讓整理結果固定（精靈的「準備」步驟會列出）：關閉同步 → 清除雲端資料（Chrome：
`chrome.google.com/sync`「清除資料」；Edge：設定 → 設定檔 → 同步 →「重設同步」）→ 關閉瀏覽器 →
寫入 → 打開確認 → 重新開啟同步，雲端就換成這份。只登入沒開完整同步（`AccountBookmarks`）時，
一律寫到「本機書籤」；寫進帳號書籤會被整份換回雲端版本（見下方「同步偵測」）。

### 同步偵測（`services/writeback_guide.py`，只讀檔）

依序判斷，第一個成立的就是答案：

| 訊號 | 結果 | 可靠度 |
|---|---|---|
| 設定檔裡有 `AccountBookmarks` | `on` / `account`：新版 Chrome 登入後的帳戶儲存區 | 高：登出時 Chrome 會移除帳戶書籤 |
| `Bookmarks` 有 `sync_metadata` | `on` / `full` | 高（反映上次存檔時的狀態，瀏覽器開著時可能慢幾秒） |
| `Preferences` 讀不到 | `unknown` | — |
| 沒有同步同意：`google.services.consented_to_sync`、Local State `is_consented_primary_account`、Edge 的 `edge_sync_enabled` 都不是 true | `off` | 中高：只登入、沒開舊式同步時本機 `Bookmarks` 不會上傳 |
| 有同意，但 `sync.keep_everything_synced` 與 `sync.bookmarks` 都是 false | `off` | 中：偏好設定約幾秒後才存檔；關閉瀏覽器後一定準 |
| 其餘有同意的 | `on` / `full` | 中 |
| Firefox / Tor：`prefs.js` 有 `services.sync.username`（`services.sync.engine.bookmarks` 為 false 時算 off） | `on` / `off` | 中高 |
| 其他瀏覽器 | `unknown` | 誠實說不確定，清單照「有同步」提醒 |

在本機實測（Chrome 159、Edge）：Chrome 兩個登入的設定檔都只有 `AccountBookmarks`、`is_consented_primary_account`
為 false（`sync_to_signin_migration_state` = 2，舊式同步已遷移成帳戶儲存區）；Edge 預設設定檔
`consented_to_sync` = true、`sync.bookmarks` = true；未登入的 Edge 設定檔仍有 `sync.bookmarks` = true
（預設值），所以不能只看這個鍵。

**帳戶儲存區不寫入**：`ChromeBookmarkClient::DecodeAccountBookmarkSyncMetadata` 在帳號書籤的同步資料無法建立
tracker（缺少或對不上）時回傳 `kMustRemoveAccountPermanentFolders`，`BookmarkModel` 就把整個帳號書籤移除、
之後從雲端重新下載；外部改過的 `AccountBookmarks` 一定對不上，所以寫進去的內容留不住。精靈因此一律寫本機
`Bookmarks`（「只存在這台電腦」的區域），帳戶書籤不動；API 的 `store: "account"` 仍保留相容，但預覽會警告。
`Bookmarks` 本身缺少同步資料時則不會被清掉：`BookmarkDataTypeProcessor` 只是沒有 tracker，下次連線做初次合併
（`OnInitialUpdateReceived` → `BookmarkModelMerger`），所以「只加新的」在舊式同步下也會留下並上傳。
（2026-12 讀 chromium main 的 `components/sync_bookmarks/bookmark_data_type_processor.cc`、
`components/bookmarks/browser/bookmark_model.cc`、`chrome/browser/bookmarks/chrome_bookmark_client.cc`。）

**清單用到的官方說明**（2026-12-29 查證）：
- Google：[在 Chrome 中登入及同步處理](https://support.google.com/chrome/answer/185277?hl=zh-Hant)——登出：右上方「設定檔」圖示 →「登出 Chrome」；
  刪除帳戶中的資訊：前往 `https://chrome.google.com/data` →「刪除資料」。
  [選擇要儲存到 Google 帳戶的資訊](https://support.google.com/chrome/answer/165139?hl=zh-Hant)：設定 → 你與 Google → 帳戶名稱。
- Microsoft：[變更和自訂同步設定](https://support.microsoft.com/topic/be529080-f2e9-b642-538f-976956b8da6b)——設定 → 設定檔 → 同步，逐項開關；
  [重設雲端資料](https://learn.microsoft.com/deployedge/edge-learnmore-reset-data-in-cloud)——先關掉要清的資料類型，再到同步頁「仍有同步問題嗎？」→「重設同步」，完成前不要關瀏覽器。
- `chrome://settings/...` 無法從網頁開啟，所以精靈只顯示文字步驟與可複製的網址。

### Firefox / Tor：產生檔案，不直接寫 places.sqlite

不直接寫 `places.sqlite`：它還有 `moz_places`（frecency、url_hash、guid）、同步欄位
（`syncStatus`、`syncChangeCounter`、tombstone）、外掛與 Places 的觸發器，瀏覽器開著時又被鎖住；
寫錯 Firefox 會判定資料庫毀損並從 `bookmarkbackups` 重建，風險太高。改用 Firefox 自己的匯入：

- **覆蓋**：產生 Firefox 書籤備份 JSON（`firefox_backup()`：`placesRoot` 下有 menu / toolbar /
  unfiled / mobile 四個根，節點有 12 字元 guid、`typeCode`、`index`、微秒時間）。在 Firefox
  「書籤管理（Ctrl+Shift+O）→ 匯入及備份 → 還原 → 選擇檔案…」還原。依
  `toolkit/components/places/BookmarkJSONUtils.sys.mjs`，還原會先 `eraseEverything()` 再插入；依
  `services/sync/modules/engines/bookmarks.sys.mjs`，Firefox Sync 收到 `bookmarks-restore-success`
  （json）會**清空伺服器與其他裝置並上傳這份**，所以 Firefox 的覆蓋在有同步時也會生效。
  測試用本專案的 `firefox_json` 格式把檔案讀回驗證。
- **增量**：產生 Netscape HTML（書籤列標 `PERSONAL_TOOLBAR_FOLDER`），用「從 HTML 檔案匯入書籤…」。
  Firefox 匯入 HTML 不會去重，所以預設只放瀏覽器還沒有的網址（`only_new`）。增量不會搬動既有書籤。

### DuckDuckGo 與其他

HTML 檔 + 步驟。覆蓋時請使用者先在瀏覽器刪除全部書籤再匯入。

## 3. 新增一種瀏覽器的寫回方式

```python
@register_strategy
class MyWriteback(WritebackStrategy):
    family = "myfamily"          # 對應 BrowserSource.family
    direct = True                # 能直接寫才設 True，並實作 apply()/restore()
    def preview(self, profile, tree, mode, opts): ...
```

用 `iter_desired(tree)` 取得 `(根種類, 路徑, 連結)`，用 `diff()` 算預覽數字。

## 4. 測試

`tests/test_writeback.py`：在 tmp_path 建假的 Chrome 設定檔，涵蓋 checksum（依演算法推出的固定樣本）、
增量 / 覆蓋結果、id/guid 唯一、帳號儲存區、加密副本、備份與還原、瀏覽器執行中拒絕寫入、
過期預覽拒絕、Firefox JSON 讀回、API；精靈部分：同步偵測（假設定檔目錄的各種組合、Firefox prefs.js）、
只加新的（不搬、不刪、跳過帳號儲存區已有的網址、帳號儲存區不動）、`/check` 重新檢查、各狀態的清單內容。測試絕不碰真實瀏覽器檔案。
