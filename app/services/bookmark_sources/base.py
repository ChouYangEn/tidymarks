"""Canonical bookmark format + the two strategy interfaces (see docs/IMPORT.md).

Every browser is different on disk; nothing outside this package should care.
Each adapter turns its own storage into a list of :class:`BookmarkRecord` (our
canonical format), :func:`normalize` applies the shared "patching" rules, and
:meth:`BookmarkRecord.to_item` produces the flat dict the database layer and the
Netscape-HTML exporter already understand.

Two kinds of strategy:

* :class:`FileFormat` - parses bytes the user uploaded / pasted
  (Netscape HTML, Chromium ``Bookmarks`` JSON, Firefox JSON backup ...).
* :class:`BrowserSource` - finds the browser's profiles on this computer and
  reads their bookmark store directly (Chrome, Edge, Firefox, Tor, DuckDuckGo ...).

Adding a browser = one new module with a subclass decorated by
:func:`register_source` (and listed in ``bookmark_sources/__init__.py``).
Nothing else changes; a broken adapter only breaks itself (see
:func:`discover_all`).
"""
from __future__ import annotations

import os
import sys
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

# javascript: = bookmarklets: kept (and exported), but never rendered as a link, fetched or opened.
ALLOWED_SCHEMES = ("http://", "https://", "ftp://", "file:", "javascript:")
BOOKMARKLET_SCHEME = "javascript:"
FOLDER_SEP = "/"
FOLDER_SEP_PATCH = "／"   # a "/" inside one folder name would split the path: use the full-width slash

# Root kinds, so later code can tell "the toolbar" apart in any browser / language.
ROOT_TOOLBAR, ROOT_MENU, ROOT_OTHER, ROOT_MOBILE, ROOT_UNKNOWN = (
    "toolbar", "menu", "other", "mobile", "")


class ImportFormatError(ValueError):
    pass


class SourceReadError(RuntimeError):
    """A browser store exists but could not be read (locked, corrupt, unsupported version)."""


# ----------------------------------------------------------------- canonical format
@dataclass
class BookmarkRecord:
    """One bookmark in our canonical format.

    ``folder_path`` is a tuple of folder names from the root (root folder name
    included, as the browser shows it, e.g. ``("Bookmarks bar", "Dev")``).
    Times are ISO-8601 UTC strings (``2024-01-02T03:04:05+00:00``) or None.
    """
    url: str
    title: str = ""
    folder_path: tuple[str, ...] = ()
    added_at: str | None = None
    modified_at: str | None = None
    root: str = ROOT_UNKNOWN            # one of the ROOT_* kinds
    source: str = ""                    # BrowserSource.id or FileFormat.id that produced it
    profile: str = ""                   # profile label, e.g. "Profile 1 (me@gmail.com)"
    tags: tuple[str, ...] = ()          # browser-side tags (Firefox); informational
    keyword: str = ""                   # browser-side keyword (Firefox); informational

    @property
    def folder(self) -> str:
        return FOLDER_SEP.join(self.folder_path)

    def to_item(self) -> dict:
        """Flat dict for insert_bookmarks() / export (keys: url, title, folder, added_at, modified_at)."""
        return {"url": self.url, "title": self.title, "folder": self.folder,
                "added_at": self.added_at, "modified_at": self.modified_at}


def url_ok(url: str | None) -> bool:
    return bool(url) and url.strip().lower().startswith(ALLOWED_SCHEMES)


