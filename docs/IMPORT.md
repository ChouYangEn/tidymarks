# 書籤匯入架構（開發者說明）

匯入分成兩條路，最後都變成同一種「統一格式」再寫進資料庫：

```
本機瀏覽器（BrowserSource）──┐
                              ├─▶ BookmarkRecord（統一格式）─▶ normalize() ─▶ to_item() ─▶ insert_bookmarks()
上傳 / 貼上檔案（FileFormat）─┘                                                              │
                                                                                              ▼
                                                     匯出：export_io.netscape_html()（Netscape 書籤 HTML）
```

程式碼都在 `app/services/bookmark_sources/`：

| 檔案 | 內容 |
|---|---|
| `base.py` | 統一格式、patching 規則、兩種 strategy 介面、registry |
| `__init__.py` | 載入所有 adapter（`_ADAPTERS`）；某個 adapter 載入失敗只記 log，不影響其他 |
| `file_formats.py` | `netscape_html`、`chromium_json` 檔案格式 |
| `chromium.py` | `chrome`、`edge`、`brave`、`vivaldi`、`chromium` |
| `gecko.py` | `firefox`、`tor`（讀 `places.sqlite`）與 `firefox_json` 檔案格式 |
| `duckduckgo.py` | `duckduckgo` |

外部只透過 `app/services/bookmark_import.py`（`parse_bookmarks`、`insert_bookmarks`）、
`app/services/locations.py`（`import_items`：寫入資料庫）與 `app/blueprints/importer.py`（API）使用它們。

## 0. 書籤的身分：同一網址＝一筆書籤，每個出現的地方是一個「位置」

- **一個網址只有一筆書籤**（`bookmarks` 是 `UNIQUE(url)`），不分帳號、瀏覽器、設定檔。標籤跟著書籤走，只要分類一次。
- 網址比對：去掉前後空白後完全相同；另外 `https://host` 與 `https://host/`（路徑空白 vs. `/`）視為同一個。
  其他結尾斜線差異（`/a` 與 `/a/`）視為**不同**網址（伺服器可能真的不同）。
- 同一網址出現在不同資料夾、不同帳號 / 設定檔時，每一處記成 `bookmark_locations` 的一列：

| 欄位 | 說明 |
|---|---|
| `bookmark_id` | 所屬書籤（刪書籤時一起刪） |
| `source_key` | 來源：本機設定檔用 `Profile.key`（例 `chrome:Profile 5`、`edge:Default`）；上傳 / 貼上用 `upload:<帳號>/<檔名>`；舊資料升級時是 `legacy:<帳號>` |
| `account` / `folder` / `root` / `title` / `added_at` | 那個位置的帳號、資料夾、根類型、標題、加入時間 |
| `first_seen_at` / `last_seen_at` | 第一次 / 最近一次匯入時看到 |
| `missing_since` | 完整重新掃描那個設定檔時已經不在了（被刪或搬走）→ 記下時間；之後又出現就清掉 |

唯一鍵 `UNIQUE(bookmark_id, source_key, folder)`。`bookmarks.folder` / `bookmarks.account` 保留為**主要位置**
（第一次看到的地方），匯出、分群照舊用它；表格的帳號 / 資料夾篩選、關鍵字、規則的 `folder` / `account`
欄位則比對**任一位置**（規則見 `locations.attach_fields`：主要位置＋仍存在的位置）。
表格的資料夾欄會顯示「另有 N 處」，點開看每個位置；已移除的位置標「已從瀏覽器移除 / 搬走」，
篩選「位置」可只看已移除的、在多處的、或小書籤。

### 增量匯入（預設）

`locations.import_items(db, items, account, source_key=..., full_scan=...)`：

- 新網址 → 新增書籤＋一個位置。
- 已有的網址 → 只新增 / 更新位置（`last_seen_at`），書籤本身**只補空白**的標題、資料夾、帳號、時間；
  你整理過的標題與標籤永遠不會被覆蓋。
- 匯入本機設定檔是「完整掃描」（`full_scan=True`）：這個 `source_key` 這次沒看到的位置會被標 `missing_since`；
  **書籤不會被刪除**，所以在瀏覽器裡刪掉後，這裡仍然保留。上傳 / 貼上只是部分快照，不會標記任何移除。
