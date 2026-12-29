"""Write organised bookmarks back to a browser profile (see docs/EXPORT.md).

Pipeline::

    selected bookmark rows ──build_desired()──▶ DesiredTree (our canonical "what the
    browser should look like": root kind -> folder tree of links)
          │
          └─▶ WritebackStrategy (chosen by the profile's BrowserSource.family)
                 preview(profile, tree, mode, opts)  -> counts + samples (never writes)
                 apply(...)                          -> writes (direct strategies only)
                 files(tree, mode)                   -> downloadable files + steps

Strategies
----------
* ``chromium`` (Chrome / Edge / Brave / Vivaldi / Chromium): writes the profile's
  ``Bookmarks`` (or ``AccountBookmarks``) JSON directly, with a valid checksum,
  fresh ids / guids, after backing up every bookmark file of that store.
  Refuses while the browser runs (it would overwrite the file on exit).
* ``gecko`` (Firefox / Tor): never touches ``places.sqlite``. Replace = a Firefox
  JSON backup restored through 書籤管理 → 匯入及備份 → 還原 (Firefox erases all
  bookmarks and, with Sync on, wipes the server copy and re-uploads). Merge = a
  Netscape HTML file to import.
* anything else (DuckDuckGo ...): Netscape HTML + steps.

Three modes: ``merge`` (增量: place only the selected bookmarks - moving the ones the
browser already has - and leave the rest), ``add`` (只加新的: only bookmarks the browser
does not have yet are added; nothing is moved, renamed or deleted, so a sync merge can
never undo it) and ``replace`` (覆蓋: the profile ends up exactly as our tree).
The plain-language wizard on /export is driven by services/writeback_guide.py.
"""
from __future__ import annotations

import copy
import hashlib
import html
import json
import os
import secrets
import shutil
import subprocess
import sys
import uuid
from abc import ABC, abstractmethod
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from . import bookmark_sources as bsrc
from .bookmark_sources.base import (FOLDER_SEP, FOLDER_SEP_PATCH, ROOT_MENU, ROOT_MOBILE,
                                    ROOT_OTHER, ROOT_TOOLBAR)

MODES = ("merge", "replace", "add")
MODE_LABELS = {"merge": "增量", "replace": "覆蓋", "add": "只加新的"}
LAYOUTS = ("folders", "tags")
ROOT_KINDS = (ROOT_TOOLBAR, ROOT_MENU, ROOT_OTHER, ROOT_MOBILE)
ROOT_LABELS = {ROOT_TOOLBAR: "書籤列", ROOT_MENU: "書籤選單", ROOT_OTHER: "其他書籤",
               ROOT_MOBILE: "行動裝置書籤"}

# First folder segment -> root kind, for rows whose location does not say (lower-case).
ROOT_NAME_GUESS = {
    "bookmarks bar": ROOT_TOOLBAR, "bookmark bar": ROOT_TOOLBAR, "favorites bar": ROOT_TOOLBAR,
    "bookmarks toolbar": ROOT_TOOLBAR, "書籤列": ROOT_TOOLBAR, "我的最愛列": ROOT_TOOLBAR,
    "书签栏": ROOT_TOOLBAR, "收藏夹栏": ROOT_TOOLBAR, "書籤工具列": ROOT_TOOLBAR,
    "书签工具栏": ROOT_TOOLBAR, "bookmarks": ROOT_TOOLBAR,
    "other bookmarks": ROOT_OTHER, "other favorites": ROOT_OTHER, "其他書籤": ROOT_OTHER,
    "其他我的最愛": ROOT_OTHER, "其他书签": ROOT_OTHER, "其他收藏夹": ROOT_OTHER,
    "mobile bookmarks": ROOT_MOBILE, "mobile favorites": ROOT_MOBILE,
    "行動裝置書籤": ROOT_MOBILE, "移动设备书签": ROOT_MOBILE,
    "bookmarks menu": ROOT_MENU, "書籤選單": ROOT_MENU, "书签菜单": ROOT_MENU,
}


class WritebackError(RuntimeError):
    """Shown to the user as-is (Traditional Chinese)."""


class BrowserRunning(WritebackError):
    pass


# ======================================================================= tree
@dataclass
class Folder:
    name: str = ""
    children: dict = field(default_factory=dict)     # name -> Folder (insertion ordered)
    links: list = field(default_factory=list)        # {url, title, added_at, modified_at}

    def child(self, name: str) -> "Folder":
        if name not in self.children:
            self.children[name] = Folder(name)
        return self.children[name]


DesiredTree = dict   # root kind -> Folder (the root's contents)


def browser_name(name: str) -> str:
    """Our folder names store "/" as "／" (see normalize()); browsers get the real "/" back."""
    return (name or "").replace(FOLDER_SEP_PATCH, FOLDER_SEP)


def guess_root(first: str) -> str:
    return ROOT_NAME_GUESS.get(" ".join((first or "").split()).casefold(), "")


def _link(rec) -> dict:
    return {"url": rec["url"], "title": rec.get("title") or rec["url"],
            "added_at": rec.get("added_at"), "modified_at": rec.get("modified_at")}


