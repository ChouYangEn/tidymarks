"""DuckDuckGo desktop browser adapter (``duckduckgo``).

macOS - VERIFIED from DuckDuckGo's open-source code
-----------------------------------------------------
* Data model: BrowserServicesKit ``Sources/Bookmarks/BookmarksModel.xcdatamodeld``,
  current version ``BookmarksModel 6.xcdatamodel`` (``.xccurrentversion``):
  https://github.com/duckduckgo/BrowserServicesKit/tree/main/Sources/Bookmarks/BookmarksModel.xcdatamodeld
  Entity ``BookmarkEntity``: ``isFolder``, ``isPendingDeletion``, ``isStub``, ``modifiedAt``
  (Date), ``title``, ``url``, ``uuid``; relationships ``parent`` / ordered ``children``,
  many-to-many ``favorites`` / ``favoriteFolders``. There is NO creation date.
* Special UUIDs: ``Sources/Bookmarks/BookmarkEntity.swift`` -
  ``bookmarks_root`` (the root folder) and favourites roots ``favorites_root``,
  ``desktop_favorites_root``, ``mobile_favorites_root``.  ``BookmarkUtils.swift``
  (``prepareFoldersStructure``) inserts all of them as parentless roots; a favourite is a
  normal bookmark in the tree that is *also* linked from a favourites root.
* Store file: macos-browser ``DuckDuckGo/Bookmarks/Services/BookmarkDatabase.swift``
  (``CoreDataDatabase(name: "Bookmarks", containerLocation: URL.sandboxApplicationSupportURL)``
  -> ``Bookmarks.sqlite``) and ``DuckDuckGo/Common/Extensions/URLExtension.swift``
  (``sandboxApplicationSupportURL`` = ``~/Library/Containers/<bundle id>/Data/Library/
  Application Support/`` for both sandboxed and non-sandboxed builds):
  https://github.com/duckduckgo/macos-browser
* Bundle ids: ``Configuration/DeveloperID.xcconfig`` -> ``com.duckduckgo.macos.browser``
  (website DMG); ``Configuration/AppStore.xcconfig`` -> ``com.duckduckgo.mobile.ios``
  (Mac App Store build).  ``.debug`` / ``.review`` variants are dev builds and ignored.
* Bookmarks bar = ``list.topLevelEntities`` = children of ``bookmarks_root``
  (``DuckDuckGo/BookmarksBar/View/BookmarksBarViewModel.swift``), so that root maps to
  ``ROOT_TOOLBAR``.  The HTML exporter (``DuckDuckGo/DataExport/BookmarksExporter.swift``)
  marks favourites with ``duckduckgo:favorite="true"``; we surface that as tag ``favorite``.

macOS - BEST-EFFORT (Core Data's SQLite naming conventions, not DuckDuckGo code)
------------------------------------------------------------------------------
* Table ``ZBOOKMARKENTITY``, columns ``Z_PK``, ``ZPARENT``, ``Z_FOK_PARENT`` (order of the
  ordered ``children`` relation), ``ZISFOLDER``, ``ZISPENDINGDELETION``, ``ZISSTUB``,
  ``ZTITLE``, ``ZURL``, ``ZUUID``, ``ZMODIFIEDAT`` (seconds since 2001-01-01 UTC).
* Favourites join table ``Z_<n>FAVORITES`` - located by column names, optional.
* Pre-2023 macOS builds used an older app-local model; those stores are not recognised.

Windows - NOT VERIFIED
----------------------
The Windows app (MSIX ``DuckDuckGo.DesktopBrowser_*``) is closed source.  A user report
mentions ``%LOCALAPPDATA%\\Packages\\DuckDuckGo.DesktopBrowser_<id>\\LocalState\\browser-v1.db``
but its schema is undocumented, so we do not guess a parser: discovery offers that file
only if it happens to contain the Core Data table above, otherwise returns [] and
:attr:`help` tells the user to export HTML (書籤 → 匯出書籤) and upload it.
"""
from __future__ import annotations

import shutil
import sqlite3
import tempfile
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .base import (ROOT_TOOLBAR, BookmarkRecord, BrowserSource, Env, Profile, SourceReadError,
                   iso_utc, register_source)

STORE_NAME = "Bookmarks.sqlite"
TABLE = "ZBOOKMARKENTITY"
ROOT_UUID = "bookmarks_root"
FAVORITES_UUIDS = {"favorites_root", "desktop_favorites_root", "mobile_favorites_root"}
ROOT_FOLDER_NAME = "Bookmarks"
FAVORITE_TAG = "favorite"