- 舊資料的 `legacy:` 位置在下次匯入同帳號、同資料夾時會被「認領」改成真正的來源，不會重複。
- 回傳 `{inserted 新增書籤, new_locations 新增位置, existing 已存在, missing 標記為已移除, reappeared 重新出現}`。

### 取代模式（「用這個設定檔取代全部資料」）

`POST /api/import/local` 加 `"mode": "replace"`：先讀完所有勾選的設定檔（任何一個失敗就整個取消，什麼都不改），
再在**一個變更紀錄批次**（actor `import`）裡 `history.delete_all_bookmarks()` 刪除全部書籤、標籤、位置，
接著匯入；新建立的書籤也逐筆記在同一批，所以到 **變更紀錄** 「還原整批」就會刪掉新匯入的、放回原本的書籤（含標籤與位置）。

### 舊資料庫升級（自動、只做一次）

啟動時 `db.init_db()` → `locations.migrate_url_identity()`：偵測到舊的 `UNIQUE(url, account)` 才執行。

1. 先用 SQLite backup API 把整個資料庫複製成 `<db>-bak-<YYYYmmdd-HHMMSS>`（例 `data/app.db-bak-20261229-135854`，
   `.gitignore` 的 `data/*.db-*` 已排除）。
2. 每一列建立一個 `legacy:<帳號>` 位置。
3. 同網址的多列合併進**最舊**（id 最小）的一列：每個欄位取最好的標籤——鎖定 > 未鎖定，再來手動 > 規則 > AI > 預設值，
   同級取 `updated_at` 較新的；空白的標題 / 資料夾等由其他列補上；位置全部搬過去；被併掉那列過去的標籤變更紀錄改指向保留的那列。
   整個合併記成一批變更紀錄（actor `merge`「合併」），被併掉的書籤留有快照（因網址已存在，不能單獨還原）。
4. 重建 `bookmarks` 表為 `UNIQUE(url)`（保留 id 與 AUTOINCREMENT 計數，標籤與位置的外鍵不變），檢查 `foreign_key_check`。
   全部在一個交易裡，失敗就整個退回。已升級過的資料庫不會再做。

### 小書籤（`javascript:`）

`javascript:` 書籤（bookmarklet）會保留並可匯出成 Netscape HTML（瀏覽器接受），但：
表格 / 分群頁只顯示文字和「小書籤」標記，**永遠不會變成可點的連結**；`page_fetch` 只抓 http(s)；
開啟瀏覽器的功能也會略過它。判斷用 `locations.is_openable(url)` / `is_bookmarklet(url)`。
規則可用 `scheme` 欄位等於 `javascript` 把它們分到自己的分類。

## 1. 統一格式 `BookmarkRecord`

| 欄位 | 型別 | 說明 |
|---|---|---|
| `url` | str | 必填 |
| `title` | str | 空白時由 normalize 補成網址 |
| `folder_path` | tuple[str] | 從根開始的資料夾名稱，**含根資料夾本身**（瀏覽器顯示的名字），例 `("書籤列", "Dev")` |
| `added_at` / `modified_at` | str \| None | ISO-8601 UTC，例 `2024-01-02T03:04:05+00:00` |
| `root` | str | 根的種類：`toolbar` / `menu` / `other` / `mobile` / `""`，跨瀏覽器、跨語系辨識「書籤列」 |
| `source` | str | 產生它的 `BrowserSource.id` 或 `FileFormat.id` |
| `profile` | str | 設定檔名稱 |
| `tags` / `keyword` | tuple / str | 瀏覽器端的標籤、關鍵字（Firefox）；目前只供參考 |

`record.folder` = `"/".join(folder_path)`；`record.to_item()` 產生資料庫與匯出用的扁平 dict
（`url, title, folder, added_at, modified_at`）。

### normalize（patching）規則

每個 adapter 只要把自己的資料轉成 `BookmarkRecord`，下面這些規則由 `normalize()` 統一套用，
adapter 不必自己處理：

