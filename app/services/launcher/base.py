"""Open bookmarks in a chosen browser / profile / mode (see docs/LAUNCHER.md).

Strategy pattern, mirroring ``services/bookmark_sources``: one :class:`LaunchStrategy`
per browser, registered under the SAME id as its import adapter ("chrome", "edge",
"firefox", "tor", "duckduckgo" ...), so a target key is exactly the importer's profile
key (``"chrome:Profile 5"``) and profiles are discovered once, by the importer.

Nothing here runs a process by itself: :func:`plan` turns (target, urls, options) into a
list of :class:`Command` (argv lists, never a shell string) and :func:`execute` runs
them through an injectable ``popen`` so tests never spawn a browser.
"""
from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from ..bookmark_sources.base import Env, Profile

# Only these are ever handed to a browser (never javascript:, data:, chrome://, about: ...).
LAUNCH_SCHEMES = ("http://", "https://", "ftp://", "file:")
CONFIRM_OVER = 20          # the UI must confirm (and the API needs confirm=true) above this
MAX_URLS = 500             # hard cap per request
MAX_CMDLINE = 24000        # Windows CreateProcess limit is 32767 chars; leave headroom

WINDOW_MODES = ("same", "separate", "group")
FOCUS_MODES = ("front", "background")
DESKTOP_MODES = ("current", "any")


class LaunchError(ValueError):
    """Bad request (unknown target, unsupported option ...). Message is user-facing."""


# ----------------------------------------------------------------- options / data
@dataclass
class Options:
    private: bool = False
    window: str = "same"          # same | separate | group
    focus: str = "front"          # front | background
    desktop: str = "current"      # current | any

    @classmethod
    def from_json(cls, d: dict | None) -> "Options":
        d = d or {}
        o = cls(private=bool(d.get("private")),
                window=str(d.get("window") or "same"),
                focus=str(d.get("focus") or "front"),
                desktop=str(d.get("desktop") or "current"))
        if o.window not in WINDOW_MODES:
            raise LaunchError(f"未知的視窗模式：{o.window}")
        if o.focus not in FOCUS_MODES:
            raise LaunchError(f"未知的顯示方式：{o.focus}")
        if o.desktop not in DESKTOP_MODES:
            raise LaunchError(f"未知的桌面選項：{o.desktop}")
        return o

    @property
    def new_window(self) -> bool:
        """A NEW window always appears on the current virtual desktop; reusing an existing
        window may switch the user to that window's desktop. So 'current desktop' (default)
        always opens new windows; only desktop='any' + window='same' reuses a window."""
        return not (self.desktop == "any" and self.window == "same")


@dataclass
class Group:
    name: str
    urls: list[str]


@dataclass
class Command:
    argv: list[str]
    urls: list[str]
    group: str = ""
    kind: str = "exec"            # exec | webbrowser
    note: str = ""

    def display(self, platform: str = sys.platform) -> str:
        if self.kind == "webbrowser":
            return f"(系統預設瀏覽器) {' '.join(self.urls)}"
        return (subprocess.list2cmdline(self.argv) if platform.startswith("win")
                else shlex.join(self.argv))

    def to_json(self, platform: str = sys.platform) -> dict:
        return {"argv": self.argv, "display": self.display(platform), "urls": len(self.urls),
                "group": self.group, "kind": self.kind, "note": self.note}


def url_launchable(url) -> bool:
    if not isinstance(url, str):
        return False
    u = url.strip()
    return (bool(u) and u.lower().startswith(LAUNCH_SCHEMES)
            and not any(c in u for c in "\r\n\t\0"))


def filter_urls(urls) -> tuple[list[str], list[dict]]:
    """(kept, skipped[{url, reason}]); dedupes while keeping order."""
    kept, skipped, seen = [], [], set()
    for u in urls:
        if not url_launchable(u):
            skipped.append({"url": str(u)[:200], "reason": "不支援的網址類型（只開 http/https/ftp/file）"})
            continue
        u = u.strip()
        if u in seen:
            continue
        seen.add(u)
        kept.append(u)
    return kept, skipped


# ----------------------------------------------------------------- system access
def _reg_query(hive: str, key: str, value: str = "") -> str | None:
    try:
        import winreg
    except ImportError:
        return None
    root = {"HKLM": winreg.HKEY_LOCAL_MACHINE, "HKCU": winreg.HKEY_CURRENT_USER}[hive]
    try:
        with winreg.OpenKey(root, key) as k:
            v, _ = winreg.QueryValueEx(k, value)
            return str(v) if v else None
    except OSError:
        return None


def _reg_subkeys(hive: str, key: str) -> list[str]:
    try:
        import winreg
    except ImportError:
        return []
    root = {"HKLM": winreg.HKEY_LOCAL_MACHINE, "HKCU": winreg.HKEY_CURRENT_USER}[hive]
    out = []
    try:
        with winreg.OpenKey(root, key) as k:
            i = 0
            while True:
                try:
                    out.append(winreg.EnumKey(k, i))
                except OSError:
                    break
                i += 1
    except OSError:
        pass
    return out