# bundle id -> label
MAC_BUNDLES = {
    "com.duckduckgo.macos.browser": "DuckDuckGo",
    "com.duckduckgo.mobile.ios": "DuckDuckGo (App Store)",
}
WIN_PACKAGE_GLOB = "DuckDuckGo.DesktopBrowser_*"
WIN_CANDIDATES = ("browser-v1.db", STORE_NAME)

CORE_DATA_EPOCH = datetime(2001, 1, 1, tzinfo=timezone.utc)
SNAPSHOT_NOTE = "瀏覽器開著時會讀取資料庫快照（最近幾秒的變更可能未包含）"


def core_data_to_iso(value) -> str | None:
    """Core Data Date (seconds since 2001-01-01 UTC) -> ISO UTC, or None."""
    try:
        sec = float(value)
    except (TypeError, ValueError):
        return None
    try:
        return iso_utc(CORE_DATA_EPOCH + timedelta(seconds=sec))
    except (OverflowError, ValueError):
        return None


def _snapshot(path: Path, tmp: Path) -> Path:
    """Copy the store (+ -wal / -shm) so a running browser's lock doesn't matter."""
    dst = tmp / path.name
    shutil.copy2(path, dst)
    for suffix in ("-wal", "-shm"):
        side = path.with_name(path.name + suffix)
        if side.exists():
            shutil.copy2(side, tmp / side.name)
    return dst


def _columns(con: sqlite3.Connection, table: str) -> set[str]:
    return {r[1].upper() for r in con.execute(f'PRAGMA table_info("{table}")')}


def _has_schema(con: sqlite3.Connection) -> bool:
    cols = _columns(con, TABLE)
    return {"Z_PK", "ZPARENT", "ZISFOLDER", "ZTITLE", "ZURL", "ZUUID"} <= cols


def is_ddg_store(path: Path) -> bool:
    """True if ``path`` is a SQLite file holding DuckDuckGo's BookmarkEntity table."""
    try:
        if not path.is_file():
            return False
        with path.open("rb") as f:
            if f.read(16) != b"SQLite format 3\x00":
                return False
        with tempfile.TemporaryDirectory() as tmp:
            snap = _snapshot(path, Path(tmp))
            with closing(sqlite3.connect(f"file:{snap.as_posix()}?mode=ro", uri=True)) as con:
                return _has_schema(con)
    except (OSError, sqlite3.Error):
        return False


def _favorite_ids(con: sqlite3.Connection, uuid_by_pk: dict[int, str]) -> set[int]:
    """Z_PKs linked from a favourites root (optional; empty if the join table isn't found)."""
    for (name,) in con.execute("SELECT name FROM sqlite_master WHERE type='table'"):
        up = name.upper()
        if not (up.startswith("Z_") and up.endswith("FAVORITES")):
            continue
        cols = [r[1] for r in con.execute(f'PRAGMA table_info("{name}")')]
        fav = next((c for c in cols if c.upper().endswith("FAVORITES")
                    and not c.upper().startswith("Z_FOK")), None)
        folders = next((c for c in cols if c.upper().endswith("FAVORITEFOLDERS")), None)
        if not fav or not folders:
            continue
        out = set()
        for f_pk, folder_pk in con.execute(f'SELECT "{fav}", "{folders}" FROM "{name}"'):
            if uuid_by_pk.get(folder_pk) in FAVORITES_UUIDS:
                out.add(f_pk)
        return out
    return set()


def read_store(path: Path, profile_name: str = "") -> list[BookmarkRecord]:
    if not path.is_file():
        raise SourceReadError(f"找不到 DuckDuckGo 書籤資料庫：{path}")
    try:
        with tempfile.TemporaryDirectory() as tmp:
            snap = _snapshot(path, Path(tmp))
            with closing(sqlite3.connect(f"file:{snap.as_posix()}?mode=ro", uri=True)) as con:
                if not _has_schema(con):
                    raise SourceReadError(
                        f"無法辨識的 DuckDuckGo 書籤資料庫格式：{path.name}"
                        "（請改用 DuckDuckGo 的「書籤 → 匯出書籤」匯出 HTML 後上傳）")
                return _read_rows(con, profile_name)
    except SourceReadError:
        raise
    except (OSError, sqlite3.Error) as e:
        raise SourceReadError(f"無法讀取 DuckDuckGo 書籤資料庫（{path.name}）：{e}") from e


