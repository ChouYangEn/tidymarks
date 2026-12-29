"""Gecko (Firefox family) adapters: ``places.sqlite`` readers + Firefox JSON backup.

* :class:`GeckoSource` - reusable base: reads ``places.sqlite`` from a snapshot copy
  (the live DB is locked while the browser runs) into canonical records.
* ``firefox`` - profiles from ``profiles.ini`` / ``installs.ini``.
* ``tor``     - Tor Browser is portable: probe the usual install spots + ``Env.extra_dirs``.
* ``firefox_json`` - Firefox "Backup..." JSON (``.json``; ``.jsonlz4`` if ``lz4`` is installed).
"""
from __future__ import annotations

import configparser
import json
import shutil
import sqlite3
import tempfile
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .base import (ROOT_MENU, ROOT_MOBILE, ROOT_OTHER, ROOT_TOOLBAR, ROOT_UNKNOWN,
                   BookmarkRecord, BrowserSource, Env, FileFormat, ImportFormatError, Profile,
                   SourceReadError, iso_utc, register_format, register_source)

PLACES = "places.sqlite"

# root guid -> (root kind, default English name, internal titles that mean "use default")
ROOT_GUIDS = {
    "toolbar_____": (ROOT_TOOLBAR, "Bookmarks Toolbar"),
    "menu________": (ROOT_MENU, "Bookmarks Menu"),
    "unfiled_____": (ROOT_OTHER, "Other Bookmarks"),
    "mobile______": (ROOT_MOBILE, "Mobile Bookmarks"),
}
TAGS_GUID = "tags________"
ROOT_GUID = "root________"
# JSON backups also carry a "root" name per special folder
JSON_ROOT_NAMES = {"toolbarFolder": "toolbar_____", "bookmarksMenuFolder": "menu________",
                   "unfiledBookmarksFolder": "unfiled_____", "mobileFolder": "mobile______",
                   "tagsFolder": TAGS_GUID, "placesRoot": ROOT_GUID}
# Modern Firefox stores these internal titles on the roots; they are not display names.
_INTERNAL_ROOT_TITLES = {"", "toolbar", "menu", "unfiled", "mobile", "tags", "root"}

TYPE_BOOKMARK, TYPE_FOLDER, TYPE_SEPARATOR = 1, 2, 3

SNAPSHOT_NOTE = "瀏覽器開著時會讀取資料庫快照（最近幾秒的變更可能未包含）"


def us_to_iso(value) -> str | None:
    """Firefox PRTime (microseconds since Unix epoch) -> ISO UTC, or None."""
    try:
        us = int(value)
    except (TypeError, ValueError):
        return None
    if us <= 0:
        return None
    try:
        return iso_utc(datetime.fromtimestamp(us / 1_000_000, tz=timezone.utc))
    except (OverflowError, OSError, ValueError):
        return None


def root_display_name(guid: str, title: str | None) -> str:
    t = (title or "").strip()
    if t and t.lower() not in _INTERNAL_ROOT_TITLES:
        return t
    return ROOT_GUIDS.get(guid, (ROOT_UNKNOWN, t or "(未命名)"))[1]


# ----------------------------------------------------------------- places.sqlite
@contextmanager
def snapshot(db_path: Path):
    """Copy places.sqlite (+ -wal/-shm) to a private temp dir; yield the copy's path."""
    db_path = Path(db_path)
    if not db_path.is_file():
        raise SourceReadError(f"找不到書籤資料庫：{db_path}")
    tmp = Path(tempfile.mkdtemp(prefix="gecko_places_"))
    try:
        try:
            dst = tmp / PLACES
            shutil.copy2(db_path, dst)
            for suffix in ("-wal", "-shm"):
                side = db_path.with_name(db_path.name + suffix)
                if side.is_file():
                    shutil.copy2(side, tmp / (PLACES + suffix))
        except OSError as e:
            raise SourceReadError(f"無法複製書籤資料庫（{db_path}）：{e}") from e
        yield dst
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _connect_copy(path: Path) -> sqlite3.Connection:
    uri = path.resolve().as_uri() + "?mode=ro"
    try:
        con = sqlite3.connect(uri, uri=True)
        con.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchall()
        return con
    except sqlite3.Error:
        # A read-only connection cannot rebuild a missing -shm for a WAL db; the file
        # is our private copy, so a normal connection is harmless.
        return sqlite3.connect(str(path))


