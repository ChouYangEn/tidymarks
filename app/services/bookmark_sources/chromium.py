"""Chromium-family browser sources: Google Chrome, Microsoft Edge, Brave, Vivaldi, Chromium.

All of them share one on-disk layout::

    <user data dir>/
        Local State                 JSON; profile.info_cache[<dir>] = {name, gaia_name, user_name}
        Default/Bookmarks           JSON bookmark store (+ Bookmarks.bak)
        Default/AccountBookmarks    same format, account-storage bookmarks (newer Chrome)
        Profile 1/Bookmarks
        ...

so :class:`ChromiumSource` does everything and each browser only declares its
per-OS user-data directories. Adding another Chromium browser = one small
subclass with ``@register_source``.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

from .base import (BookmarkRecord, BrowserSource, Env, ImportFormatError, Profile,
                   SourceReadError, register_source)
from .file_formats import parse_chromium_records

_PROFILE_DIR_RE = re.compile(r"^(Default|Profile \d+)$")
_SKIP_DIRS = {"System Profile", "Guest Profile"}
BOOKMARKS = "Bookmarks"
# Newer Chrome keeps bookmarks of a signed-in account (without full Sync) in a
# separate store with the same JSON format.
ACCOUNT_BOOKMARKS = "AccountBookmarks"
STORE_FILES = (BOOKMARKS, ACCOUNT_BOOKMARKS)


def _platform_key(platform: str) -> str:
    if platform.startswith("win"):
        return "win32"
    if platform == "darwin":
        return "darwin"
    return "linux"


def _load_json_file(path: Path):
    """Copy the bytes first (the browser may be rewriting the file) and parse."""
    data = path.read_bytes()
    return json.loads(data.decode("utf-8-sig"))


def _read_local_state(user_data: Path) -> dict:
    try:
        st = _load_json_file(user_data / "Local State")
        cache = st.get("profile", {}).get("info_cache", {})
        return cache if isinstance(cache, dict) else {}
    except (OSError, ValueError, AttributeError):
        return {}


class ChromiumSource(BrowserSource):
    """Reusable base: subclasses set id / label and ``user_data_dirs``."""
    family = "chromium"
    # platform key -> list of (base, relative path); base is "localappdata" | "home"
    user_data_dirs: dict[str, tuple[tuple[str, str], ...]] = {}
    # lower-case path fragments that identify this browser in a user-picked path
    path_markers: tuple[str, ...] = ()
    accept_any_path = False     # generic fallback: claims any Chromium Bookmarks file

    @property
    def help(self) -> str:   # type: ignore[override]
        return f"找不到 {self.label} 的設定檔；若是可攜版，請直接選擇設定檔資料夾或其中的 Bookmarks 檔。"

    # ---------------------------------------------------------------- discovery
    def candidate_dirs(self, env: Env) -> list[Path]:
        key = _platform_key(env.platform)
        out = []
        for base, rel in self.user_data_dirs.get(key, ()):
            if base == "localappdata":
                root = env.localappdata or (env.home / "AppData" / "Local")
            else:
                root = env.home
            out.append(root / rel)
        return out

    def discover(self, env: Env) -> list[Profile]:
        profiles: list[Profile] = []
        seen: set[str] = set()
        for ud in self.candidate_dirs(env):
            if not ud.is_dir():
                continue
            info = _read_local_state(ud)
            try:
                subdirs = sorted((d for d in ud.iterdir() if d.is_dir()), key=_profile_sort_key)
            except OSError:
                continue
            for d in subdirs:
                if d.name in _SKIP_DIRS:
                    continue
                if not (_PROFILE_DIR_RE.match(d.name) or d.name in info):
                    continue
                stores = _store_files(d)
                if not stores:
                    continue
                pid = d.name if d.name not in seen else f"{d.name}@{ud}"
                seen.add(pid)
                profiles.append(self._make_profile(pid, d, stores, info.get(d.name) or {}))
        return profiles

    def _make_profile(self, profile_id: str, profile_dir: Path, stores: list[Path],
                      info: dict) -> Profile:
        display = (info.get("name") or info.get("gaia_name") or "").strip() or profile_dir.name
        email = (info.get("user_name") or "").strip()
        detail = " · ".join(x for x in (display if display != profile_dir.name else "", email) if x)
        name = f"{profile_dir.name}（{detail}）" if detail else profile_dir.name
        names = [s.name for s in stores]
        notes = []
        if ACCOUNT_BOOKMARKS in names:
            notes.append("含帳號書籤（AccountBookmarks）")
        if all(n.endswith(".bak") for n in names):
            notes.append("只找到備份檔 .bak")
        return Profile(source_id=self.id, profile_id=profile_id, name=name, path=stores[0],
                       account_hint=email or f"{self.label} / {display}", note="；".join(notes),
                       extra={"profile_dir": str(profile_dir), "email": email,
                              "display_name": display, "stores": [str(x) for x in stores]})

    # ------------------------------------------------------------------ reading
    def read(self, profile: Profile) -> list[BookmarkRecord]:
        """Read every store of the profile (local ``Bookmarks`` + ``AccountBookmarks``).

        Each store falls back to its ``.bak``; if any store is unreadable the whole
        read fails, so an import is never silently partial.
        """
        stores = [Path(x) for x in (profile.extra or {}).get("stores") or [profile.path]]
        out: list[BookmarkRecord] = []
        for store in stores:
            out.extend(self._read_store(store))
        return out

    def _read_store(self, path: Path) -> list[BookmarkRecord]:
        candidates = [path]
        if not path.name.endswith(".bak"):
            candidates.append(path.with_name(path.name + ".bak"))
        errors: list[str] = []
        for p in candidates:
            data = self._load_with_retry(p, errors)
            if data is None:
                continue
            try:
                return parse_chromium_records(data)
            except ImportFormatError as e:
                errors.append(f"{p.name}: {e}")
        raise SourceReadError(f"無法讀取 {self.label} 書籤（{'；'.join(errors) or path}）")

    @staticmethod
    def _load_with_retry(p: Path, errors: list):
        for attempt in range(2):
            try:
                return _load_json_file(p)
            except FileNotFoundError:
                errors.append(f"{p.name}: 檔案不存在")
                return None
            except OSError as e:
                errors.append(f"{p.name}: {e.strerror or e}")
                return None
            except ValueError as e:   # half-written file: wait a moment and retry once
                if attempt == 0:
                    time.sleep(0.2)
                    continue
                errors.append(f"{p.name}: JSON 損毀（{e}）")
        return None

    # --------------------------------------------------------- user-picked path
    def profile_from_path(self, path: Path) -> Profile | None:
        """A profile folder (all its stores) or one bookmark file (just that file)."""
        path = Path(path)
        if path.is_dir():
            profile_dir, stores = path, _store_files(path)
        elif path.is_file():
            profile_dir, stores = path.parent, [path]
        else:
            return None
        if not stores:
            return None
        low = str(path.resolve()).replace("\\", "/").lower()
        if not any(m in low for m in self.path_markers):
            if not (self.accept_any_path and _looks_like_chromium_json(stores[0])):
                return None
        info = _read_local_state(profile_dir.parent).get(profile_dir.name) or {}
        return self._make_profile(f"path:{path}", profile_dir, stores, info)


def _store_files(profile_dir: Path) -> list[Path]:
    """Existing bookmark stores: local + account storage; .bak only when the main file is gone."""
    out = []
    for n in STORE_FILES:
        p = profile_dir / n
        if p.is_file():
            out.append(p)
        elif (profile_dir / (n + ".bak")).is_file():
            out.append(profile_dir / (n + ".bak"))
    return out


def _profile_sort_key(d: Path):
    if d.name == "Default":
        return (0, 0, d.name)
    m = re.match(r"^Profile (\d+)$", d.name)
    return (1, int(m.group(1)), d.name) if m else (2, 0, d.name)


def _looks_like_chromium_json(p: Path) -> bool:
    try:
        with p.open("rb") as f:
            head = f.read(4096).decode("utf-8-sig", errors="replace")
    except OSError:
        return False
    return head.lstrip().startswith("{") and '"roots"' in head


def _dirs(win: str, mac: str, linux: str):
    return {"win32": (("localappdata", win),),
            "darwin": (("home", f"Library/Application Support/{mac}"),),
            "linux": (("home", f".config/{linux}"),)}


# ------------------------------------------------------------------ browsers
@register_source
class ChromeSource(ChromiumSource):
    id = "chrome"
    label = "Google Chrome"
    user_data_dirs = _dirs("Google/Chrome/User Data", "Google/Chrome", "google-chrome")
    path_markers = ("google/chrome", "google-chrome")


@register_source
class EdgeSource(ChromiumSource):
    id = "edge"
    label = "Microsoft Edge"
    user_data_dirs = _dirs("Microsoft/Edge/User Data", "Microsoft Edge", "microsoft-edge")
    path_markers = ("microsoft/edge", "microsoft edge", "microsoft-edge")


@register_source
class BraveSource(ChromiumSource):
    id = "brave"
    label = "Brave"
    user_data_dirs = _dirs("BraveSoftware/Brave-Browser/User Data",
                           "BraveSoftware/Brave-Browser", "BraveSoftware/Brave-Browser")
    path_markers = ("bravesoftware/brave-browser",)


@register_source
class VivaldiSource(ChromiumSource):
    id = "vivaldi"
    label = "Vivaldi"
    user_data_dirs = _dirs("Vivaldi/User Data", "Vivaldi", "vivaldi")
    path_markers = ("vivaldi",)


@register_source
class ChromiumBrowserSource(ChromiumSource):
    """Open-source Chromium; also the fallback for a copied/portable Bookmarks file."""
    id = "chromium"
    label = "Chromium"
    user_data_dirs = _dirs("Chromium/User Data", "Chromium", "chromium")
    path_markers = ("/chromium/",)
    accept_any_path = True
