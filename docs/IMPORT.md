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

外部只透過 `app/services/bookmark_import.py`（`parse_bookmarks`、`insert_bookmarks`）與
`app/blueprints/importer.py`（API）使用它們。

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

- 只保留 `http://`、`https://`、`ftp://`、`file:` 網址（丟掉 `javascript:`、`place:`、`about:`、`chrome://` …）
- 標題的空白摺疊成一個；空標題 → 網址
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
 "account_mode": "auto", "account": "", "preview": true, "extra": []}
```

或手動指定路徑：`{"source": "tor", "path": "D:\\Tor Browser", "account_mode": "auto"}`。

- `account_mode: "auto"`：每個設定檔用自己的 `account_hint`（沒有就用設定檔名稱）當帳號；
  `"fixed"`：全部用 `account`
- `preview: true`：只讀不寫，每個設定檔回傳筆數、資料夾數與最多 5 個範例標題
- 回應：

```json
{"preview": false, "table_url": "/",
 "totals": {"parsed": 120, "inserted": 100, "skipped": 20},
 "results": [{"key": "chrome:Default", "name": "Default", "source": "chrome", "account": "me@gmail.com",
              "parsed": 120, "inserted": 100, "skipped": 20, "error": null}]}
```

單一設定檔失敗（找不到、被鎖、格式不支援）只會在該列的 `error` 顯示，其他照常匯入。
沒有任何設定檔時回 400。匯入與上傳表單一樣不建立變更紀錄批次（同 `POST /import`）。

### `POST /import`（原有表單）

上傳檔案或貼上內容，經 `parse_bookmarks()` → `parse_file()` 自動判斷格式（Netscape HTML、
Chromium JSON、Firefox 備份 JSON）。