def read_places(db_path: Path) -> list[BookmarkRecord]:
    """Read a places.sqlite (safely, from a snapshot) into canonical records."""
    try:
        with snapshot(db_path) as copy, closing(_connect_copy(copy)) as con:
            return _records_from_connection(con)
    except SourceReadError:
        raise
    except sqlite3.DatabaseError as e:
        raise SourceReadError(f"無法讀取 Firefox 書籤資料庫（{db_path}）：{e}") from e


def _records_from_connection(con: sqlite3.Connection) -> list[BookmarkRecord]:
    con.row_factory = sqlite3.Row
    bms = {r["id"]: r for r in con.execute(
        "SELECT id, type, fk, parent, position, title, dateAdded, lastModified, guid "
        "FROM moz_bookmarks ORDER BY parent, position, id")}
    places = {r["id"]: r for r in con.execute("SELECT id, url, title FROM moz_places")}
    keywords: dict[int, str] = {}
    try:
        for r in con.execute("SELECT keyword, place_id FROM moz_keywords ORDER BY id"):
            if r["place_id"] is not None:
                keywords.setdefault(r["place_id"], r["keyword"] or "")
    except sqlite3.OperationalError:   # very old schema: keyword_id on moz_bookmarks
        pass

    by_guid = {r["guid"]: r["id"] for r in bms.values() if r["guid"]}
    tags_root = by_guid.get(TAGS_GUID)

    # tags: tags root -> tag folder (title = tag) -> bookmark rows pointing at places
    tags: dict[int, list[str]] = {}
    if tags_root is not None:
        tag_folders = {r["id"]: (r["title"] or "") for r in bms.values()
                       if r["parent"] == tags_root and r["type"] == TYPE_FOLDER}
        for r in bms.values():
            if r["parent"] in tag_folders and r["type"] == TYPE_BOOKMARK and r["fk"]:
                name = tag_folders[r["parent"]]
                if name and name not in tags.setdefault(r["fk"], []):
                    tags[r["fk"]].append(name)

    path_cache: dict[int, tuple[tuple[str, ...], str, bool]] = {}

    def folder_info(fid) -> tuple[tuple[str, ...], str, bool]:
        """(folder path, root kind, inside tags tree) for folder id ``fid``."""
        if fid in path_cache:
            return path_cache[fid]
        chain = []
        cur, seen = fid, set()
        while cur in bms and cur not in seen:
            seen.add(cur)
            chain.append(bms[cur])
            cur = bms[cur]["parent"]
        names, kind, in_tags = [], ROOT_UNKNOWN, False
        for row in reversed(chain):
            guid = row["guid"] or ""
            if guid == ROOT_GUID or (row["parent"] in (0, None) and guid not in ROOT_GUIDS):
                continue
            if guid == TAGS_GUID:
                in_tags = True
                continue
            if guid in ROOT_GUIDS:
                kind = ROOT_GUIDS[guid][0]
                names.append(root_display_name(guid, row["title"]))
            else:
                names.append(row["title"] or "")
        info = (tuple(names), kind, in_tags)
        path_cache[fid] = info
        return info

    out: list[BookmarkRecord] = []
    for r in bms.values():
        if r["type"] != TYPE_BOOKMARK or r["fk"] not in places:
            continue
        folder_path, kind, in_tags = folder_info(r["parent"])
        if in_tags:
            continue
        place = places[r["fk"]]
        url = place["url"] or ""
        if url.lower().startswith("place:"):
            continue
        out.append(BookmarkRecord(
            url=url, title=r["title"] if r["title"] is not None else (place["title"] or ""),
            folder_path=folder_path, added_at=us_to_iso(r["dateAdded"]),
            modified_at=us_to_iso(r["lastModified"]), root=kind,
            tags=tuple(tags.get(r["fk"], ())), keyword=keywords.get(r["fk"], "")))
    return out