- 只保留 `http://`、`https://`、`ftp://`、`file:` 網址與 `javascript:` 小書籤（丟掉 `place:`、`about:`、`chrome://`、`data:` …）
- 標題的空白摺疊成一個；空標題 → 網址（小書籤 → `(小書籤)`）
- 資料夾名稱空白摺疊；空名稱 → `(未命名)`
- **資料夾名稱裡的 `/` 換成全形 `／`**：資料庫的 `folder` 欄用 `/` 分層，名稱叫 `A/B` 的資料夾若不換，
  會被誤認成兩層。換成 `／` 後畫面上幾乎一樣，而且匯出再匯入結果不變
- 時間一律重新輸出成 ISO UTC（去掉毫秒）；1990 年以前或 2200 年以後（0、亂碼時間戳）→ `None`

## 2. 為什麼用 Netscape 書籤 HTML 當交換 / 匯出格式

- 每個瀏覽器（Chrome、Edge、Firefox、Tor、Safari、DuckDuckGo、Brave …）都能**匯入**也能**匯出**它，
  是事實上的共通格式；沒有其他格式有這種覆蓋率
- 能表達我們需要的全部資訊：資料夾樹、標題、網址、`ADD_DATE`、`LAST_MODIFIED`
- 純文字、可讀、好 diff

所以我們不另訂新的檔案格式：**內部**用 `BookmarkRecord`，**對外**用 Netscape HTML。
`tests/test_roundtrip.py` 保證：統一格式 → 資料庫 → `netscape_html()` 匯出 → `parse_file()` 讀回，
`url / title / folder / added_at` 完全相同（含多層資料夾、名為 `A/B` 的資料夾、中文與 emoji、無時間、
書籤列 / 其他書籤兩種根）。匯出時用 `export_io.tag_tree(rows, {"dimensions": []}, [], keep_folder=True)`
由 `folder` 欄重建原本的資料夾樹（即 `/export/tagtree.html?keep_folder=1&flat=1`）。
注意：沒有資料夾的書籤在匯出時會放進「未分類」資料夾。

## 3. 兩種 strategy

| | `FileFormat` | `BrowserSource` |
|---|---|---|
| 用途 | 解析使用者上傳 / 貼上的內容 | 找到本機瀏覽器的設定檔並直接讀取 |
| 註冊 | `@register_format` | `@register_source` |
| 必寫 | `sniff(text, raw)`、`parse(text, raw)` | `discover(env)`、`read(profile)` |
| 選寫 | `priority`（越小越先嘗試） | `profile_from_path(path)`、`help` |
| 錯誤 | `ImportFormatError` | `SourceReadError`（被鎖、損毀、版本不支援） |

Registry 函式：`formats()`、`sources()`、`get_source(id)`、`detect_format()`、`parse_file(content)`、
`discover_all(env)`、`find_profile(key, env)`、`read_profile(profile)`。

容錯原則：`discover_all` 中某個 adapter 丟例外，只會在那個瀏覽器顯示錯誤；`detect_format` 中某個
`sniff` 壞掉會跳過；API 匯入多個設定檔時，一個失敗不影響其他。

`Env` 描述「去哪裡找」（平台、家目錄、`%APPDATA%`、`%LOCALAPPDATA%`、額外資料夾）。測試自己建
`Env`，正式環境用 `Env.current()`；額外資料夾來自環境變數 `BOOKMARK_SOURCE_DIRS`（以 `os.pathsep`
分隔）或 API 的 `extra` 參數，可用來放可攜版 Tor Browser。

## 4. 新增一個瀏覽器（約 30 行）

1. 新增 `app/services/bookmark_sources/mybrowser.py`：

