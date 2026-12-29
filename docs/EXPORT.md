# 匯出與寫回瀏覽器（開發者說明）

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
- **覆蓋（replace）**：結果就是我們的樹。網址相同的節點沿用原本的 guid / id / 時間；同路徑的資料夾沿用
  guid。
- 本程式的資料永遠不會因為寫回而刪除。

### API

| 路徑 | 說明 |
|---|---|
| `GET /api/export/browser/targets` | 所有偵測到的設定檔 + `direct`、`stores`、`last_backup` |
| `POST /api/export/browser/preview` | 預覽，回傳 `stats`、`samples`、`warnings`、`steps`、`token` |
| `POST /api/export/browser/apply` | 需帶預覽拿到的 `token`；選項或瀏覽器檔案在預覽後有變就回 409 + 新預覽 |
| `POST /api/export/browser/file` | 下載檔案（HTML / Firefox JSON 備份） |
| `GET /api/export/browser/backups?profile=` | 該設定檔的備份清單 |
| `POST /api/export/browser/restore` | 還原最近一次（或指定 `backup`）寫回前的備份 |

`token` = sha256（正規化後的選項 + 瀏覽器書籤檔的大小/修改時間 + 預覽統計）。所以**不預覽就不能寫入**。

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
  不存在也沒關係；設定檔有 `AccountBookmarks` 時進階選項可以改寫帳號書籤。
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

要讓整理結果固定（頁面「同步注意事項」也有寫）：關閉同步 → 清除雲端資料（Chrome：
`chrome.google.com/sync`「清除資料」；Edge：設定 → 設定檔 → 同步 →「重設同步」）→ 關閉瀏覽器 →
寫入 → 打開確認 → 重新開啟同步，雲端就換成這份。只登入沒開完整同步（`AccountBookmarks`）時，
建議寫到「本機書籤」；帳號書籤同樣會被雲端合併回去。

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
過期預覽拒絕、Firefox JSON 讀回、API。測試絕不碰真實瀏覽器檔案。