class GeckoSource(BrowserSource):
    """Reusable base for Gecko browsers; subclasses only implement discovery."""
    family = "gecko"
    note = SNAPSHOT_NOTE

    def read(self, profile: Profile) -> list[BookmarkRecord]:
        recs = read_places(profile.path)
        for r in recs:
            r.source = self.id
            r.profile = profile.name
        return recs

    @staticmethod
    def places_in(path: Path) -> Path | None:
        """places.sqlite for a user-picked file or profile folder, else None."""
        path = Path(path)
        if path.is_file() and path.name.lower() == PLACES:
            return path
        if path.is_dir() and (path / PLACES).is_file():
            return path / PLACES
        return None

    def _profile(self, places: Path, profile_id: str, name: str, **extra) -> Profile:
        return Profile(source_id=self.id, profile_id=profile_id, name=name, path=places,
                       account_hint=f"{self.label_short} / {name}", note=self.note, extra=extra)

    label_short = "Gecko"

    def profile_from_path(self, path: Path) -> Profile | None:
        places = self.places_in(path)
        if places is None:
            return None
        return self._profile(places, str(places.parent), places.parent.name)


# ----------------------------------------------------------------- Firefox
def _read_ini(path: Path) -> configparser.ConfigParser | None:
    cp = configparser.ConfigParser(interpolation=None, strict=False)
    cp.optionxform = str
    try:
        cp.read_string(path.read_text(encoding="utf-8-sig", errors="replace"))
    except (OSError, configparser.Error):
        return None
    return cp


def firefox_base_dirs(env: Env) -> list[Path]:
    if env.platform == "win32":
        return [env.appdata / "Mozilla" / "Firefox"] if env.appdata else []
    if env.platform == "darwin":
        return [env.home / "Library" / "Application Support" / "Firefox"]
    return [env.home / ".mozilla" / "firefox",
            env.home / "snap" / "firefox" / "common" / ".mozilla" / "firefox",
            env.home / ".var" / "app" / "org.mozilla.firefox" / ".mozilla" / "firefox"]


_BASE_TAGS = ("", "snap", "flatpak")   # disambiguates profile ids across firefox_base_dirs()


def parse_profiles_ini(base: Path) -> list[dict]:
    """[{name, path (absolute dir), rel (as written), default}] from base/profiles.ini."""
    cp = _read_ini(base / "profiles.ini")
    if cp is None:
        return []
    defaults: set[str] = set()
    ini_sources = [cp]
    installs = _read_ini(base / "installs.ini") if (base / "installs.ini").is_file() else None
    if installs is not None:
        ini_sources.append(installs)
    for src in ini_sources:
        for sec in src.sections():
            if sec.startswith("Install") or src is installs:
                d = src.get(sec, "Default", fallback="")
                if d:
                    defaults.add(d.replace("\\", "/"))
    out = []
    for sec in cp.sections():
        if not sec.startswith("Profile"):
            continue
        rel = cp.get(sec, "Path", fallback="").strip()
        if not rel:
            continue
        is_rel = cp.get(sec, "IsRelative", fallback="1").strip() != "0"
        p = (base / rel) if is_rel else Path(rel)
        norm = rel.replace("\\", "/")
        out.append({"name": cp.get(sec, "Name", fallback="").strip() or Path(norm).name,
                    "path": p, "rel": norm,
                    "default": norm in defaults or (not defaults
                                                    and cp.get(sec, "Default", fallback="") == "1")})
    return out


@register_source
class FirefoxSource(GeckoSource):
    id = "firefox"
    label = "Mozilla Firefox"
    label_short = "Firefox"
    help = "找不到 Firefox 設定檔（profiles.ini）。也可以手動選擇設定檔資料夾或 places.sqlite。"

    def discover(self, env: Env) -> list[Profile]:
        found: list[Profile] = []
        seen: set[str] = set()
        bases = firefox_base_dirs(env)
        for i, base in enumerate(bases):
            if not base.is_dir():
                continue
            entries = parse_profiles_ini(base)
            if not entries:   # no profiles.ini: fall back to scanning Profiles/*
                for d in sorted((base / "Profiles").glob("*")) if (base / "Profiles").is_dir() else []:
                    entries.append({"name": d.name, "path": d, "rel": f"Profiles/{d.name}",
                                    "default": False})
            for e in entries:
                places = e["path"] / PLACES
                if not places.is_file():
                    continue
                key = str(places.resolve()).lower()
                if key in seen:
                    continue
                seen.add(key)
                pid = e["rel"] if i == 0 else f"{_BASE_TAGS[i]}/{e['rel']}"
                name = e["name"] + (" (預設)" if e["default"] else "")
                found.append(self._profile(places, pid, name, default=e["default"]))
        found.sort(key=lambda p: not p.extra.get("default"))
        return found


