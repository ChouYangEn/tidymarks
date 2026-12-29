"""Plain-language helpers for the 寫回瀏覽器 wizard on /export.

* :func:`friendly_name` - "Chrome — 工作用（me@example.com）" for a profile card.
* :func:`sync_state` - is this profile's bookmark store synced to the cloud? Read-only,
  from the profile's own files (see docs/EXPORT.md "技術說明：同步偵測").
* :func:`checklist` - the "準備" step: one plain action per item, re-checkable.

Every function here only *reads* browser files; nothing is ever written.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from . import bookmark_sources as bsrc
from . import browser_writeback as wb

SHORT_LABELS = {"chrome": "Chrome", "edge": "Edge", "brave": "Brave", "vivaldi": "Vivaldi",
                "chromium": "Chromium", "firefox": "Firefox", "tor": "Tor Browser",
                "duckduckgo": "DuckDuckGo"}
STATE_LABELS = {"on": "已開啟同步", "off": "沒有同步", "unknown": "不確定有沒有同步"}
CLOUD = {"edge": "Microsoft", "firefox": "Firefox", "tor": "Firefox"}

CHROME_CLEAR_URL = "https://chrome.google.com/data"
HELP_LINKS = {
    "chrome_sync": "https://support.google.com/chrome/answer/185277?hl=zh-Hant",
    "chrome_account": "https://support.google.com/chrome/answer/165139?hl=zh-Hant",
    "edge_sync": "https://support.microsoft.com/topic/be529080-f2e9-b642-538f-976956b8da6b",
    "edge_reset": "https://learn.microsoft.com/deployedge/edge-learnmore-reset-data-in-cloud",
}


def short_label(source_id: str) -> str:
    if source_id in SHORT_LABELS:
        return SHORT_LABELS[source_id]
    try:
        return bsrc.get_source(source_id).label
    except KeyError:
        return source_id


def friendly_name(profile) -> str:
    """Browser — profile name（email）, without directory names like "Profile 5"."""
    extra = profile.extra or {}
    display = (extra.get("display_name") or "").strip()
    email = (extra.get("email") or "").strip()
    if not display:
        display = re.sub(r"（.*）$", "", profile.name or "").strip()
    head = f"{short_label(profile.source_id)} — {display or '預設'}"
    return f"{head}（{email}）" if email and email not in display else head


# ================================================================ sync detection
def _json(path: Path):
    try:
        return json.loads(Path(path).read_bytes().decode("utf-8-sig"))
    except (OSError, ValueError):
        return None


def _get(d, dotted, default=None):
    for part in dotted.split("."):
        if not isinstance(d, dict) or part not in d:
            return default
        d = d[part]
    return d


def _result(state, kind="none", reasons=(), account=""):
    return {"state": state, "kind": kind, "label": STATE_LABELS[state],
            "reasons": list(reasons), "account": account}


def chromium_sync_state(profile_dir: Path, info: dict | None = None) -> dict:
    """Bookmark sync of a Chromium profile directory.

    kind ``account``: newer Chrome signed in *without* the old "full Sync": the bookmarks
    live in ``AccountBookmarks`` and are always tied to the Google account. We never
    write there (Chrome drops an account store whose sync data does not match and
    downloads it again), so these profiles need no sync preparation - we write to the
    "only on this device" store instead.
    kind ``full``: classic Sync (Edge, older Chrome): ``Bookmarks`` itself is synced;
    a write is merged with the cloud on next start, so moves / removals can come back.
    """
    profile_dir = Path(profile_dir)
    if info is None:
        ls = _json(profile_dir.parent / "Local State") or {}
        info = _get(ls, "profile.info_cache", {}).get(profile_dir.name) or {}
    email = (info.get("user_name") or "").strip()
    reasons = []
    acc = profile_dir / "AccountBookmarks"
    if acc.is_file():
        reasons.append("有 AccountBookmarks：書籤存在登入的帳號裡（帳號儲存區）")
        return _result("on", "account", reasons, email)
    local = _json(profile_dir / "Bookmarks") if (profile_dir / "Bookmarks").is_file() else {}
    if local is None:
        reasons.append("Bookmarks 讀不到")
    elif local.get("sync_metadata"):
        reasons.append("Bookmarks 裡有 sync_metadata（上次存檔時正在同步）")
        return _result("on", "full", reasons, email)
    prefs = _json(profile_dir / "Preferences")
    if prefs is None:
        reasons.append("Preferences 讀不到")
        return _result("unknown", "none", reasons, email)
    consented = bool(_get(prefs, "google.services.consented_to_sync")) or \
        bool(info.get("is_consented_primary_account"))
    if info.get("edge_sync_enabled") is True:
        consented = True
        reasons.append("Local State: edge_sync_enabled")
    if not consented:
        reasons.append("沒有同步同意（consented_to_sync / is_consented_primary_account 都不是 true）")
        if not email and not info.get("gaia_id"):
            reasons.append("沒有登入帳號")
        return _result("off", "none", reasons, email)
    everything = _get(prefs, "sync.keep_everything_synced")
    bookmarks = _get(prefs, "sync.bookmarks")
    if everything is False and bookmarks is False:
        reasons.append("已同步帳號，但書籤（我的最愛）的同步開關是關的")
        return _result("off", "none", reasons, email)
    reasons.append("帳號已開啟同步，書籤類型沒有被關掉"
                   f"（keep_everything_synced={everything}, bookmarks={bookmarks}）")
    return _result("on", "full", reasons, email)


def gecko_sync_state(profile_dir: Path) -> dict:
    try:
        text = (Path(profile_dir) / "prefs.js").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return _result("unknown", reasons=["prefs.js 讀不到"])
    user = re.search(r'user_pref\("services\.sync\.username",\s*"([^"]*)"\)', text)
    if not user:
        return _result("off", reasons=["prefs.js 沒有 services.sync.username（沒登入 Firefox 帳號）"])
    if re.search(r'user_pref\("services\.sync\.engine\.bookmarks",\s*false\)', text):
        return _result("off", reasons=["services.sync.engine.bookmarks = false"], account=user.group(1))
    return _result("on", "full", ["prefs.js 有 services.sync.username"], user.group(1))


def sync_state(profile) -> dict:
    try:
        fam = bsrc.get_source(profile.source_id).family
    except KeyError:
        fam = ""
    try:
        if fam == "chromium":
            return chromium_sync_state(wb.ChromiumWriteback.profile_dir(profile))
        if fam == "gecko":
            return gecko_sync_state(Path(profile.path).parent)
    except OSError as e:   # pragma: no cover - permissions etc.
        return _result("unknown", reasons=[f"{type(e).__name__}: {e}"])
    return _result("unknown", reasons=["這個瀏覽器的同步狀態無法從檔案判斷"])


# ================================================================ checklist
def _close_item(source_id, running):
    name = short_label(source_id)
    how = [f"關掉 {name} 的所有視窗。",
           f"看看螢幕右下角的工具列（時間旁邊的 ^ 小箭頭裡），如果有 {name} 的圖示，按右鍵 →「結束」。"]
    if source_id == "edge":
        how.append("Edge 常常關了視窗還在背景跑：設定 → 系統與效能，把「啟動加速」和"
                   "「在 Microsoft Edge 關閉後繼續執行背景延伸模組及應用程式」關掉。")
    elif source_id == "chrome":
        how.append("Chrome 也可能在背景跑：設定 → 系統，把「關閉 Google Chrome 後繼續執行背景應用程式」關掉。")
    how.append("還是不行的話：按 Ctrl + Shift + Esc 打開工作管理員，把它結束掉。")
    return {"id": "close", "title": f"請把 {name} 完全關掉（包括右下角工具列的圖示）",
            "how": how, "checkable": True,
            "ok": None if running is None else (running is False),
            "status": {True: "已經關掉了", False: f"{name} 還開著", None: "無法確認，請自己確定它已關閉"}[
                None if running is None else (running is False)]}


def _sync_items(source_id, sync):
    name = short_label(source_id)
    cloud = CLOUD.get(source_id, "Google")
    why = f"不然 {cloud} 會把雲端上的舊書籤再放回來。"
    if source_id == "edge":
        off_how = ["打開 Edge，點右上角的「⋯」→「設定」。",
                   "點左邊的「設定檔」→「同步」。",
                   "把「我的最愛」的開關關掉。"]
        clear_how = ["還在剛剛的「同步」頁面，往下找「仍有同步問題嗎？」，點開。",
                     "按「重設同步」。如果問你重設後要不要繼續同步，選不要。",
                     "等它跑完（可能要一兩分鐘），不要中途關掉 Edge。"]
        links = [{"label": "Microsoft 說明：同步設定", "url": HELP_LINKS["edge_sync"]},
                 {"label": "Microsoft 說明：重設雲端資料", "url": HELP_LINKS["edge_reset"]}]
        clear_note = "這會清掉 Microsoft 雲端上的 Edge 同步資料；這台電腦上的資料不受影響，之後打開同步會再上傳。"
    else:
        off_how = [f"打開 {name}，點右上角的頭像。",
                   "點「同步功能已開啟」→「關閉」（新版 Chrome 叫「登出 Chrome」）。"]
        clear_how = ["用這個 Chrome 打開下面這個網址（可以按「複製」再貼到網址列）：",
                     CHROME_CLEAR_URL,
                     "按頁面最下面的「刪除資料」（或「清除資料」）→ 確定。"]
        links = [{"label": "Google 說明：登入與同步", "url": HELP_LINKS["chrome_sync"]}]
        clear_note = "這會清掉 Google 雲端上的 Chrome 同步資料；這台電腦上的資料不受影響，之後打開同步會再上傳。"
    return [
        {"id": "sync_off", "title": "先暫停同步", "why": why, "how": off_how, "links": links,
         "checkable": True, "override": True,   # detection can lag: the user may confirm by hand
         "ok": sync["state"] == "off" if sync["state"] != "unknown" else None,
         "status": {"on": "還在同步（設定改完約要幾秒才會存檔，或先關掉瀏覽器再檢查）",
                    "off": "已經沒有同步了", "unknown": "無法確認，請照步驟做完後按「我做好了」"}[sync["state"]]},
        {"id": "cloud_clear", "title": "清掉雲端上的舊書籤", "why": why, "how": clear_how,
         "copy": CHROME_CLEAR_URL if source_id != "edge" else "", "note": clear_note,
         "links": links, "checkable": False, "ok": None, "status": ""},
    ]


def checklist(profile, mode: str, *, running=None, sync=None) -> dict:
    """Items for the 準備 step. ``ok``: True / False / None (= the user confirms by hand)."""
    sync = sync or sync_state(profile)
    strategy = wb.strategy_for(profile)
    items, notes = [], []
    alternative = None
    if strategy.direct:
        if sync["state"] == "on" and sync["kind"] == "account":
            notes.append("這個設定檔的書籤存在 Google 帳戶裡。為了不被雲端蓋掉，整理好的書籤會放在"
                         "「只存在這台電腦」的區域；帳戶裡原本的書籤不會被改動，確認新的沒問題後，"
                         "你可以自己在書籤管理員刪掉舊的。")
        elif sync["state"] != "off" and mode in ("replace", "merge"):
            items += _sync_items(profile.source_id, sync)
            if mode == "merge":
                alternative = {"mode": "add", "label": "改成「只加新的書籤（不搬動）」",
                               "text": "不想動同步設定的話：只把還沒有的書籤加進去，開著同步也安全。"}
        items.append(_close_item(profile.source_id, running if running is not None
                                 else wb.is_browser_running(profile.source_id)))
    ready = all(i["ok"] is not False for i in items if i["checkable"])
    after = []
    if strategy.direct:
        after.append("重新打開瀏覽器，看看書籤是不是整理好的樣子。")
        if any(i["id"] == "sync_off" for i in items):
            after.append("確認沒問題後，再把同步打開（照剛剛關掉的地方，把開關打開），雲端就會換成這份。")
    return {"items": items, "notes": notes, "alternative": alternative, "ready": ready,
            "after": after, "sync": sync}
