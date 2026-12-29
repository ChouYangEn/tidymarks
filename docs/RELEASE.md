# 打包與發佈

> 回到 [README](../README.md#安裝)

Windows 安裝檔 `BookmarkTagger-Setup-<版本>.exe` 的作法和作者的另一個專案 [KaraStrum](https://github.com/ChouYangEn/KaraStrum) 相同：
**可攜式 CPython 3.11 + 程式檔 + Inno Setup 的「目前使用者」安裝檔**，不用 PyInstaller，也沒有自己編譯的 exe；
捷徑直接執行內附的 `pythonw.exe starter.pyw`。和 KaraStrum 不同的是本專案的套件不大，所以 Flask、numpy、scikit-learn 等
**在建置時就裝進安裝檔**，使用者第一次啟動不用再下載任何東西（可離線安裝）。

| 檔案 | 用途 |
|---|---|
| `starter.pyw` | 啟動器：找空的埠（優先上次用的，否則從 5000 起）、只綁 127.0.0.1、啟動伺服器、開瀏覽器、顯示小視窗；已在執行時只開瀏覽器；`--console`（原始碼版 `start.bat` 用）、`--stop`、`--no-browser`、`--port` |
| `start.bat` | 原始碼版：第一次自動建 `.venv` 並安裝 `requirements.txt`，之後執行 `starter.pyw --console` |
| `VERSION` | 版本號（唯一來源，`X.Y.Z`） |
| `packaging/build.ps1` | 建置安裝檔（見下） |
| `packaging/bookmark-tagger.iss` | Inno Setup 腳本 |
| `packaging/constraints.txt` | 安裝檔內附套件的版本 |
| `packaging/bookmark-tagger.ico`、`make_icon.py` | 圖示（`python packaging/make_icon.py` 重畫） |
| `.github/workflows/release.yml` | 每次 push 跑測試；推 `vX.Y.Z` tag 時建安裝檔並建立**草稿** release |

## 安裝後的資料夾

不需要系統管理員，不寫 HKLM。

| 位置 | 內容 |
|---|---|
| `%LOCALAPPDATA%\Programs\BookmarkTagger\` | 程式：`python\`（CPython＋套件）、`app\`（程式、`data\schema.example.json`、`data\sample_bookmarks.html`）。升級時整個換掉 |
| `%LOCALAPPDATA%\BookmarkTagger\data\` | 使用者資料：`app.db`（書籤、標籤、變更紀錄）、`schema.json`（標籤定義；第一次啟動從內附的 `schema.example.json` 複製）、`llm_settings.json`、`uploads\`、`secret_key` |
| `%LOCALAPPDATA%\BookmarkTagger\logs\` | `starter.log`（啟動器與伺服器記錄，超過 2 MB 改名 `starter.prev.log`） |
| `%LOCALAPPDATA%\BookmarkTagger\run\starter.json` | 執行中的埠、PID、結束用 token（`starter.pyw --stop`、安裝／解除安裝用） |

設定環境變數 `BOOKMARK_TAGGER_HOME` 可以把上面的 `%LOCALAPPDATA%\BookmarkTagger` 換到別處（測試、可攜用）。
啟動器把這些路徑以 `DATABASE`、`SCHEMA_PATH`、`SCHEMA_EXAMPLE_PATH`、`LLM_SETTINGS_PATH`、`SECRET_KEY` 環境變數交給程式，`app/config.py` 不用改；已經設定的環境變數優先。
原始碼版（`python run.py` 或 `start.bat`）照舊使用 repo 的 `data\`。

解除安裝會刪除程式、`logs\`、`run\`，並**詢問**是否刪除 `data\`（預設「否」，保留書籤資料）。

## 建置安裝檔

**前置需求**：Windows 10／11 x64、Windows PowerShell 5.1、網路（github.com、raw.githubusercontent.com、pypi.org）。
不需要事先裝 Python 或 Inno Setup：建置用下載回來的 CPython；找不到 `ISCC.exe` 時會下載 Inno Setup 6.7.4，核對 SHA-256 與簽章後以 portable 模式解到工作資料夾（不寫登錄、不建捷徑）。

```powershell
powershell -ExecutionPolicy Bypass -File packaging\build.ps1              # 完整建置
powershell -ExecutionPolicy Bypass -File packaging\build.ps1 -StageOnly   # 只做到冒煙測試，不編譯安裝檔
```

| 參數 | 預設 | 說明 |
|---|---|---|
| `-Version` | `VERSION` 檔 | 必須是 `X.Y.Z`（Inno Setup 的 VersionInfoVersion 只接受數字） |
| `-WorkDir` | `packaging\_build` | 下載、暫存、portable Inno Setup |
| `-OutDir` | `packaging\dist` | 產物 |
| `-Iscc` | 自動尋找 | 指定 `ISCC.exe` |
| `-MaxMB` | 150 | 安裝檔超過就讓建置失敗 |
| `-StageOnly` | | 不編譯安裝檔 |
| `-SkipSmokeTest` | | 不跑冒煙測試 |

步驟：下載並驗證 CPython → 把 `requirements.txt`（去掉 pytest）依 `constraints.txt` 裝進去（只用 wheel）→ 複製程式檔 →
**冒煙測試**（用暫存的 `BOOKMARK_TAGGER_HOME` 啟動 `starter.pyw --console`，確認 `/__starter__/ping` 與首頁回 200、`schema.json` 已從範例建立，再 `--stop`）→
編譯 `.iss` → 寫 `.sha256`。產物：`packaging\dist\BookmarkTagger-Setup-X.Y.Z.exe` 與 `.exe.sha256`（`packaging/.gitignore` 已排除）。

## 發佈新版本

1. `main` 上 `python -m pytest -q` 全過。
2. 改 `VERSION`（`X.Y.Z`），commit：`git commit -m "release: vX.Y.Z"`。
3. 本機建一次安裝檔並實際安裝試用：啟動、匯入、表格、寫回瀏覽器前的備份、解除安裝時保留資料。
   在已裝舊版的電腦上直接執行新安裝檔，確認是**就地升級**（同一個 AppId，`%LOCALAPPDATA%\BookmarkTagger\data` 沒被動到）。
4. `git tag -a vX.Y.Z -m "Bookmark Tagger vX.Y.Z"`、`git push origin main vX.Y.Z`。
5. GitHub Actions（`ci-release`）跑完測試後建安裝檔，建立一個**草稿** release，附上 `BookmarkTagger-Setup-X.Y.Z.exe` 與 `.sha256`；tag 和 `VERSION` 不一致時會失敗。
6. 到 Releases 頁編輯草稿：寫上這版的變更，按 **Publish release**。
   不用 CI 也可以手動：`gh release create vX.Y.Z packaging/dist/BookmarkTagger-Setup-X.Y.Z.exe packaging/dist/BookmarkTagger-Setup-X.Y.Z.exe.sha256 --title "Bookmark Tagger X.Y.Z"`。

安裝檔沒有程式碼簽章，使用者第一次執行會看到「Windows 已保護您的電腦」，要按「其他資訊」→「仍要執行」（README 有寫）。