def build_desired(records, *, layout="folders", schema=None, dims=(), keep_folder=False,
                  multi="first", top_folder="", target_root=ROOT_OTHER,
                  root_kinds: dict | None = None) -> DesiredTree:
    """Selected rows -> DesiredTree.

    ``folders``: each row's primary folder (``bookmarks.folder``, root name first). The
    root is taken from ``root_kinds[id]`` (from bookmark_locations) or guessed from the
    first segment; unknown roots go under ``target_root`` with the full path.
    ``tags``: ``export_io.tag_tree`` folders under ``target_root``.
    ``top_folder``: wrap everything in one folder under ``target_root``.
    """
    target_root = target_root if target_root in ROOT_KINDS else ROOT_OTHER
    top = " ".join((top_folder or "").split())
    tree: DesiredTree = {}

    def place(kind, path, rec):
        node = tree.setdefault(kind, Folder())
        for part in path:
            node = node.child(browser_name(part) or "(未命名)")
        node.links.append(_link(rec))

    if layout == "tags":
        from . import export_io as xio
        nodes = xio.tag_tree(records, schema or {"dimensions": []}, list(dims),
                             keep_folder=keep_folder,
                             multi_mode="all" if multi == "all" else "first")

        def walk(ns, prefix):
            for n in ns:
                path = prefix + (n["name"],)
                for rec in n.get("links", []):
                    place(target_root, ((top,) if top else ()) + path, rec)
                walk(n.get("children", []), path)
        walk(nodes, ())
        return tree

    root_kinds = root_kinds or {}
    for rec in records:
        parts = tuple(p for p in (rec.get("folder") or "").split(FOLDER_SEP) if p)
        kind = root_kinds.get(rec.get("id")) or (guess_root(parts[0]) if parts else "")
        if top:
            place(target_root, (top,) + parts, rec)
        elif kind in ROOT_KINDS and parts:
            place(kind, parts[1:], rec)
        else:
            place(target_root, parts, rec)
    return tree


def iter_desired(tree: DesiredTree):
    """Yield (kind, path tuple, link) in a stable order (roots, then depth-first)."""
    for kind in ROOT_KINDS:
        if kind not in tree:
            continue

        def walk(node, path):
            for ln in node.links:
                yield kind, path, ln
            for ch in node.children.values():
                yield from walk(ch, path + (ch.name,))
        yield from walk(tree[kind], ())


def desired_flat(tree: DesiredTree):
    """(entries [(kind, path, url, title)], folder set {(kind, path)})."""
    entries, folders = [], set()
    for kind, path, ln in iter_desired(tree):
        entries.append((kind, path, ln["url"], ln["title"]))
    for kind in tree:
        def walk(node, path):
            for ch in node.children.values():
                p = path + (ch.name,)
                folders.add((kind, p))
                walk(ch, p)
        walk(tree[kind], ())
    return entries, folders


def count_links(tree: DesiredTree) -> int:
    return sum(1 for _ in iter_desired(tree))


# ======================================================================= diff
def diff(old_entries, old_folders, new_entries, new_folders, samples=8) -> dict:
    """Strategy-agnostic counts between two flattened bookmark sets.

    entries: [(kind, path, url, title)].  A url counts as *moved* when it exists on
    both sides but its set of places differs.
    """
    def by_url(entries):
        d: dict = {}
        for kind, path, url, title in entries:
            d.setdefault(url, []).append(((kind, path), title))
        return d
    old, new = by_url(old_entries), by_url(new_entries)
    st = Counter()
    ex = {"add": [], "move": [], "remove": []}
    for url, places in new.items():
        before = old.get(url, [])
        extra = len(places) - len(before)
        if extra > 0:
            st["add"] += extra
            if len(ex["add"]) < samples:
                ex["add"].append({"url": url, "title": places[0][1],
                                  "to": place_label(places[0][0])})
        if before:
            op = sorted(p for p, _ in before)
            np_ = sorted(p for p, _ in places)
            if op != np_:
                st["move"] += 1
                if len(ex["move"]) < samples:
                    ex["move"].append({"url": url, "title": places[0][1],
                                       "from": place_label(op[0]), "to": place_label(np_[0])})
            elif sorted(t for _, t in before) != sorted(t for _, t in places):
                st["retitle"] += 1
            else:
                st["same"] += 1
    for url, places in old.items():
        missing = len(places) - len(new.get(url, []))
        if missing > 0:
            st["remove"] += missing
            if len(ex["remove"]) < samples:
                ex["remove"].append({"url": url, "title": places[0][1],
                                     "from": place_label(places[0][0])})
    st["folders_add"] = len(new_folders - old_folders)
    st["folders_remove"] = len(old_folders - new_folders)
    st["before"] = len(old_entries)
    st["after"] = len(new_entries)
    return {"stats": dict(st), "samples": ex}


def place_label(place) -> str:
    kind, path = place
    return " / ".join((ROOT_LABELS.get(kind, kind or "?"),) + tuple(path))


def records_flat(records):
    """bookmark_sources BookmarkRecord list (browser read) -> entries + folder set."""
    entries, folders = [], set()
    for r in records:
        path = tuple(browser_name(p) for p in r.folder_path[1:]) if r.root else \
            tuple(browser_name(p) for p in r.folder_path)
        kind = r.root or ROOT_OTHER
        entries.append((kind, path, r.url, r.title))
        for i in range(1, len(path) + 1):
            folders.add((kind, path[:i]))
    return entries, folders


# ===================================================================== timing
WEBKIT_OFFSET_S = 11644473600   # seconds between 1601-01-01 and 1970-01-01


def _dt(iso):
    if not iso:
        return None
    try:
        d = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def webkit_us(iso=None) -> str:
    """ISO time (or now) -> Chromium time string (µs since 1601-01-01 UTC)."""
    d = _dt(iso) or datetime.now(timezone.utc)
    return str(int(round((d.timestamp() + WEBKIT_OFFSET_S) * 1_000_000)))


def unix_us(iso=None) -> int:
    d = _dt(iso) or datetime.now(timezone.utc)
    return int(round(d.timestamp() * 1_000_000))