@dataclass
class SysEnv:
    """Everything a strategy may look at to find an executable. Tests build a fake one."""
    env: Env
    reg_query: Callable[[str, str, str], str | None] = _reg_query
    reg_subkeys: Callable[[str, str], list[str]] = _reg_subkeys
    which: Callable[[str], str | None] = shutil.which
    is_file: Callable[[Path], bool] = lambda p: Path(p).is_file()
    program_dirs: tuple[Path, ...] = ()     # %ProgramFiles%, %ProgramFiles(x86)%, %LOCALAPPDATA%

    @property
    def platform(self) -> str:
        return self.env.platform

    @classmethod
    def current(cls, env: Env | None = None) -> "SysEnv":
        env = env or Env.current()
        dirs = []
        for var in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "LOCALAPPDATA"):
            v = os.environ.get(var)
            if v and Path(v) not in dirs:
                dirs.append(Path(v))
        return cls(env=env, program_dirs=tuple(dirs))

    # helpers -------------------------------------------------------------
    def app_path(self, exe: str) -> str | None:
        """Windows "App Paths" registration (what Win+R uses)."""
        key = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe}"
        for hive in ("HKCU", "HKLM"):
            v = self.reg_query(hive, key, "")
            if v:
                p = v.strip().strip('"')
                if self.is_file(Path(p)):
                    return p
        return None

    def start_menu_internet(self, match: str) -> str | None:
        """exe from HK*\\SOFTWARE\\Clients\\StartMenuInternet\\<name>\\shell\\open\\command."""
        base = r"SOFTWARE\Clients\StartMenuInternet"
        for hive in ("HKCU", "HKLM"):
            for name in self.reg_subkeys(hive, base):
                if match.lower() not in name.lower():
                    continue
                cmd = self.reg_query(hive, rf"{base}\{name}\shell\open\command", "")
                if not cmd:
                    continue
                cmd = cmd.strip()
                exe = cmd[1:].split('"', 1)[0] if cmd.startswith('"') else cmd.split(" ", 1)[0]
                if exe and self.is_file(Path(exe)):
                    return exe
        return None

    def first_file(self, rels) -> str | None:
        for base in self.program_dirs:
            for rel in rels:
                p = base / rel
                if self.is_file(p):
                    return str(p)
        return None


# ----------------------------------------------------------------- strategy
class LaunchStrategy(ABC):
    id: str = ""
    label: str = ""
    family: str = ""                    # chromium | gecko | other
    supports_profiles = True
    supports_private = True
    always_private = False              # Tor: every window is private
    supports_new_window = True
    supports_background = True          # best effort (see winapi.py)
    window_class: str = ""              # top-level window class, for background handling
    notes: tuple[str, ...] = ()         # honest per-browser caveats shown in the UI
    verified = True                     # False = built from docs, not tested on a real install

    @abstractmethod
    def find_exe(self, sysenv: SysEnv, profile: Profile | None) -> str | None:
        """Absolute path of the browser executable, or None if not installed."""

    @abstractmethod
    def build(self, exe: str, profile: Profile | None, groups: list[Group],
              opts: Options) -> tuple[list[Command], list[str]]:
        """(commands, warnings). Must only put already-filtered URLs into argv."""

    def capabilities(self) -> dict:
        return {"profiles": self.supports_profiles, "private": self.supports_private,
                "always_private": self.always_private, "new_window": self.supports_new_window,
                "background": self.supports_background, "verified": self.verified}


_STRATEGIES: dict[str, LaunchStrategy] = {}


def register_strategy(cls):
    inst = cls()
    assert inst.id and inst.id not in _STRATEGIES, f"duplicate/empty strategy id {inst.id!r}"
    _STRATEGIES[inst.id] = inst
    return cls


def strategies() -> list[LaunchStrategy]:
    return list(_STRATEGIES.values())


def get_strategy(sid: str) -> LaunchStrategy:
    try:
        return _STRATEGIES[sid]
    except KeyError:
        raise LaunchError(f"不支援的瀏覽器：{sid}") from None


def chunk_urls(prefix_len: int, urls: list[str], limit: int | None = None,
               per_item: int = 3) -> list[list[str]]:
    """Split so each command line stays under ``limit`` characters."""
    limit = limit or MAX_CMDLINE
    chunks, cur, size = [], [], prefix_len
    for u in urls:
        add = len(u) + per_item
        if cur and size + add > limit:
            chunks.append(cur)
            cur, size = [], prefix_len
        cur.append(u)
        size += add
    if cur:
        chunks.append(cur)
    return chunks


# ----------------------------------------------------------------- run
@dataclass
class ExecResult:
    launched: int = 0
    errors: list[str] = field(default_factory=list)


def _startupinfo(background: bool):
    if not sys.platform.startswith("win") or not background:
        return None
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = 7    # SW_SHOWMINNOACTIVE - honoured by a browser that is NOT yet running
    return si


def execute(commands: list[Command], opts: Options, *, popen=subprocess.Popen,
            open_url=None, sleep=time.sleep, delay: float = 0.35) -> ExecResult:
    """Run the planned commands. ``popen`` / ``open_url`` are injectable for tests."""
    res = ExecResult()
    for i, c in enumerate(commands):
        if i:
            sleep(delay)   # let the browser's single-instance handoff finish, keeps window order
        try:
            if c.kind == "webbrowser":
                if open_url is None:
                    import webbrowser
                    open_url = webbrowser.open
                for j, u in enumerate(c.urls):
                    open_url(u, new=1 if j == 0 else 2)
            else:
                kw = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, close_fds=True, shell=False)
                if sys.platform.startswith("win"):
                    kw["creationflags"] = 0x00000008 | 0x00000200   # DETACHED | NEW_PROCESS_GROUP
                    si = _startupinfo(opts.focus == "background")
                    if si is not None:
                        kw["startupinfo"] = si
                else:
                    kw["start_new_session"] = True
                popen(c.argv, **kw)
            res.launched += 1
        except OSError as e:
            res.errors.append(f"{c.group or '開啟'}：{e}")
    return res