def iso_utc(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat()


def _clean_time(value) -> str | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.year < 1990 or dt.year > 2200:    # zero / garbage timestamps from some exporters
        return None
    return iso_utc(dt)


def clean_folder_name(name) -> str:
    name = " ".join(str(name or "").split())
    return name.replace(FOLDER_SEP, FOLDER_SEP_PATCH) if name else "(未命名)"


def normalize(rec: BookmarkRecord) -> BookmarkRecord | None:
    """Shared patching applied to every record from every adapter. None = drop it.

    - only http(s)/ftp/file URLs and javascript: bookmarklets
      (drops place:, about:, chrome://, data: ...)
    - title whitespace collapsed; empty title -> URL
    - folder names cleaned; "/" inside a name -> "／" so the path stays unambiguous
    - times re-emitted as ISO UTC; impossible dates -> None
    """
    if not url_ok(rec.url):
        return None
    url = rec.url.strip()
    title = " ".join((rec.title or "").split()) or (
        "(小書籤)" if url.lower().startswith(BOOKMARKLET_SCHEME) else url)
    return BookmarkRecord(
        url=url, title=title,
        folder_path=tuple(clean_folder_name(p) for p in rec.folder_path),
        added_at=_clean_time(rec.added_at), modified_at=_clean_time(rec.modified_at),
        root=rec.root or ROOT_UNKNOWN, source=rec.source, profile=rec.profile,
        tags=tuple(t for t in (" ".join(str(x).split()) for x in rec.tags) if t),
        keyword=(rec.keyword or "").strip())


def normalize_all(records) -> list[BookmarkRecord]:
    return [r for r in (normalize(x) for x in records) if r is not None]


# ----------------------------------------------------------------- environment
@dataclass
class Env:
    """Where to look. Tests build their own; :meth:`current` reads the real machine."""
    platform: str                       # "win32" | "darwin" | "linux"
    home: Path
    appdata: Path | None = None         # %APPDATA% (Roaming), Windows only
    localappdata: Path | None = None    # %LOCALAPPDATA%, Windows only
    extra_dirs: tuple[Path, ...] = ()   # user-configured extra places (e.g. portable Tor Browser)

    @classmethod
    def current(cls, extra_dirs=()) -> "Env":
        env_extra = [p for p in os.environ.get("BOOKMARK_SOURCE_DIRS", "").split(os.pathsep) if p]
        return cls(platform=sys.platform, home=Path.home(),
                   appdata=Path(os.environ["APPDATA"]) if os.environ.get("APPDATA") else None,
                   localappdata=(Path(os.environ["LOCALAPPDATA"])
                                 if os.environ.get("LOCALAPPDATA") else None),
                   extra_dirs=tuple(Path(p) for p in [*env_extra, *extra_dirs]))


@dataclass
class Profile:
    """One readable bookmark store found on this computer."""
    source_id: str                      # BrowserSource.id
    profile_id: str                     # stable within the source, e.g. "Default", "Profile 1"
    name: str                           # what the user sees, e.g. "Profile 1 (me@gmail.com)"
    path: Path                          # the bookmark store file (Bookmarks, places.sqlite, ...)
    account_hint: str = ""              # suggested account label for the import
    note: str = ""                      # e.g. "瀏覽器開著時會讀取快照"
    extra: dict = field(default_factory=dict)

    @property
    def key(self) -> str:
        return f"{self.source_id}:{self.profile_id}"

    def to_json(self) -> dict:
        return {"key": self.key, "source": self.source_id, "profile_id": self.profile_id,
                "name": self.name, "path": str(self.path), "account_hint": self.account_hint,
                "note": self.note}


# ----------------------------------------------------------------- strategies
class FileFormat(ABC):
    """Strategy: parse an uploaded / pasted bookmark file."""
    id: str = ""
    label: str = ""
    priority: int = 100                 # lower = tried first by detect_format()

    @abstractmethod
    def sniff(self, text: str, raw: bytes | None = None) -> bool:
        """Cheap check: does this content look like my format?"""

    @abstractmethod
    def parse(self, text: str, raw: bytes | None = None) -> list[BookmarkRecord]:
        """Parse to canonical records (normalize() is applied by the caller). Raise ImportFormatError."""


class BrowserSource(ABC):
    """Strategy: find and read a browser's bookmark store on this computer."""
    id: str = ""
    label: str = ""
    family: str = ""                    # "chromium" | "gecko" | "other"
    help: str = ""                      # one-line hint shown when nothing is found

    @abstractmethod
    def discover(self, env: Env) -> list[Profile]:
        """Profiles found on this machine (never raises for 'not installed': return [])."""

    @abstractmethod
    def read(self, profile: Profile) -> list[BookmarkRecord]:
        """Read one profile's bookmarks (raise SourceReadError on failure)."""

    def profile_from_path(self, path: Path) -> Profile | None:
        """A user-picked file or profile folder for this browser -> Profile, or None if not ours."""
        return None


# ----------------------------------------------------------------- registry
_FORMATS: dict[str, FileFormat] = {}
_SOURCES: dict[str, BrowserSource] = {}


def register_format(cls):
    inst = cls()
    assert inst.id and inst.id not in _FORMATS, f"duplicate/empty format id {inst.id!r}"
    _FORMATS[inst.id] = inst
    return cls


def register_source(cls):
    inst = cls()
    assert inst.id and inst.id not in _SOURCES, f"duplicate/empty source id {inst.id!r}"
    _SOURCES[inst.id] = inst
    return cls


def formats() -> list[FileFormat]:
    return sorted(_FORMATS.values(), key=lambda f: (f.priority, f.id))


def sources() -> list[BrowserSource]:
    return list(_SOURCES.values())


def get_source(source_id: str) -> BrowserSource:
    try:
        return _SOURCES[source_id]
    except KeyError:
        raise KeyError(f"未知的瀏覽器來源：{source_id}") from None


def decode_bytes(raw: bytes) -> str:
    for enc in ("utf-8-sig", "utf-16"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def detect_format(text: str, raw: bytes | None = None) -> FileFormat | None:
    for f in formats():
        try:
            if f.sniff(text, raw):
                return f
        except Exception:   # a buggy sniffer must not block the others
            continue
    return None


def parse_file(content) -> list[BookmarkRecord]:
    """Auto-detect the format of ``content`` (str or bytes) and return normalized records."""
    raw = bytes(content) if isinstance(content, (bytes, bytearray)) else None
    text = decode_bytes(raw) if raw is not None else (content or "")
    fmt = detect_format(text, raw)
    if fmt is None:
        names = "、".join(f.label for f in formats())
        raise ImportFormatError(f"無法辨識的書籤格式（支援：{names}）")
    recs = fmt.parse(text, raw)
    for r in recs:
        r.source = r.source or fmt.id
    return normalize_all(recs)


def discover_all(env: Env | None = None) -> list[dict]:
    """[{source, label, family, help, profiles: [...], error}] for every registered browser."""
    env = env or Env.current()
    out = []
    for s in sources():
        entry = {"source": s.id, "label": s.label, "family": s.family, "help": s.help,
                 "profiles": [], "error": None}
        try:
            entry["profiles"] = [p.to_json() for p in s.discover(env)]
        except Exception as e:   # one broken adapter never hides the others
            entry["error"] = f"{type(e).__name__}: {e}"
        out.append(entry)
    return out


def find_profile(key: str, env: Env | None = None) -> Profile:
    source_id, _, profile_id = key.partition(":")
    src = get_source(source_id)
    for p in src.discover(env or Env.current()):
        if p.profile_id == profile_id:
            return p
    raise KeyError(f"找不到設定檔：{key}")


def read_profile(profile: Profile) -> list[BookmarkRecord]:
    src = get_source(profile.source_id)
    recs = src.read(profile)
    for r in recs:
        r.source = r.source or src.id
        r.profile = r.profile or profile.name
    return normalize_all(recs)