# ----------------------------------------------------------------- Tor Browser
TOR_NOTE = ("Tor Browser 不保存瀏覽紀錄，但書籤會保留；" + SNAPSHOT_NOTE)
_TOR_PROFILE_REL = Path("Browser") / "TorBrowser" / "Data" / "Browser"


def tor_profile_dirs(candidate: Path) -> list[Path]:
    """Profile dirs (containing places.sqlite) for an install dir, its Browser/ dir or a profile dir."""
    candidate = Path(candidate)
    if candidate.is_file() and candidate.name.lower() == PLACES:
        return [candidate.parent]
    if not candidate.is_dir():
        return []
    if (candidate / PLACES).is_file():
        return [candidate]
    out = []
    for data in (candidate / _TOR_PROFILE_REL, candidate / Path(*_TOR_PROFILE_REL.parts[1:]),
                 candidate / "TorBrowser-Data" / "Browser", candidate / "Browser", candidate):
        if data.is_dir():
            out += [d for d in sorted(data.glob("*.default*")) if (d / PLACES).is_file()]
    return out


def tor_candidates(env: Env) -> list[Path]:
    h = env.home
    names = ("Tor Browser", "tor-browser", "Tor Browser (en-US)", "tor-browser_en-US")
    roots = [h / "Desktop", h / "OneDrive" / "Desktop", h / "桌面", h / "Downloads", h]
    c = [r / n for r in roots for n in names]
    if env.platform == "win32":
        for base in (env.localappdata, env.appdata):
            if base:
                c += [base / "Tor Browser", base / "Programs" / "Tor Browser"]
    elif env.platform == "darwin":
        c.append(h / "Library" / "Application Support" / "TorBrowser-Data" / "Browser")
    else:
        tbb = h / ".local" / "share" / "torbrowser" / "tbb"
        c += [tbb / arch / "tor-browser" for arch in ("x86_64", "i686", "aarch64")]
        c += [tbb / arch / "tor-browser_en-US" for arch in ("x86_64", "i686")]
        c.append(h / ".var" / "app" / "org.torproject.torbrowser-launcher" / "data"
                 / "torbrowser" / "tbb" / "x86_64" / "tor-browser")
    return [*c, *env.extra_dirs]


@register_source
class TorSource(GeckoSource):
    id = "tor"
    label = "Tor Browser"
    label_short = "Tor"
    note = TOR_NOTE
    help = ("Tor Browser 是免安裝版，請在設定中加入它的資料夾（例如 桌面\\Tor Browser），"
            "或手動選擇 profile.default 資料夾。")

    def discover(self, env: Env) -> list[Profile]:
        found: list[Profile] = []
        seen: set[str] = set()
        for cand in tor_candidates(env):
            for prof in tor_profile_dirs(cand):
                key = str(prof.resolve()).lower()
                if key in seen:
                    continue
                seen.add(key)
                found.append(self._tor_profile(prof))
        if len(found) > 1:   # several installs: show where each lives
            for p in found:
                p.name = f"{p.extra['install']}"
                p.account_hint = f"Tor / {p.name}"
        return found

    def _tor_profile(self, prof: Path) -> Profile:
        install = prof
        for parent in prof.parents:   # .../<install>/Browser/TorBrowser/Data/Browser/profile.default
            if (parent / "Browser" / "TorBrowser").is_dir():
                install = parent
                break
        p = self._profile(prof / PLACES, str(prof), "Tor Browser", install=str(install))
        p.account_hint = "Tor Browser"
        return p

    def profile_from_path(self, path: Path) -> Profile | None:
        dirs = tor_profile_dirs(Path(path))
        return self._tor_profile(dirs[0]) if dirs else None


# ----------------------------------------------------------------- Firefox JSON backup
MOZLZ4_MAGIC = b"mozLz40\0"