# ============================================================ process checks
# source id -> {platform key: process names}. Chromium on Windows is chrome.exe too, and
# Tor Browser runs firefox.exe: we stay conservative and refuse on either.
PROCESS_NAMES = {
    "chrome": {"win32": ("chrome.exe",), "darwin": ("Google Chrome",),
               "linux": ("chrome", "google-chrome", "google-chrome-stable")},
    "edge": {"win32": ("msedge.exe",), "darwin": ("Microsoft Edge",),
             "linux": ("msedge", "microsoft-edge", "microsoft-edge-stable")},
    "brave": {"win32": ("brave.exe",), "darwin": ("Brave Browser",),
              "linux": ("brave", "brave-browser")},
    "vivaldi": {"win32": ("vivaldi.exe",), "darwin": ("Vivaldi",),
                "linux": ("vivaldi-bin", "vivaldi")},
    "chromium": {"win32": ("chrome.exe", "chromium.exe"), "darwin": ("Chromium",),
                 "linux": ("chromium", "chromium-browser", "chrome")},
    "firefox": {"win32": ("firefox.exe",), "darwin": ("firefox",),
                "linux": ("firefox", "firefox-bin")},
    "tor": {"win32": ("firefox.exe", "tor.exe"), "darwin": ("firefox", "tor"),
            "linux": ("firefox.real", "firefox", "tor")},
    "duckduckgo": {"win32": ("DuckDuckGo.exe",), "darwin": ("DuckDuckGo",), "linux": ()},
}
RUNNING_HINT = {
    "edge": "Edge 關掉視窗後常在背景繼續執行：請到 設定 → 系統與效能 關閉「啟動加速」與"
            "「在 Microsoft Edge 關閉後繼續執行背景延伸模組及應用程式」，或在工作管理員結束 msedge.exe。",
    "chrome": "Chrome 可能在背景執行：請確認右下角通知區沒有 Chrome 圖示（設定 → 系統 → "
              "「關閉 Google Chrome 後繼續執行背景應用程式」可關閉），或在工作管理員結束 chrome.exe。",
}


def _platform_key(p=None) -> str:
    p = p or sys.platform
    return "win32" if p.startswith("win") else ("darwin" if p == "darwin" else "linux")


def process_names(source_id: str, platform=None) -> tuple[str, ...]:
    return PROCESS_NAMES.get(source_id, {}).get(_platform_key(platform), ())


def running_processes(names) -> set[str] | None:
    """Which of ``names`` are running (case-insensitive). None = could not check."""
    names = [n for n in names if n]
    if not names:
        return set()
    try:
        if _platform_key() == "win32":
            out = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True,
                                 timeout=15, creationflags=getattr(subprocess,
                                                                   "CREATE_NO_WINDOW", 0))
            text = out.stdout.decode(errors="replace")
            running = {line.split('","')[0].strip('"').lower()
                       for line in text.splitlines() if line.startswith('"')}
            return {n for n in names if n.lower() in running}
        found = set()
        for n in names:
            r = subprocess.run(["pgrep", "-x", n], capture_output=True, timeout=10)
            if r.returncode == 0:
                found.add(n)
            elif r.returncode not in (1,):
                return None
        return found
    except (OSError, subprocess.SubprocessError):
        return None


def is_browser_running(source_id: str) -> bool | None:
    """True / False, or None when the check itself failed. Tests monkeypatch this."""
    found = running_processes(process_names(source_id))
    if found is None:
        return None
    return bool(found)


def ensure_closed(source_id: str, label: str):
    state = is_browser_running(source_id)
    if state is None:
        raise BrowserRunning(f"無法確認 {label} 是否已關閉（找不到 tasklist / pgrep），為了安全先不寫入。")
    if state:
        hint = RUNNING_HINT.get(source_id, "")
        raise BrowserRunning(f"{label} 正在執行。請先完全關閉 {label}（所有視窗）再寫入，"
                             f"否則它結束時會把舊書籤寫回去。{hint}")


# ================================================================= backups
def _safe(s: str) -> str:
    keep = "".join(c if c.isalnum() or c in "-_." else "_" for c in str(s))
    return keep.strip("._")[:80] or "profile"


def backup_dir_for(root: Path, profile) -> Path:
    return Path(root) / _safe(profile.source_id) / _safe(profile.profile_id)


def make_backup(root: Path, profile, files: list[Path], *, kind="writeback", store="",
                note="", profile_dir: Path | None = None) -> dict:
    """Copy ``files`` (existing ones) to <root>/<source>/<profile>/<timestamp>/ + manifest."""
    base = backup_dir_for(root, profile)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    d = base / stamp
    n = 2
    while d.exists():
        d = base / f"{stamp}-{n}"
        n += 1
    d.mkdir(parents=True)
    saved = []
    for f in files:
        f = Path(f)
        if f.is_file():
            shutil.copy2(f, d / f.name)
            saved.append(f.name)
    manifest = {"source": profile.source_id, "profile_id": profile.profile_id,
                "profile_name": profile.name, "kind": kind, "store": store,
                "profile_dir": str(profile_dir or (Path(files[0]).parent if files else "")),
                "managed": [Path(f).name for f in files], "files": saved,
                "created_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
                "note": note}
    (d / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1),
                                     encoding="utf-8")
    return dict(manifest, id=d.name, path=str(d))