```python
"""MyBrowser adapter (``mybrowser``)."""
import json
from pathlib import Path

from .base import (ROOT_TOOLBAR, BookmarkRecord, BrowserSource, Env, Profile,
                   SourceReadError, register_source)


@register_source
class MyBrowserSource(BrowserSource):
    id = "mybrowser"
    label = "MyBrowser"
    family = "other"
    help = "找不到 MyBrowser；可手動指定 bookmarks.json 的路徑。"

    def discover(self, env: Env) -> list[Profile]:
        base = (env.localappdata / "MyBrowser") if env.platform == "win32" and env.localappdata \
            else env.home / ".mybrowser"
        found = [self.profile_from_path(p) for p in [base, *env.extra_dirs]]
        return [p for p in found if p]          # 沒安裝 → []，不要丟例外

    def profile_from_path(self, path: Path) -> Profile | None:
        path = Path(path)
        store = path / "bookmarks.json" if path.is_dir() else path
        if store.name != "bookmarks.json" or not store.is_file():
            return None                          # 不是我們的檔案就拒絕（API 靠這個擋任意路徑）
        return Profile(self.id, str(store.parent), "MyBrowser", store, account_hint="MyBrowser")

    def read(self, profile: Profile) -> list[BookmarkRecord]:
        try:
            data = json.loads(Path(profile.path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise SourceReadError(f"無法讀取 MyBrowser 書籤：{e}") from e
        return [BookmarkRecord(url=b["url"], title=b.get("name", ""),
                               folder_path=("Toolbar", *b.get("path", [])),
                               added_at=b.get("created"), root=ROOT_TOOLBAR)
                for b in data["bookmarks"]]       # normalize() 會補齊其餘規則
```

2. 把 `"mybrowser"` 加進 `__init__.py` 的 `_ADAPTERS`。
3. 寫測試：用 `tmp_path` 造假的設定檔，自己建 `Env(platform=..., home=tmp_path, ...)` 呼叫
   `discover` / `read`。不需要改 UI 或 API —— 掃描結果、手動路徑的下拉選單都會自動出現新瀏覽器。

新增檔案格式同理：繼承 `FileFormat`，實作 `sniff` / `parse`，加 `@register_format`。

## 5. 各瀏覽器的書籤存放位置

| 瀏覽器（id） | Windows | macOS | Linux | 檔案 |
|---|---|---|---|---|
| Google Chrome（`chrome`） | `%LOCALAPPDATA%\Google\Chrome\User Data\<設定檔>\` | `~/Library/Application Support/Google/Chrome/<設定檔>/` | `~/.config/google-chrome/<設定檔>/` | `Bookmarks`（JSON，另有 `Bookmarks.bak`）；設定檔名稱與帳號來自 `Local State` |
| Microsoft Edge（`edge`） | `%LOCALAPPDATA%\Microsoft\Edge\User Data\<設定檔>\` | `~/Library/Application Support/Microsoft Edge/<設定檔>/` | `~/.config/microsoft-edge/<設定檔>/` | 同上 |
| Brave（`brave`） | `%LOCALAPPDATA%\BraveSoftware\Brave-Browser\User Data\<設定檔>\` | `~/Library/Application Support/BraveSoftware/Brave-Browser/<設定檔>/` | `~/.config/BraveSoftware/Brave-Browser/<設定檔>/` | 同上 |
| Vivaldi（`vivaldi`） | `%LOCALAPPDATA%\Vivaldi\User Data\<設定檔>\` | `~/Library/Application Support/Vivaldi/<設定檔>/` | `~/.config/vivaldi/<設定檔>/` | 同上 |
| Chromium（`chromium`） | `%LOCALAPPDATA%\Chromium\User Data\<設定檔>\` | `~/Library/Application Support/Chromium/<設定檔>/` | `~/.config/chromium/<設定檔>/` | 同上 |
| Firefox（`firefox`） | `%APPDATA%\Mozilla\Firefox\`（`profiles.ini` / `installs.ini` → 設定檔資料夾） | `~/Library/Application Support/Firefox/` | `~/.mozilla/firefox/`、Snap `~/snap/firefox/common/.mozilla/firefox/`、Flatpak `~/.var/app/org.mozilla.firefox/.mozilla/firefox/` | `places.sqlite`（先複製快照再讀，瀏覽器開著也行） |
| Tor Browser（`tor`） | 免安裝：`桌面\Tor Browser\Browser\TorBrowser\Data\Browser\profile.default\`；也找 `%LOCALAPPDATA%` / `%APPDATA%` 下的 `Tor Browser` | `~/Library/Application Support/TorBrowser-Data/Browser/` | `~/.local/share/torbrowser/tbb/<arch>/tor-browser/` 等 | `places.sqlite`；其他位置用「手動指定路徑」或 `BOOKMARK_SOURCE_DIRS` |
| DuckDuckGo（`duckduckgo`） | `%LOCALAPPDATA%\Packages\DuckDuckGo.DesktopBrowser_*\LocalState\`（格式未公開，只有認得的格式才會列出，否則請匯出 HTML） | `~/Library/Containers/com.duckduckgo.macos.browser/Data/Library/Application Support/` | — | `Bookmarks.sqlite`（Core Data） |

實際路徑以各 adapter 程式碼為準（`chromium.py` 的 `_dirs()`、`gecko.py` 的 `firefox_base_dirs()` /
`tor_candidates()`、`duckduckgo.py` 的 `discover()`）。

## 6. API

所有路徑只透過 adapter 的 `discover()` / `profile_from_path()` 解析；adapter 不認得的檔案一律拒絕，
API 不會讀任意檔案。

### `GET /api/import/sources`

查詢參數 `extra=<資料夾>`（可重複）：額外搜尋位置。回應：

```json
{"browsers": [
  {"source": "chrome", "label": "Google Chrome", "family": "chromium", "help": "…", "error": null,
   "profiles": [{"key": "chrome:Default", "source": "chrome", "profile_id": "Default",
                 "name": "Default (me@gmail.com)", "path": "C:\\…\\Bookmarks",
                 "account_hint": "me@gmail.com", "note": ""}]},
  {"source": "tor", "label": "Tor Browser", "profiles": [], "help": "Tor Browser 是免安裝版…", "error": null}
]}
```

### `POST /api/import/local`

勾選的設定檔：

```json
{"profiles": ["chrome:Default", "firefox:Profiles/abc.default-release"],
 "account_mode": "auto", "account": "", "preview": true, "extra": [], "mode": "add"}