def decode_mozlz4(raw: bytes) -> bytes:
    try:
        import lz4.block  # optional, not a hard dependency
    except ImportError:
        raise ImportFormatError(
            "這是 Firefox 自動備份的 .jsonlz4 壓縮檔，需要安裝 lz4 套件才能讀取。"
            "請改用 Firefox「匯入與備份 → 備份…」產生的 .json，或「匯出書籤為 HTML…」。") from None
    if len(raw) < 12:
        raise ImportFormatError("jsonlz4 檔案不完整")
    size = int.from_bytes(raw[8:12], "little")
    try:
        return lz4.block.decompress(raw[12:], uncompressed_size=size)
    except Exception as e:
        raise ImportFormatError(f"jsonlz4 解壓縮失敗：{e}") from e


def _node_kind(node: dict) -> int:
    tc = node.get("typeCode")
    if tc in (1, 2, 3):
        return tc
    t = node.get("type", "")
    return {"text/x-moz-place": 1, "text/x-moz-place-container": 2,
            "text/x-moz-place-separator": 3}.get(t, 0)


def _node_guid(node: dict) -> str:
    return node.get("guid") or JSON_ROOT_NAMES.get(node.get("root", ""), "")


def parse_firefox_json(data: dict) -> list[BookmarkRecord]:
    if not isinstance(data, dict) or _node_kind(data) != TYPE_FOLDER:
        raise ImportFormatError("不是 Firefox 書籤備份（JSON 最外層應為資料夾）")

    # tags folder (if exported) -> uri: [tags]
    extra_tags: dict[str, list[str]] = {}
    out: list[BookmarkRecord] = []

    def collect_tags(tags_node):
        for tag in tags_node.get("children") or []:
            if _node_kind(tag) != TYPE_FOLDER:
                continue
            for b in tag.get("children") or []:
                if b.get("uri") and tag.get("title"):
                    extra_tags.setdefault(b["uri"], []).append(tag["title"])

    def walk(node, path: tuple[str, ...], kind: str):
        for child in node.get("children") or []:
            k = _node_kind(child)
            if k == TYPE_BOOKMARK:
                uri = child.get("uri") or ""
                if uri.lower().startswith("place:"):
                    continue
                tags = [t.strip() for t in str(child.get("tags") or "").split(",") if t.strip()]
                out.append(BookmarkRecord(
                    url=uri, title=child.get("title") or "", folder_path=path,
                    added_at=us_to_iso(child.get("dateAdded")),
                    modified_at=us_to_iso(child.get("lastModified")), root=kind,
                    tags=tuple(tags), keyword=child.get("keyword") or ""))
            elif k == TYPE_FOLDER:
                guid = _node_guid(child)
                if guid == TAGS_GUID:
                    collect_tags(child)
                elif guid in ROOT_GUIDS:
                    walk(child, path + (root_display_name(guid, child.get("title")),),
                         ROOT_GUIDS[guid][0])
                else:
                    walk(child, path + (child.get("title") or "",), kind)

    top_guid = _node_guid(data)
    if top_guid == ROOT_GUID:
        walk(data, (), ROOT_UNKNOWN)
    elif top_guid in ROOT_GUIDS:
        walk(data, (root_display_name(top_guid, data.get("title")),), ROOT_GUIDS[top_guid][0])
    else:
        walk(data, (data.get("title") or "",) if data.get("title") else (), ROOT_UNKNOWN)

    for r in out:
        for t in extra_tags.get(r.url, ()):
            if t not in r.tags:
                r.tags = r.tags + (t,)
    return out


@register_format
class FirefoxJsonFormat(FileFormat):
    id = "firefox_json"
    label = "Firefox 書籤備份 (JSON)"
    priority = 20   # before the generic Chromium JSON sniffer

    def sniff(self, text: str, raw: bytes | None = None) -> bool:
        if raw is not None and raw.startswith(MOZLZ4_MAGIC):
            return True
        head = (text or "").lstrip()[:4096]
        if not head.startswith("{"):
            return False
        return ("text/x-moz-place" in head or '"typeCode"' in head
                or '"placesRoot"' in head or ROOT_GUID in head)

    def parse(self, text: str, raw: bytes | None = None) -> list[BookmarkRecord]:
        if raw is not None and raw.startswith(MOZLZ4_MAGIC):
            text = decode_mozlz4(raw).decode("utf-8", errors="replace")
        try:
            data = json.loads(text)
        except ValueError as e:
            raise ImportFormatError(f"Firefox 書籤備份 JSON 解析失敗：{e}") from e
        recs = parse_firefox_json(data)
        for r in recs:
            r.source = self.id
        return recs