def _read_rows(con: sqlite3.Connection, profile_name: str) -> list[BookmarkRecord]:
    cols = _columns(con, TABLE)

    def col(name: str, default: str = "NULL") -> str:
        return name if name in cols else default

    rows = con.execute(
        f"SELECT Z_PK, ZPARENT, {col('Z_FOK_PARENT', '0')}, ZISFOLDER, "
        f"{col('ZISPENDINGDELETION', '0')}, {col('ZISSTUB', '0')}, ZTITLE, ZURL, ZUUID, "
        f"{col('ZMODIFIEDAT')} FROM {TABLE}").fetchall()
    nodes = {}
    for pk, parent, order, is_folder, deleted, stub, title, url, uuid, modified in rows:
        nodes[pk] = {"parent": parent, "order": order or 0, "folder": bool(is_folder),
                     "skip": bool(deleted) or bool(stub), "title": title or "", "url": url,
                     "uuid": uuid or "", "modified": modified}
    uuid_by_pk = {pk: n["uuid"] for pk, n in nodes.items()}
    favorites = _favorite_ids(con, uuid_by_pk)

    path_cache: dict[int, tuple[str, ...] | None] = {}

    def folder_path(pk) -> tuple[str, ...] | None:
        """Path of folder ``pk`` from bookmarks_root; None = not under the root / deleted."""
        if pk in path_cache:
            return path_cache[pk]
        path_cache[pk] = None          # cycle guard
        node = nodes.get(pk)
        result = None
        if node is not None and not node["skip"]:
            if node["uuid"] == ROOT_UUID:
                result = (ROOT_FOLDER_NAME,)
            elif node["parent"] is not None:
                parent = folder_path(node["parent"])
                if parent is not None:
                    result = (*parent, node["title"])
        path_cache[pk] = result
        return result

    out = []
    items = sorted(((pk, n) for pk, n in nodes.items() if not n["folder"] and not n["skip"]),
                   key=lambda x: (x[1]["parent"] or 0, x[1]["order"], x[0]))
    for pk, n in items:
        if not n["url"] or n["parent"] is None:
            continue
        fp = folder_path(n["parent"])
        if fp is None:                 # orphan / under a deleted folder / favourites-only
            continue
        out.append(BookmarkRecord(
            url=n["url"], title=n["title"], folder_path=fp, added_at=None,
            modified_at=core_data_to_iso(n["modified"]), root=ROOT_TOOLBAR,
            source="duckduckgo", profile=profile_name,
            tags=(FAVORITE_TAG,) if pk in favorites else ()))
    return out


@register_source
class DuckDuckGoSource(BrowserSource):
    id = "duckduckgo"
    label = "DuckDuckGo"
    family = "other"
    help = ("macOS 版會自動讀取；Windows 版的書籤格式未公開，請在 DuckDuckGo 選「書籤 → 匯出書籤」"
            "存成 HTML，再用上傳檔案匯入。")

    def _profile(self, path: Path, profile_id: str, name: str) -> Profile:
        return Profile(source_id=self.id, profile_id=profile_id, name=name, path=path,
                       account_hint=name, note=SNAPSHOT_NOTE)

    def discover(self, env: Env) -> list[Profile]:
        found: list[Profile] = []
        if env.platform == "darwin":
            for bundle, label in MAC_BUNDLES.items():
                store = (env.home / "Library" / "Containers" / bundle / "Data" / "Library"
                         / "Application Support" / STORE_NAME)
                if store.is_file():
                    found.append(self._profile(store, bundle, label))
        elif env.platform == "win32" and env.localappdata:
            packages = env.localappdata / "Packages"
            try:
                pkg_dirs = sorted(packages.glob(WIN_PACKAGE_GLOB)) if packages.is_dir() else []
            except OSError:
                pkg_dirs = []
            for pkg in pkg_dirs:
                for cand in WIN_CANDIDATES:
                    store = pkg / "LocalState" / cand
                    if is_ddg_store(store):    # only a format we actually understand
                        found.append(self._profile(store, f"{pkg.name}/{cand}", "DuckDuckGo"))
                        break
        for extra in env.extra_dirs:
            p = self.profile_from_path(Path(extra))
            if p and all(p.path != q.path for q in found):
                found.append(p)
        return found

    def read(self, profile: Profile) -> list[BookmarkRecord]:
        return read_store(Path(profile.path), profile.name)

    def profile_from_path(self, path: Path) -> Profile | None:
        path = Path(path)
        store = path / STORE_NAME if path.is_dir() else path
        if not is_ddg_store(store):
            return None
        return self._profile(store, f"path:{store}", f"DuckDuckGo（{store.parent.name}）")