```

或手動指定路徑：`{"source": "tor", "path": "D:\\Tor Browser", "account_mode": "auto"}`。

- `account_mode: "auto"`：每個設定檔用自己的 `account_hint`（沒有就用設定檔名稱）當帳號；
  `"fixed"`：全部用 `account`
- `mode`：`"add"`（預設，增量）或 `"replace"`（取代全部資料，見上方「取代模式」）
- `preview: true`：只讀不寫，每個設定檔回傳筆數、資料夾數與最多 5 個範例標題，另回 `current_bookmarks`
- 回應：

```json
{"preview": false, "mode": "add", "table_url": "/",
 "totals": {"parsed": 120, "inserted": 100, "new_locations": 5, "existing": 20, "missing": 3,
            "reappeared": 0, "skipped": 20},
 "results": [{"key": "chrome:Default", "name": "Default", "source": "chrome", "account": "me@gmail.com",
              "parsed": 120, "inserted": 100, "new_locations": 5, "existing": 20, "missing": 3,
              "reappeared": 0, "skipped": 20, "error": null}]}
```

`skipped` 是 `existing` 的舊名稱（相容用）。取代模式另回 `deleted`（刪掉幾筆舊書籤）與 `batch_id`（變更紀錄批次）。

增量模式：單一設定檔失敗（找不到、被鎖、格式不支援）只會在該列的 `error` 顯示，其他照常匯入；
取代模式：任何一個失敗就回 400，什麼都不改。沒有任何設定檔時回 400。
增量匯入不建立變更紀錄批次（同 `POST /import`）；取代模式會。

### `POST /import`（原有表單）

上傳檔案或貼上內容，經 `parse_bookmarks()` → `parse_file()` 自動判斷格式（Netscape HTML、
Chromium JSON、Firefox 備份 JSON），以 `source_key = upload:<帳號>/<檔名>` 增量匯入（不標記移除）。

### 完整備份

`export_io.make_backup()` 每筆書籤多一個 `locations` 陣列；`restore_backup_replace()` 還原位置。
沒有 `locations` 的舊備份會由 `folder` / `account` 產生一個 `legacy:` 位置；舊備份裡同網址在多個帳號的列
會合併成一筆（位置都保留，標籤依上面的合併規則取較好的）。