def list_backups(root: Path, profile) -> list[dict]:
    base = backup_dir_for(root, profile)
    out = []
    if not base.is_dir():
        return out
    for d in sorted(base.iterdir(), reverse=True):
        m = d / "manifest.json"
        if d.is_dir() and m.is_file():
            try:
                data = json.loads(m.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            out.append(dict(data, id=d.name, path=str(d)))
    return out


# ============================================================== strategies
class WritebackStrategy(ABC):
    family = ""
    direct = False          # True = can write the browser's store itself

    def steps(self, mode: str, profile) -> list[str]:
        return []

    @abstractmethod
    def preview(self, profile, tree: DesiredTree, mode: str, opts: dict) -> dict:
        """Counts / samples / warnings; never writes."""

    def apply(self, profile, tree, mode, opts, backup_root) -> dict:
        raise WritebackError("這個瀏覽器不能直接寫入，請下載檔案後依步驟匯入。")

    def files(self, tree: DesiredTree, mode: str, opts: dict) -> list[dict]:
        """[{name, mime, body(bytes), label}] for the download step."""
        return [{"name": f"bookmarks_{_today()}.html", "mime": "text/html",
                 "label": "書籤 HTML", "body": netscape_html(tree).encode("utf-8")}]

    def signature(self, profile, opts) -> str:
        """Changes whenever the browser's store changes (to detect stale previews)."""
        p = Path(profile.path)
        try:
            s = p.stat()
            return f"{p}:{s.st_size}:{s.st_mtime_ns}"
        except OSError:
            return f"{p}:missing"


_STRATEGIES: dict[str, WritebackStrategy] = {}


def register_strategy(cls):
    inst = cls()
    _STRATEGIES[inst.family] = inst
    return cls


def strategy_for(profile) -> WritebackStrategy:
    try:
        fam = bsrc.get_source(profile.source_id).family
    except KeyError:
        fam = ""
    return _STRATEGIES.get(fam) or _STRATEGIES["other"]


def _today():
    return datetime.now().strftime("%Y%m%d")


# ------------------------------------------------------------- HTML (generic)
def netscape_html(tree: DesiredTree) -> str:
    """Netscape bookmark file with the roots marked so browsers put things back in place:
    toolbar -> ``PERSONAL_TOOLBAR_FOLDER``, other -> ``UNFILED_BOOKMARKS_FOLDER``,
    menu -> top level (Firefox's menu), mobile -> a folder."""
    esc = lambda s: html.escape(str(s or ""), quote=True)  # noqa: E731
    now = int(datetime.now(timezone.utc).timestamp())
    out = ["<!DOCTYPE NETSCAPE-Bookmark-file-1>",
           "<!-- This is an automatically generated file.",
           "     It will be read and overwritten.",
           "     DO NOT EDIT! -->",
           '<META HTTP-EQUIV="Content-Type" CONTENT="text/html; charset=UTF-8">',
           "<TITLE>Bookmarks</TITLE>", "<H1>Bookmarks</H1>", "<DL><p>"]

    def links(node, ind):
        for ln in node.links:
            ad = unix_us(ln.get("added_at")) // 1_000_000 if ln.get("added_at") else None
            attrs = f' ADD_DATE="{ad}"' if ad and ad > 0 else ""
            out.append(f'{ind}<DT><A HREF="{esc(ln["url"])}"{attrs}>{esc(ln["title"])}</A>')

    def body(node, ind):
        for ch in node.children.values():
            folder(ch, ind, "")
        links(node, ind)

    def folder(node, ind, extra):
        out.append(f'{ind}<DT><H3 ADD_DATE="{now}" LAST_MODIFIED="{now}"{extra}>'
                   f'{esc(node.name)}</H3>')
        out.append(f"{ind}<DL><p>")
        body(node, ind + "    ")
        out.append(f"{ind}</DL><p>")

    if ROOT_TOOLBAR in tree:
        folder(Folder(ROOT_LABELS[ROOT_TOOLBAR], tree[ROOT_TOOLBAR].children,
                      tree[ROOT_TOOLBAR].links), "    ", ' PERSONAL_TOOLBAR_FOLDER="true"')
    if ROOT_MENU in tree:
        body(tree[ROOT_MENU], "    ")
    if ROOT_OTHER in tree:
        folder(Folder(ROOT_LABELS[ROOT_OTHER], tree[ROOT_OTHER].children,
                      tree[ROOT_OTHER].links), "    ", ' UNFILED_BOOKMARKS_FOLDER="true"')
    if ROOT_MOBILE in tree:
        folder(Folder(ROOT_LABELS[ROOT_MOBILE], tree[ROOT_MOBILE].children,
                      tree[ROOT_MOBILE].links), "    ", "")
    out += ["</DL><p>", ""]
    return "\n".join(out)


def _read_current(profile):
    """(entries, folders, error) of what the browser has now (read-only)."""
    try:
        recs = bsrc.read_profile(profile)
    except Exception as e:   # noqa: BLE001 - preview still works without the diff
        return None, None, f"{type(e).__name__}: {e}"
    entries, folders = records_flat(recs)
    return entries, folders, None


def _file_preview(profile, tree, mode, opts) -> dict:
    new_e, new_f = desired_flat(tree)
    old_e, old_f, err = _read_current(profile)
    res = {"direct": False, "warnings": []}
    if err:
        res["warnings"].append(f"讀不到目前的書籤，無法比較差異（{err}）。")
        res.update(diff([], set(), new_e, new_f))
        return res
    if mode == "replace":
        res.update(diff(old_e, old_f, new_e, new_f))
    else:
        have = {u for _, _, u, _ in old_e}
        dup = sum(1 for _, _, u, _ in new_e if u in have)
        if mode == "add" or opts.get("only_new", True):
            new_e = [e for e in new_e if e[2] not in have]
        res.update(diff(old_e, old_f, old_e + new_e, old_f | new_f))
        res["stats"]["already"] = dup
        if dup and mode != "add" and not opts.get("only_new", True):
            res["warnings"].append(f"有 {dup} 筆瀏覽器裡已經有了；匯入 HTML 不會去重，會出現重複。")
    return res


def filter_new_only(tree: DesiredTree, have: set) -> DesiredTree:
    out: DesiredTree = {}
    for kind, path, ln in iter_desired(tree):
        if ln["url"] in have:
            continue
        node = out.setdefault(kind, Folder())
        for p in path:
            node = node.child(p)
        node.links.append(ln)
    return out


@register_strategy
class HtmlWriteback(WritebackStrategy):
    """Fallback for browsers we cannot write (DuckDuckGo, Safari, unknown)."""
    family = "other"

    def steps(self, mode, profile):
        label = _source_label(profile.source_id) if profile else "瀏覽器"
        out = [f"打開 {label}。"]
        if mode == "replace":
            out.append("打開書籤管理，把原本的書籤全部刪掉（想留一份的話，先用瀏覽器的「匯出書籤」存起來）。")
        out += ["打開瀏覽器的選單，找到「書籤」→「匯入書籤」（有的瀏覽器叫「匯入書籤和設定」）。",
                "選「書籤 HTML 檔案」，再選剛剛下載的檔案（通常在「下載」資料夾，檔名是 bookmarks_日期.html）。",
                "完成。只會新增書籤，不會刪掉原本的。" if mode != "replace" else "完成。打開書籤列看看是不是整理好的樣子。"]
        return out

    def preview(self, profile, tree, mode, opts):
        return _file_preview(profile, tree, mode, opts)


# --------------------------------------------------------------- Firefox / Tor
FF_ROOTS = (  # kind, guid, json root name, internal title
    (ROOT_MENU, "menu________", "bookmarksMenuFolder", "menu"),
    (ROOT_TOOLBAR, "toolbar_____", "toolbarFolder", "toolbar"),
    (ROOT_OTHER, "unfiled_____", "unfiledBookmarksFolder", "unfiled"),
    (ROOT_MOBILE, "mobile______", "mobileFolder", "mobile"),
)


def _ff_guid() -> str:
    return secrets.token_urlsafe(9)     # 12 chars of [A-Za-z0-9_-], Places' guid format


def firefox_backup(tree: DesiredTree) -> dict:
    """A Firefox bookmarks backup (the JSON 書籤管理 → 匯入及備份 → 還原 → 選擇檔案 reads).

    Restoring it *replaces* every bookmark (BookmarkJSONUtils.importFromFile replace=true).
    """
    now = unix_us()
    ids = iter(range(2, 10**9))

    def folder_node(name, node, index, guid=None, root=None):
        added = min([unix_us(ln.get("added_at")) for ln in node.links if ln.get("added_at")]
                    or [now])
        d = {"guid": guid or _ff_guid(), "title": name, "index": index, "dateAdded": added,
             "lastModified": max(now, added), "id": next(ids), "typeCode": 2,
             "type": "text/x-moz-place-container"}
        if root:
            d["root"] = root
        kids = []
        for ch in node.children.values():
            kids.append(folder_node(ch.name, ch, len(kids)))
        for ln in node.links:
            added = unix_us(ln.get("added_at")) if ln.get("added_at") else now
            kids.append({"guid": _ff_guid(), "title": ln["title"], "index": len(kids),
                         "dateAdded": added, "lastModified": max(added, now),
                         "id": next(ids), "typeCode": 1, "type": "text/x-moz-place",
                         "uri": ln["url"]})
        d["children"] = kids
        return d

    children = [folder_node(title, tree.get(kind) or Folder(), i, guid, root)
                for i, (kind, guid, root, title) in enumerate(FF_ROOTS)]
    return {"guid": "root________", "title": "", "index": 0, "dateAdded": now,
            "lastModified": now, "id": 1, "typeCode": 2,
            "type": "text/x-moz-place-container", "root": "placesRoot", "children": children}


@register_strategy
class GeckoWriteback(WritebackStrategy):
    """Firefox / Tor: we produce files, Firefox itself writes places.sqlite."""
    family = "gecko"

    def steps(self, mode, profile):
        label = "Tor Browser" if profile and profile.source_id == "tor" else "Firefox"
        out = [f"打開 {label}。",
               "按鍵盤 Ctrl + Shift + O（Mac 是 Cmd + Shift + O），會跳出「書籤管理」視窗。"]
        if mode == "replace":
            return out + ["點視窗上方的「匯入及備份」→「還原」→「選擇檔案…」。",
                          "選剛剛下載的檔案（通常在「下載」資料夾，檔名是 bookmarks-日期.json），按「開啟」。",
                          "跳出確認視窗時按「確定」。書籤會整個換成整理好的版本；"
                          "有開 Firefox 同步的話，其他裝置也會一起換掉。"]
        return out + ["點視窗上方的「匯入及備份」→「從 HTML 檔案匯入書籤…」。",
                      "選剛剛下載的檔案（通常在「下載」資料夾，檔名是 bookmarks_日期.html），按「開啟」。",
                      "完成。只會加入新書籤，原本的書籤一個都不會動。"]

    def preview(self, profile, tree, mode, opts):
        res = _file_preview(profile, tree, mode, opts)
        if mode == "replace":
            res["warnings"].append("還原 JSON 會刪除 Firefox 目前全部書籤；開著 Sync 時也會覆蓋雲端與其他裝置。")
        return res

    def files(self, tree, mode, opts):
        if mode == "replace":
            body = json.dumps(firefox_backup(tree), ensure_ascii=False).encode("utf-8")
            return [{"name": f"bookmarks-{datetime.now():%Y-%m-%d}.json",
                     "mime": "application/json", "label": "Firefox 備份 JSON（還原用）",
                     "body": body}]
        return super().files(tree, mode, opts)


# ------------------------------------------------------------------- Chromium
CHROMIUM_FILES = {
    # store -> (clear text file, encrypted variants Chrome prefers when present)
    "local": ("Bookmarks", ("EncryptedBookmarks2", "EncryptedBookmarks")),
    "account": ("AccountBookmarks", ("EncryptedAccountBookmarks2", "EncryptedAccountBookmarks")),
}
CHROMIUM_ROOT_KEYS = (("bookmark_bar", ROOT_TOOLBAR, "Bookmarks bar"),
                      ("other", ROOT_OTHER, "Other bookmarks"),
                      ("synced", ROOT_MOBILE, "Mobile bookmarks"))
# Fixed uuids of the permanent nodes (components/bookmarks/browser/bookmark_node.cc).
CHROMIUM_ROOT_UUIDS = {"bookmark_bar": "0bc5d13f-2cba-5d74-951f-3f233fe6c908",
                       "other": "82b081ec-3dd3-529c-8475-ab6c344590dd",
                       "synced": "4cf2e351-0e85-532b-bb37-df045d8f8d0f"}
KIND_TO_CHROMIUM = {ROOT_TOOLBAR: "bookmark_bar", ROOT_OTHER: "other", ROOT_MOBILE: "synced",
                    ROOT_MENU: "other"}
MENU_FOLDER = ROOT_LABELS[ROOT_MENU]   # Firefox menu items go to 其他書籤/書籤選單


def chromium_checksums(roots: dict) -> tuple[str, str]:
    """(md5, sha256) hex exactly as BookmarkCodec::Encode computes them.

    Pre-order over bookmark_bar, other, synced (roots included): folder -> id,
    title (UTF-16LE), "folder"; url -> id, title (UTF-16LE), "url", url.
    """
    md5, sha = hashlib.md5(), hashlib.sha256()

    def upd(b):
        md5.update(b)
        sha.update(b)

    def node(n):
        upd(str(n.get("id", "")).encode("utf-8"))
        upd((n.get("name") or "").encode("utf-16-le"))
        if n.get("type") == "url":
            upd(b"url")
            upd((n.get("url") or "").encode("utf-8"))
        else:
            upd(b"folder")
            for c in n.get("children") or []:
                node(c)

    for key in chromium_root_order(roots):
        node(roots[key])
    return md5.hexdigest(), sha.hexdigest()


def chromium_root_order(roots: dict) -> list[str]:
    """bookmark_bar, other, synced, then browser-specific extra roots in file order
    (Edge adds ``workspaces_v2``; verified against a real Edge file's checksum)."""
    known = [k for k, _, _ in CHROMIUM_ROOT_KEYS if isinstance(roots.get(k), dict)]
    extra = [k for k, v in roots.items()
             if k not in known and isinstance(v, dict) and "children" in v]
    return known + extra


def chromium_doc_flat(doc: dict):
    entries, folders = [], set()
    roots = (doc or {}).get("roots") or {}
    for key, kind, _ in CHROMIUM_ROOT_KEYS:
        def walk(n, path):
            for c in n.get("children") or []:
                if c.get("type") == "url":
                    entries.append((kind, path, c.get("url") or "", c.get("name") or ""))
                elif c.get("type") == "folder":
                    p = path + (c.get("name") or "",)
                    folders.add((kind, p))
                    walk(c, p)
        if isinstance(roots.get(key), dict):
            walk(roots[key], ())
    return entries, folders


def _max_id(doc) -> int:
    best = 0

    def walk(n):
        nonlocal best
        try:
            best = max(best, int(n.get("id") or 0))
        except (TypeError, ValueError):
            pass
        for c in n.get("children") or []:
            walk(c)
    for r in ((doc or {}).get("roots") or {}).values():
        if isinstance(r, dict):
            walk(r)
    return best


class _Builder:
    """Mutates a Chromium Bookmarks document for one write."""

    def __init__(self, old: dict | None, mode: str, next_id: int, opts: dict):
        self.mode = mode
        self.opts = opts
        self.next_id = next_id
        self.old = copy.deepcopy(old) if old else {}   # never mutate the caller's doc
        old_roots = (self.old.get("roots") or {})
        now = webkit_us()
        self.roots = {}
        for key, _kind, default_name in CHROMIUM_ROOT_KEYS:
            o = old_roots.get(key) if isinstance(old_roots.get(key), dict) else None
            r = {k: v for k, v in (o or {}).items() if k != "children"}
            r.setdefault("date_added", now)
            r.setdefault("date_last_used", "0")
            r.setdefault("date_modified", "0")
            r.setdefault("guid", CHROMIUM_ROOT_UUIDS[key])
            if "id" not in r:
                r["id"] = str(self._new_id())
            r.setdefault("name", default_name)
            r["type"] = "folder"
            r["children"] = list((o or {}).get("children") or []) if mode == "merge" else []
            self.roots[key] = r
        # url -> [(node, parent)] of the old tree, used to move (merge) or reuse (replace)
        self.by_url: dict[str, list] = {}
        self.old_folders: dict = {}     # (rootkey, path) -> old folder node (replace reuse)
        src_roots = {k: (old_roots.get(k) if isinstance(old_roots.get(k), dict) else None)
                     for k, _, _ in CHROMIUM_ROOT_KEYS}
        for key, _, _ in CHROMIUM_ROOT_KEYS:
            base = self.roots[key] if mode == "merge" else src_roots[key]
            if base:
                self._index(base, key, ())
        self.nonempty_before = set()
        if mode == "merge":
            for key in self.roots:
                self._mark_nonempty(self.roots[key])
        self.placed: set[int] = set()
        self.modified_folders: set[int] = set()

    def _new_id(self) -> int:
        self.next_id += 1
        return self.next_id - 1

    def _index(self, folder, key, path):
        for c in folder.get("children") or []:
            if c.get("type") == "url":
                self.by_url.setdefault(c.get("url") or "", []).append((c, folder))
            elif c.get("type") == "folder":
                p = path + (c.get("name") or "",)
                self.old_folders.setdefault((key, p), c)
                self._index(c, key, p)

    def _mark_nonempty(self, folder):
        if folder.get("children"):
            self.nonempty_before.add(id(folder))
        for c in folder.get("children") or []:
            if c.get("type") == "folder":
                self._mark_nonempty(c)

    def _folder(self, key, path):
        node = self.roots[key]
        sofar = ()
        for name in path:
            sofar += (name,)
            found = next((c for c in node["children"]
                          if c.get("type") == "folder" and c.get("name") == name), None)
            if found is None:
                old = self.old_folders.get((key, sofar)) if self.mode == "replace" else None
                found = {"children": [],
                         "date_added": (old or {}).get("date_added") or webkit_us(),
                         "date_last_used": (old or {}).get("date_last_used") or "0",
                         "date_modified": webkit_us(),
                         "guid": (old or {}).get("guid") or str(uuid.uuid4()),
                         "id": (old or {}).get("id") or str(self._new_id()),
                         "name": name, "type": "folder"}
                if old and old.get("meta_info"):
                    found["meta_info"] = old["meta_info"]
                node["children"].append(found)
                self.modified_folders.add(id(node))
            node = found
        return node

    def place(self, kind, path, ln):
        key = KIND_TO_CHROMIUM.get(kind, "other")
        if kind == ROOT_MENU:
            path = (MENU_FOLDER,) + tuple(path)
        folder = self._folder(key, path)
        cands = [(n, p) for n, p in self.by_url.get(ln["url"], []) if id(n) not in self.placed]
        if cands:
            node, parent = cands[0]
            self.placed.add(id(node))
            if self.mode == "merge":
                if parent is not folder:
                    parent["children"] = [c for c in parent["children"] if c is not node]
                    folder["children"].append(node)
                    self.modified_folders.update({id(parent), id(folder)})
                node["name"] = ln["title"]
                return
            new = {k: v for k, v in node.items()}    # replace: reuse guid / id / dates / meta
            new["name"] = ln["title"]
            folder["children"].append(new)
            return
        folder["children"].append({
            "date_added": webkit_us(ln.get("added_at")), "date_last_used": "0",
            "guid": str(uuid.uuid4()), "id": str(self._new_id()), "name": ln["title"],
            "type": "url", "url": ln["url"]})
        self.modified_folders.add(id(folder))

    def finish(self, selected_urls: set) -> dict:
        if self.mode == "merge":
            if self.opts.get("dedupe", True):      # other copies of the placed urls
                for url in selected_urls:
                    for node, parent in self.by_url.get(url, []):
                        if id(node) not in self.placed:
                            parent["children"] = [c for c in parent["children"] if c is not node]
                            self.modified_folders.add(id(parent))
            if self.opts.get("prune_empty", True):
                for key in self.roots:
                    self._prune(self.roots[key])
        now = webkit_us()

        def stamp(n):
            if id(n) in self.modified_folders:
                n["date_modified"] = now
            for c in n.get("children") or []:
                if c.get("type") == "folder":
                    stamp(c)
        for r in self.roots.values():
            stamp(r)
        roots = {k: self.roots[k] for k, _, _ in CHROMIUM_ROOT_KEYS}
        for k, v in (self.old.get("roots") or {}).items():
            if k not in roots and isinstance(v, dict):
                roots[k] = v        # e.g. Edge workspaces_v2: kept verbatim
        doc = {"roots": roots, "version": self.old.get("version", 1)}
        # sync_metadata is dropped on purpose: it no longer matches the tree, and Chrome
        # discards mismatching metadata anyway (SyncedBookmarkTracker corruption check).
        md5, sha = chromium_checksums(doc["roots"])
        doc["checksum"] = md5
        if "checksum_sha256" in self.old:
            doc["checksum_sha256"] = sha
        return dict(sorted(doc.items()))

    def _prune(self, folder):
        kids = []
        for c in folder.get("children") or []:
            if c.get("type") == "folder":
                self._prune(c)
                if not c.get("children") and id(c) in self.nonempty_before:
                    self.modified_folders.add(id(folder))
                    continue
            kids.append(c)
        folder["children"] = kids


def _load_json(p: Path):
    return json.loads(p.read_bytes().decode("utf-8-sig"))


def _atomic_write(path: Path, text: str):
    tmp = path.with_name(path.name + f".tmp-{secrets.token_hex(4)}")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


@register_strategy
class ChromiumWriteback(WritebackStrategy):
    family = "chromium"
    direct = True

    @staticmethod
    def profile_dir(profile) -> Path:
        d = (profile.extra or {}).get("profile_dir")
        return Path(d) if d else Path(profile.path).parent

    def stores(self, profile) -> list[str]:
        """``local`` (Bookmarks: this device / full Sync) always works - Chrome loads it
        even when it does not exist yet; ``account`` only when AccountBookmarks exists."""
        d = self.profile_dir(profile)
        return ["local"] + (["account"] if (d / CHROMIUM_FILES["account"][0]).is_file() else [])

    def pick_store(self, profile, opts) -> str:
        if opts.get("mode") == "add":
            return "local"      # account-store writes are discarded by Chrome (docs/EXPORT.md)
        want = opts.get("store") or "local"
        return want if want in self.stores(profile) else "local"

    def managed_files(self, profile, store) -> list[Path]:
        d = self.profile_dir(profile)
        clear, enc = CHROMIUM_FILES[store]
        names = [clear, clear + ".bak"]
        for e in enc:
            names += [e, e + ".bak"]
        return [d / n for n in names]

    def signature(self, profile, opts):
        sig = []
        for f in self.managed_files(profile, self.pick_store(profile, opts)):
            try:
                s = f.stat()
                sig.append(f"{f.name}:{s.st_size}:{s.st_mtime_ns}")
            except OSError:
                pass
        return "|".join(sig)

    def steps(self, mode, profile):
        return ["把瀏覽器完全關掉（所有視窗，包括右下角工具列的圖示）。",
                "按「寫入」：會先自動備份原本的書籤，再寫入。",
                "重新打開瀏覽器看看；不滿意可以按「還原成寫回前的樣子」。"]

    def _plan(self, profile, tree, mode, opts):
        store = "local" if mode == "add" else self.pick_store(profile, opts)
        d = self.profile_dir(profile)
        clear, enc = CHROMIUM_FILES[store]
        path = d / clear
        old = None
        if path.is_file():
            try:
                old = _load_json(path)
            except (OSError, ValueError) as e:
                raise WritebackError(f"讀不到 {path.name}：{e}") from e
        other_store = "account" if store == "local" else "local"
        other = d / CHROMIUM_FILES[other_store][0]
        max_id = _max_id(old)
        if other.is_file():
            try:
                max_id = max(max_id, _max_id(_load_json(other)))
            except (OSError, ValueError):
                pass
        if mode == "add":
            # only urls neither store has yet; nothing existing is moved / renamed / removed
            have = {u for _, _, u, _ in chromium_doc_flat(old)[0]}
            if other.is_file():
                try:
                    have |= {u for _, _, u, _ in chromium_doc_flat(_load_json(other))[0]}
                except (OSError, ValueError):
                    pass
            tree = filter_new_only(tree, have)
            opts = dict(opts, dedupe=False, prune_empty=False)
            mode = "merge"
        b = _Builder(old, mode, max_id + 1, opts)
        urls = set()
        for kind, path_, ln in iter_desired(tree):
            b.place(kind, path_, ln)
            urls.add(ln["url"])
        new = b.finish(urls)
        return store, path, old, new, [d / e for e in enc if (d / e).is_file()]

    def preview(self, profile, tree, mode, opts):
        store, path, old, new, encrypted = self._plan(profile, tree, mode, opts)
        oe, of = chromium_doc_flat(old)
        ne, nf = chromium_doc_flat(new)
        res = {"direct": True, "store": store, "stores": self.stores(profile),
               "file": str(path), "warnings": []}
        res.update(diff(oe, of, ne, nf))
        if mode == "add":
            res["stats"]["already"] = count_links(tree) - res["stats"].get("add", 0)
        acc = self.profile_dir(profile) / CHROMIUM_FILES["account"][0]
        if store == "local" and acc.is_file():
            try:
                res["account_untouched"] = len(chromium_doc_flat(_load_json(acc))[0])
            except (OSError, ValueError):
                pass
        res["synced"] = bool(old and old.get("sync_metadata")) or store == "account"
        if res["synced"]:
            res["warnings"].append(
                ("帳號書籤" if store == "account" else "這個設定檔的書籤") +
                "會跟 Google / Microsoft 帳號同步。寫入後瀏覽器會重新和雲端合併：雲端還有的書籤會被加回來、"
                "搬過位置的可能回到原處，只有新增的一定留下。要讓整理結果固定，請照「準備」步驟先暫停同步，或改用「只加新的書籤」。")
        if store == "account":
            res["warnings"].append(
                "注意：Chrome 啟動時若帳號書籤（AccountBookmarks）的同步資料對不上，會整份丟掉再從雲端重新下載，"
                "寫進帳號書籤的內容很可能留不住。建議寫到本機書籤。")
        if store == "local" and "account" in res["stores"]:
            res["warnings"].append(
                "這個設定檔的書籤主要存在「帳號書籤」（AccountBookmarks）。寫到「本機書籤」會在瀏覽器裡另外出現一份"
                "「只存在這台裝置」的書籤，帳號書籤不會被改到；要改帳號書籤請在進階選項選擇。")
        if encrypted:
            res["warnings"].append(
                f"新版瀏覽器另存一份加密書籤（{'、'.join(p.name for p in encrypted)}），"
                "寫入時會一併備份後移走，讓瀏覽器改讀新的書籤檔（瀏覽器下次啟動會自己重建）。")
        state = is_browser_running(profile.source_id)
        res["running"] = state
        if state:
            res["warnings"].append(f"瀏覽器正在執行，寫入前請先完全關閉。{RUNNING_HINT.get(profile.source_id, '')}")
        return res

    def apply(self, profile, tree, mode, opts, backup_root):
        label = _source_label(profile.source_id)
        ensure_closed(profile.source_id, label)
        store, path, old, new, encrypted = self._plan(profile, tree, mode, opts)
        files = self.managed_files(profile, store)
        backup = make_backup(backup_root, profile, files, kind="writeback", store=store,
                             note=f"寫回前（{MODE_LABELS.get(mode, mode)}）",
                             profile_dir=self.profile_dir(profile))
        try:
            _atomic_write(path, json.dumps(new, ensure_ascii=False, indent=3))
            for e in encrypted:      # Chrome falls back to the clear text file and re-encrypts
                e.unlink()
                bak = e.with_name(e.name + ".bak")
                if bak.is_file():
                    bak.unlink()
        except OSError as e:
            raise WritebackError(f"寫入失敗（原檔已備份在 {backup['path']}）：{e}") from e
        oe, of = chromium_doc_flat(old)
        ne, nf = chromium_doc_flat(new)
        res = diff(oe, of, ne, nf)
        res.update({"backup": backup, "file": str(path), "store": store})
        return res

    def restore(self, profile, backup: dict, backup_root) -> dict:
        label = _source_label(profile.source_id)
        ensure_closed(profile.source_id, label)
        src = Path(backup["path"])
        d = self.profile_dir(profile)
        managed = [d / n for n in backup.get("managed") or []]
        if not managed:
            raise WritebackError("備份紀錄不完整，無法還原。")
        pre = make_backup(backup_root, profile, managed, kind="before-restore",
                          store=backup.get("store", ""), note=f"還原 {backup.get('id')} 之前",
                          profile_dir=d)
        restored = []
        for f in managed:
            if f.name in (backup.get("files") or []):
                shutil.copy2(src / f.name, f)
                restored.append(f.name)
            elif f.is_file():
                f.unlink()       # e.g. an encrypted copy Chrome re-created after our write
        return {"restored": restored, "before_restore": pre}


def _source_label(source_id) -> str:
    try:
        return bsrc.get_source(source_id).label
    except KeyError:
        return source_id


# ================================================================ facade
def plan_token(params: dict, signature: str, stats: dict) -> str:
    blob = json.dumps({"p": params, "s": signature, "st": stats}, sort_keys=True,
                      ensure_ascii=False, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:32]


def files_for(strategy, profile, tree, mode, opts) -> list[dict]:
    """Downloadable files; merge + only_new drops urls the browser already has."""
    if mode == "add" or (mode == "merge" and opts.get("only_new", True)):
        old_e, _f, err = _read_current(profile)
        if not err:
            tree = filter_new_only(tree, {u for _, _, u, _ in old_e})
    return strategy.files(tree, mode, opts)
