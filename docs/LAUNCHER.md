# 在瀏覽器開啟（Launcher）

在「書籤表格」勾選書籤（或在「分群顯示」勾選群組）→「在瀏覽器開啟…」，可以指定：

| 選項 | 說明 |
|---|---|
| 瀏覽器／設定檔 | 本機找到的瀏覽器與設定檔（和「匯入」頁用同一套偵測）；「上次使用的設定檔」＝不指定設定檔 |
| 隱私視窗 | Chrome / Brave / Vivaldi / Chromium `--incognito`、Edge `--inprivate`、Firefox `-private-window`；Tor 一律隱私 |
| 視窗 | 全部同一個視窗／每個網址一個視窗／每組一個視窗（依資料夾、帳號、某個標籤欄；分群頁＝每個群組） |
| 顯示 | 直接顯示在前面／背景開啟（最小化到工作列，不搶焦點） |
| 開在目前的虛擬桌面 | 預設開啟：一律開**新**視窗 |
| 預覽命令 | 顯示實際會執行的命令列（`dry_run`，不會真的開） |

上次的選擇記在瀏覽器的 localStorage。超過 20 個分頁會先確認，單次上限 500 個。

## 各瀏覽器支援度

| 瀏覽器 | 設定檔 | 隱私 | 新視窗 | 背景 | 備註 |
|---|---|---|---|---|---|
| Chrome / Edge / Brave / Vivaldi / Chromium | ✅ `--profile-directory` | ✅ | ✅ `--new-window` | ⚠️ 盡力而為 | 已在執行時命令交給既有程序 |
| Firefox | ✅ 預設設定檔不帶參數；其他用 `-P <名稱>` | ⚠️ 私密網址一律進同一個私密視窗 | ✅ `-new-window` + `-new-tab` | ⚠️ 盡力而為 | 不加 `-no-remote`，已開著的同設定檔會接手 |
| Tor Browser | 一個安裝＝一個目標 | 永遠隱私 | ✅ | ⚠️ | 未實機驗證；已在執行時部分版本會說「已在執行」 |
| DuckDuckGo | ❌ | ❌ | ❌ | ❌ | 沒有公開命令列參數；Windows 版找得到才能用（未驗證），否則設為預設瀏覽器改用下一列 |
| 系統預設瀏覽器 | ❌ | ❌ | 第一個網址要求新視窗 | ❌ | Python `webbrowser` |

### 虛擬桌面

Windows 沒有公開 API 可以把視窗移到別的虛擬桌面。但**新建立的視窗一定出現在目前的桌面**，
把網址塞進既有視窗才可能讓 Windows 跳到那個視窗所在的桌面。所以：

- 勾「開在目前的虛擬桌面」（預設）→ 一律加 `--new-window` / `-new-window`。
- 取消勾選且選「同一個視窗」→ 網址加進瀏覽器現有的視窗（可能跳桌面）。
- 若另外裝了 `pyvda`（非必要相依），新視窗還會再被釘到目前桌面一次。

### 背景開啟

瀏覽器已在執行時，我們啟動的程序只是把網址交給既有程序就結束，`STARTUPINFO` 的
`SW_SHOWMINNOACTIVE` 只對「冷啟動」有效。所以開啟後會（Windows，ctypes，不需 pywin32）：

1. 開啟前記下該瀏覽器（視窗類別 `Chrome_WidgetWin_1` / `MozillaWindowClass` + 執行檔名）的所有頂層視窗；
2. 開啟後最多等 6 秒，找出新出現的視窗，以 `SW_SHOWMINNOACTIVE` 最小化（不啟用）；
3. 若焦點被新視窗搶走，交還給原本的視窗（Windows 的前景鎖定可能拒絕，屬盡力而為）。

視窗可能會先閃一下再縮到工作列。macOS / Linux 不處理背景（會提示）。

## 安全

- 只開 `http` / `https` / `ftp` / `file` 網址；`javascript:`、`data:`、`chrome://`、`about:`、以 `-` 開頭的字串都會被略過。
- 一律用 argv 清單啟動（`shell=False`）；Chromium 在網址前加 `--`，網址不可能被當成參數。
- API 只接受本機請求、只接受 JSON（跨站 `<form>` 無法送 JSON）；目標必須是偵測到的瀏覽器與設定檔，否則 400。
- 測試模式（`TESTING`）沒有注入假的 `LAUNCH_POPEN` / `LAUNCH_OPEN_URL` 時拒絕開啟。

## API

`GET /api/launch/targets` → `{targets: [{id, label, available, exe, capabilities, notes, profiles: [{key, name, available}]}], confirm_over, max_urls, pyvda}`

`POST /api/launch`（JSON）：

```json
{
  "target": "chrome:Profile 5",
  "bookmark_ids": [1, 2, 3],
  "urls": ["https://example.com"],
  "groups": [{"name": "群組 1", "bookmark_ids": [4, 5]}],
  "group_by": "folder | account | tag:<欄位 key>",
  "options": {"private": false, "window": "same|separate|group", "focus": "front|background", "desktop": "current|any"},
  "dry_run": true,
  "confirm": false
}
```

回傳 `{target, commands: [{argv, display, urls, group}], groups, warnings, skipped, url_count, launched}`；
超過 20 個網址且沒有 `confirm` → 409 `need_confirm`。

## 新增一種瀏覽器

`app/services/launcher/strategies.py` 加一個子類別並 `@register_strategy`，`id` 和匯入 adapter 相同
（設定檔就會自動出現）。Chromium 系只要設定 `id`、`label`、`exe_name`、`win_rels`、`mac_app`、`linux_bins`。
需要實作的只有 `find_exe(sysenv, profile)` 與 `build(exe, profile, groups, opts)`，測試用假的 `SysEnv` 即可。
