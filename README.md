# TidyMarks — 書籤整理器

**把每個瀏覽器、每個帳號的書籤收進一張表，讓本機 AI 幫你分類，整理好再寫回瀏覽器。**
*Collect bookmarks from all your browsers and profiles, tag them with a local LLM + rules, cluster them into folders, and write the result back.*

> **一鍵掃描本機 Chrome / Edge / Firefox / Tor / DuckDuckGo（含多個 profile）→ 規則＋本機 LLM 自動上標籤 → 自動分群成資料夾 → 寫回瀏覽器。預設全部在你的電腦上跑：書籤不上傳、不需要雲端 AI 帳號（也可以選用 OpenAI／Claude／Gemini）。**

**看圖文介紹與畫面：[TidyMarks 專案介紹](https://chouyangen.github.io/tidymarks/showcase/)**（GitHub Pages，原始檔：[docs/showcase/index.html](docs/showcase/index.html)）

**三步開始**（第一次要先[安裝](#安裝)）：

1. 從開始功能表開 **TidyMarks**（原始碼版：雙擊 `start.bat`），瀏覽器會自動打開。
2. 到「**匯入**」按「**掃描本機瀏覽器**」，勾選要收的 profile，先預覽再匯入。
3. 到「**LLM 設定**」接上 LM Studio／Ollama，回「**表格**」按「AI 分類全部空白欄位」；整理完在「**匯出**」寫回瀏覽器。

---

## 為什麼用它

| | |
|---|---|
| **一次收齊所有書籤** | 掃描本機 Chrome、Edge、Brave、Vivaldi、Firefox、Tor、DuckDuckGo 的每一個 profile，不用一個個「匯出書籤」。各家格式（Chromium JSON、Firefox places、Netscape HTML…）都由各自的轉接器（strategy pattern）轉成同一種格式，之後加新瀏覽器不會弄壞舊的（[docs/IMPORT.md](docs/IMPORT.md)）。 |
| **增量匯入，不會重複、不會遺失** | 一個網址只算一筆，標籤只要決定一次；同一個網址放在好幾個資料夾、好幾個帳號，全部記成它的「位置」。重新掃描只加新的；瀏覽器裡刪掉的書籤不會從這裡消失，而是標成「已從瀏覽器移除」。 |
| **AI＋規則自動分類，你說了算** | 標籤欄位由你自己的 JSON「標籤定義」決定（問句＋分類＋判斷標準）。規則（網域、IP、資料夾、正則…）先跑，剩下的交給本機 LLM；你手動改的格子自動 🔒 鎖定，之後重跑都不會蓋掉。 |
| **每一格都能還原** | 變更紀錄逐格列出「原本 → 改成 → 目前」，挑幾格還原就好，之後又改過的會標成衝突。 |
| **自動分群成資料夾** | 標籤轉向量 → PCA → 分群，自動決定群數、依最常見的標籤命名資料夾，大群再分子資料夾。 |
| **整理完寫回瀏覽器** | 一部分一部分慢慢整理，隨時以「增量」或「覆蓋」寫回指定瀏覽器／profile；Chrome 系直接寫回且**寫回前自動備份**，Firefox／Tor 產生官方還原用的檔案。也能匯出 CSV／Excel／JSON／書籤 HTML。 |
| **用指定瀏覽器開一組書籤** | 勾幾筆書籤（或整個分群），選瀏覽器、profile、一般或無痕，決定開在同一個視窗或分開、前景或背景、目前的虛擬桌面或否。 |
| **資料全在本機** | Flask＋SQLite，只聽 127.0.0.1。LLM 預設用你自己電腦上的 LM Studio／Ollama（或你自己的 LLMOP 閘道）；沒有遙測、不需要任何帳號。想用雲端模型（OpenAI、Claude、Gemini…）可以自己選，畫面會清楚標示書籤會送到哪家公司。 |

## 目前狀態：早期版本 0.x

- **有做到**：上面列的功能都有自動測試（`pytest`，用模擬的 LLM），主要流程用瀏覽器走過。
- **還沒驗證**：作者還沒用真的 LM Studio／Ollama 大量跑過分類；「寫回瀏覽器」與「用指定瀏覽器開啟」是新功能，各家瀏覽器版本還沒廣泛試過；macOS／Linux 只有原始碼版、沒有實際跑過；安裝檔沒有程式碼簽章。
- **建議**：第一次寫回瀏覽器前先用「增量」模式、少量書籤試一次；Chrome 系寫回時瀏覽器要先關掉。
- 有問題請到 [Issues](https://github.com/ChouYangEn/tidymarks/issues) 回報（請不要貼出你的書籤內容）。

## 使用前須知

- **需不需要 AI**：不一定。匯入、表格、規則、手動標籤、分群、匯出都不需要 LLM；要「AI 自動分類」時才需要一個 OpenAI 相容的本機模型伺服器（LM Studio、Ollama），建議 Qwen3 8B 這一級的模型。
- **資料存在哪裡**：安裝版在 `%LOCALAPPDATA%\TidyMarks\data`（解除安裝時會問要不要保留）；原始碼版在 repo 的 `data/`（已在 `.gitignore`，不會進版控）。
- **標籤定義**：預設值是版控中的 `data/schema.example.json`；你的 `schema.json` 不存在時自動從它複製一份，之後在「標籤定義」頁的修改只寫進你自己的 `schema.json`。想恢復預設就刪掉 `schema.json`。

---

## 安裝

### 方法一：Windows 安裝檔（不用裝 Python）

1. 到 [Releases 的最新版](https://github.com/ChouYangEn/tidymarks/releases/latest) 下載 `TidyMarks-Setup-x.y.z.exe`（Windows 10／11 64 位元），雙擊安裝，不需要系統管理員。出現「Windows 已保護您的電腦」時按「其他資訊」→「仍要執行」（安裝檔沒有簽章；可用同頁的 `.sha256` 核對）。
2. 從開始功能表或桌面的 **TidyMarks** 啟動：會出現一個小視窗（使用期間不要關，關掉就結束），瀏覽器自動打開。小視窗有「開啟網頁」「資料夾」「記錄檔」「結束」。
3. 已經在執行時再點捷徑，只會再打開瀏覽器。

打包方式與自己建安裝檔見 [docs/RELEASE.md](docs/RELEASE.md)。

### 方法二：從原始碼執行（Windows／macOS／Linux）

需要 Python 3.10 以上（建議 3.11／3.12）。

- **Windows**：雙擊 `start.bat`。第一次會自動建 `.venv` 並安裝套件，之後直接啟動並打開瀏覽器；黑色視窗是伺服器記錄（`Ctrl+C` 結束）。
- **手動**：

```bash
git clone https://github.com/ChouYangEn/tidymarks.git
cd tidymarks
python -m venv .venv
.venv\Scripts\activate            # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
python run.py                     # http://127.0.0.1:5000（開發模式）
# 或：python starter.pyw --console   # 自動找空的埠並打開瀏覽器
```

想先試試：「匯入」頁上傳 repo 附的 `data/sample_bookmarks.html`（31 筆範例書籤）。

## LLM 設定

打開導覽列 **「LLM 設定」**（`/settings`）在網頁上設定，存檔立刻生效，不用改環境變數、不用重開：
- 按「＋ 新增模型」選一家：**這台電腦**（LM Studio／Ollama，書籤不離開電腦）、**OpenAI**、**Anthropic Claude**、**Google Gemini**、
  **其他相容服務**（OpenRouter、Groq、DeepSeek、Mistral 或自填網址），或 **LLMOP**。貼上金鑰（「怎麼拿到金鑰？」有連結）、「取得模型清單」選模型。
- 頁面最上面的「**試問一句**」直接問選好的模型，顯示回答、花了幾秒，以及白話的狀態（可以用／金鑰錯誤／連不上／模型名稱不對）。
- 選雲端服務時，書籤的網址和標題會送到該公司分類；程式不會自己從本機模型換成雲端。金鑰只存在本機設定檔，畫面只顯示遮罩。
- 備用順序、逾時、Q6／Q8、五步連線測試、呼叫紀錄收在每張卡片的「進階」「技術細節」。

設定存在 `llm_settings.json`（原始碼版在 `data/`，gitignore）。第一次執行會用 `.env` / 環境變數（見 `.env.example`）當初始值。
細節（逾時、思考型模型的 max_tokens、錯誤意思）見 [docs/LLM_SETUP.md](docs/LLM_SETUP.md)。

## 頁面

| 頁面 | 功能 |
|---|---|
| **匯入** `/import` | 「掃描本機瀏覽器」直接讀取 Chrome / Edge / Brave / Vivaldi / Firefox / Tor / DuckDuckGo 的書籤（勾選 profile、先預覽），可手動指定路徑（可攜版 Tor）；或上傳任何瀏覽器「匯出書籤」的 HTML、Chromium `Bookmarks` JSON、Firefox 備份 JSON（可多檔）。增量匯入：同一網址只存一筆，所有資料夾／帳號記成位置。見 [docs/IMPORT.md](docs/IMPORT.md) |
| **表格** `/` | 固定欄：名稱、網址、資料夾（位置）、帳號、加入時間；其後每一欄來自標籤定義。下拉手動修改（綠＝手動，藍＝AI，橘＝規則；🔒＝已鎖定）、篩選、排序、分頁；每欄「只填空白」「整欄重算」「只跑規則」；勾選列後「重新分類…」、用指定瀏覽器開啟 |
| **標籤定義** `/schema` | 編輯你的 `schema.json`（每欄：key、question、description、multi、weight、categories[name, criteria]）。儲存時比對差異並逐項詢問：分類改名是否替換既有標籤、刪除是否清除、準則變更是否重跑 AI；未存檔時按鈕旁顯示「有未儲存的修改」。每欄可寫規則（網址／網域／IP／資料夾…，規則先於 AI），「測試規則」先預覽，見 [docs/RULES.md](docs/RULES.md) |
| **LLM 設定** `/settings` | 新增模型（本機 LM Studio／Ollama、OpenAI、Claude、Gemini、其他相容服務、LLMOP）、金鑰、模型清單、「試問一句」；進階：備用順序、Q6/Q8、逾時與 max_tokens、五步連線測試、呼叫統計 |
| **分群顯示** `/clusters` | 標籤 multi-hot 向量（依權重，可加原始資料夾 / LLM embedding）→ PCA → 階層式或 KMeans 分群（自動以輪廓係數選 k）→ 依多數標籤命名資料夾；2D 散佈圖；勾選群組匯出或開啟 |
| **匯出** `/export` | 寫回瀏覽器（增量／覆蓋，先預覽，寫回前備份）；表格匯出 CSV（Excel 不亂碼）/ XLSX / JSON；依標籤組成資料夾樹的書籤 HTML；給外部 AI 的待分類檔；回匯修改後的檔案；完整備份 / 還原 |
| **變更紀錄** `/history` | 每次手動修改、AI 工作、套用規則、定義遷移、回匯、刪除都分批記錄；展開看每格原本 → 改成，勾選要的項目還原。見 [docs/HISTORY.md](docs/HISTORY.md) |

## 開發

```bash
pip install -r requirements.txt
python -m pytest -q          # 使用 LLM_BACKEND=fake，不需模型
```

架構與模組合約見 [ARCHITECTURE.md](ARCHITECTURE.md)；打包與發佈見 [docs/RELEASE.md](docs/RELEASE.md)。

## 授權

[MIT](LICENSE)：可以自由使用、修改、散布（含商業用途），保留版權聲明即可。

---

## English summary

**TidyMarks** is a local, privacy-first bookmark organiser (Python · Flask · SQLite, UI in Traditional Chinese).

- **Import from every local browser profile in one click** – Chrome, Edge, Brave, Vivaldi, Firefox, Tor, DuckDuckGo – through pluggable adapters into one canonical format. Imports are incremental: one row per URL, every folder/profile it appears in is kept as a *location*, and bookmarks deleted in the browser are kept and flagged instead of lost.
- **Tag with rules + a local LLM** (LM Studio / Ollama, OpenAI-compatible) using your own JSON tag definitions; manual edits are locked; a per-cell change history lets you restore exactly what you want.
- **Cluster** bookmarks into named folders (PCA + hierarchical/KMeans), **write them back** to a browser profile (merge or replace, with an automatic backup first), or export CSV/XLSX/JSON/HTML.
- **Open** a set of bookmarks in a chosen browser/profile, normal or private, in one or separate windows, foreground or background.
- Everything runs on your machine; nothing is uploaded.

Install: Windows installer from [Releases](https://github.com/ChouYangEn/tidymarks/releases/latest), or run from source (`pip install -r requirements.txt && python run.py`).
