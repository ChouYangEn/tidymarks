"""Per-browser launch strategies. Ids match the import adapters in services/bookmark_sources.

Adding a browser = one subclass with ``@register_strategy`` (Chromium forks: just set
``id``, ``label``, the exe names and install folders).
"""
from __future__ import annotations

from pathlib import Path

from ..bookmark_sources.base import Profile
from .base import (Command, Group, LaunchStrategy, Options, SysEnv, chunk_urls,
                   register_strategy)


def _mac_app(sysenv: SysEnv, app: str, binary: str) -> str | None:
    for root in (Path("/Applications"), sysenv.env.home / "Applications"):
        p = root / f"{app}.app" / "Contents" / "MacOS" / binary
        if sysenv.is_file(p):
            return str(p)
    return None


# ----------------------------------------------------------------- Chromium family
class ChromiumLaunch(LaunchStrategy):
    """Chrome / Edge / Brave / Vivaldi / Chromium share every switch except incognito.

    * ``--profile-directory=<dir>``  which profile ("Default", "Profile 5")
    * ``--incognito`` (Edge: ``--inprivate``)
    * ``--new-window``  new window -> always on the CURRENT virtual desktop
    * ``--`` ends switch parsing, so a URL can never be read as a switch
    If the browser is already running, the new process hands the command line to the
    running one and exits (single instance), which is why background handling is done
    on the window afterwards (winapi.py), not on the process.
    """
    family = "chromium"
    window_class = "Chrome_WidgetWin_1"
    private_flag = "--incognito"
    exe_name = ""                               # App Paths key on Windows
    win_rels: tuple[str, ...] = ()              # relative to Program Files / LOCALAPPDATA
    use_app_paths = True
    mac_app: tuple[str, str] = ("", "")         # (App bundle name, binary)
    linux_bins: tuple[str, ...] = ()
    start_menu_match = ""
    notes = ("瀏覽器已在執行時，命令會交給既有的瀏覽器處理；背景模式靠開啟後把新視窗最小化（盡力而為）。",)

    def find_exe(self, sysenv, profile):
        if sysenv.platform.startswith("win"):
            return ((self.use_app_paths and sysenv.app_path(self.exe_name))
                    or sysenv.first_file(self.win_rels)
                    or (self.start_menu_match and sysenv.start_menu_internet(self.start_menu_match))
                    or None)
        if sysenv.platform == "darwin":
            return _mac_app(sysenv, *self.mac_app) if self.mac_app[0] else None
        for b in self.linux_bins:
            p = sysenv.which(b)
            if p:
                return p
        return None

    def profile_args(self, profile: Profile | None) -> list[str]:
        if profile is None:
            return []
        pdir = Path((profile.extra or {}).get("profile_dir") or profile.path.parent)
        args = []
        if "@" in profile.profile_id:   # profile from a non-default user-data dir
            args.append(f"--user-data-dir={pdir.parent}")
        args.append(f"--profile-directory={pdir.name}")
        return args

    def build(self, exe, profile, groups, opts):
        base = [exe, *self.profile_args(profile)]
        if opts.private:
            base.append(self.private_flag)
        cmds = []
        for g in groups:
            first = True
            prefix_len = sum(len(a) + 3 for a in base) + 20
            for chunk in chunk_urls(prefix_len, g.urls):
                # later chunks of one group go into the window the first chunk opened
                nw = ["--new-window"] if (opts.new_window and first) else []
                cmds.append(Command(argv=[*base, *nw, "--", *chunk], urls=chunk, group=g.name))
                first = False
        return cmds, []


@register_strategy
class ChromeLaunch(ChromiumLaunch):
    id, label = "chrome", "Google Chrome"
    exe_name = "chrome.exe"
    win_rels = (r"Google\Chrome\Application\chrome.exe",)
    mac_app = ("Google Chrome", "Google Chrome")
    linux_bins = ("google-chrome", "google-chrome-stable")
    start_menu_match = "Google Chrome"


@register_strategy
class EdgeLaunch(ChromiumLaunch):
    id, label = "edge", "Microsoft Edge"
    private_flag = "--inprivate"
    exe_name = "msedge.exe"
    win_rels = (r"Microsoft\Edge\Application\msedge.exe",)
    mac_app = ("Microsoft Edge", "Microsoft Edge")
    linux_bins = ("microsoft-edge", "microsoft-edge-stable")
    start_menu_match = "Microsoft Edge"


@register_strategy
class BraveLaunch(ChromiumLaunch):
    id, label = "brave", "Brave"
    exe_name = "brave.exe"
    win_rels = (r"BraveSoftware\Brave-Browser\Application\brave.exe",)
    mac_app = ("Brave Browser", "Brave Browser")
    linux_bins = ("brave-browser", "brave")
    start_menu_match = "Brave"


@register_strategy
class VivaldiLaunch(ChromiumLaunch):
    id, label = "vivaldi", "Vivaldi"
    exe_name = "vivaldi.exe"
    win_rels = (r"Vivaldi\Application\vivaldi.exe",)
    mac_app = ("Vivaldi", "Vivaldi")
    linux_bins = ("vivaldi", "vivaldi-stable")
    start_menu_match = "Vivaldi"


@register_strategy
class ChromiumBrowserLaunch(ChromiumLaunch):
    id, label = "chromium", "Chromium"
    exe_name = "chrome.exe"
    use_app_paths = False          # App Paths\chrome.exe is Google Chrome
    win_rels = (r"Chromium\Application\chrome.exe",)
    mac_app = ("Chromium", "Chromium")
    linux_bins = ("chromium", "chromium-browser")


# ----------------------------------------------------------------- Gecko family
class GeckoLaunch(LaunchStrategy):
    """Firefox command line: ``-new-window <url>``, ``-new-tab <url>``, ``-private-window <url>``.

    One argv can chain them: ``-new-window a -new-tab b -new-tab c`` opens a new window
    with a, then b and c as tabs of that (now most recent) window. A running instance
    of the same profile receives the command (remoting), so we never pass ``-no-remote``
    (that would fail with "already running").
    """
    family = "gecko"
    window_class = "MozillaWindowClass"
    PRIVATE_NOTE = "Firefox 的私密網址一律放進同一個私密視窗（Firefox 本身的行為），無法分開視窗。"

    def profile_args(self, profile: Profile | None) -> list[str]:
        return []

    def _urls_args(self, urls: list[str], opts: Options, private: bool) -> list[str]:
        out: list[str] = []
        if private:
            for u in urls:
                out += ["-private-window", u]
            return out
        for i, u in enumerate(urls):
            out += ["-new-window" if (i == 0 and opts.new_window) else "-new-tab", u]
        return out

    def build(self, exe, profile, groups, opts):
        base = [exe, *self.profile_args(profile)]
        private = opts.private and self.supports_private
        warnings = []
        if private and opts.window != "same":
            warnings.append(self.PRIVATE_NOTE)
        cmds = []
        prefix_len = sum(len(a) + 3 for a in base) + 20
        for g in groups:
            first = True
            for chunk in chunk_urls(prefix_len, g.urls, per_item=20):
                # later chunks: plain -new-tab, i.e. into the window the first chunk opened
                o = opts if first else Options(private=opts.private, window="same",
                                               focus=opts.focus, desktop="any")
                cmds.append(Command(argv=[*base, *self._urls_args(chunk, o, private)],
                                    urls=chunk, group=g.name))
                first = False
        return cmds, warnings


@register_strategy
class FirefoxLaunch(GeckoLaunch):
    id, label = "firefox", "Mozilla Firefox"
    notes = ("非預設設定檔用 -P <名稱> 開啟；該設定檔若已開著，網址會交給它。",
             GeckoLaunch.PRIVATE_NOTE)

    def find_exe(self, sysenv, profile):
        if sysenv.platform.startswith("win"):
            return (sysenv.app_path("firefox.exe")
                    or sysenv.first_file((r"Mozilla Firefox\firefox.exe",))
                    or sysenv.start_menu_internet("Firefox") or None)
        if sysenv.platform == "darwin":
            return _mac_app(sysenv, "Firefox", "firefox")
        return sysenv.which("firefox") or sysenv.which("firefox-esr")

    def profile_args(self, profile):
        if profile is None or (profile.extra or {}).get("default"):
            return []      # default profile: plain command, best chance of reusing the running one
        pid = profile.profile_id
        if "/" in pid and pid.split("/", 1)[0] in ("snap", "flatpak"):
            return ["-profile", str(profile.path.parent)]
        return ["-P", profile.name]


@register_strategy
class TorLaunch(GeckoLaunch):
    id, label = "tor", "Tor Browser"
    supports_profiles = False      # one profile per install; the install IS the target
    supports_private = False
    always_private = True
    verified = False
    notes = ("Tor Browser 永遠是隱私模式；第一次開啟需要先連上 Tor 網路，可能要等一下。",
             "Tor 已在執行時，有些版本會顯示「已在執行」而不接受網址；此時請先關閉 Tor 再試。")

    def find_exe(self, sysenv, profile):
        installs = []
        if profile is not None and (profile.extra or {}).get("install"):
            installs.append(Path(profile.extra["install"]))
        for inst in installs:
            for rel in ("Browser/firefox.exe", "Browser/firefox", "Browser/start-tor-browser",
                        "Contents/MacOS/firefox", "firefox.exe"):
                p = inst / rel
                if sysenv.is_file(p):
                    return str(p)
        if sysenv.platform == "darwin":
            return _mac_app(sysenv, "Tor Browser", "firefox")
        return None


# ----------------------------------------------------------------- DuckDuckGo
@register_strategy
class DuckDuckGoLaunch(LaunchStrategy):
    """DuckDuckGo has no documented command-line switches (no profiles, no private flag).

    Windows: the MSIX app registers as a browser (StartMenuInternet / App Paths) only on
    some versions; if found, URLs are passed as plain arguments - NOT VERIFIED on a real
    install. Otherwise make DuckDuckGo the default browser and use 系統預設瀏覽器.
    macOS: ``open -a DuckDuckGo <urls>``.
    """
    id, label = "duckduckgo", "DuckDuckGo"
    family = "other"
    supports_profiles = supports_private = supports_new_window = supports_background = False
    verified = False
    notes = ("DuckDuckGo 沒有公開的命令列參數：無法選設定檔、隱私視窗或新視窗，網址會開在它目前的視窗。",
             "Windows 版若找不到程式，請把 DuckDuckGo 設為預設瀏覽器，改用「系統預設瀏覽器」。")

    def find_exe(self, sysenv, profile):
        if sysenv.platform.startswith("win"):
            alias = (sysenv.env.localappdata / "Microsoft" / "WindowsApps" / "DuckDuckGo.exe"
                     if sysenv.env.localappdata else None)
            return (sysenv.app_path("DuckDuckGo.exe") or sysenv.start_menu_internet("DuckDuckGo")
                    or (str(alias) if alias and sysenv.is_file(alias) else None))
        if sysenv.platform == "darwin":
            for root in (Path("/Applications"), sysenv.env.home / "Applications"):
                if (root / "DuckDuckGo.app").exists():
                    return "/usr/bin/open"
        return None

    def build(self, exe, profile, groups, opts):
        warnings = []
        if opts.private:
            warnings.append("DuckDuckGo 無法用命令列開隱私視窗，已忽略「隱私」。")
        if opts.window != "same":
            warnings.append("DuckDuckGo 無法指定新視窗，所有網址會開在同一個視窗。")
        cmds = []
        for g in groups:
            pre = [exe, "-a", "DuckDuckGo"] if exe == "/usr/bin/open" else [exe]
            for chunk in chunk_urls(sum(len(a) + 3 for a in pre), g.urls):
                cmds.append(Command(argv=[*pre, *chunk], urls=chunk, group=g.name))
        return cmds, warnings


# ----------------------------------------------------------------- system default
@register_strategy
class DefaultBrowserLaunch(LaunchStrategy):
    """Python's webbrowser module: whatever the OS default browser is."""
    id, label = "default", "系統預設瀏覽器"
    family = "other"
    supports_profiles = supports_private = supports_background = False
    supports_new_window = True     # first URL asks for a new window; browsers may ignore it
    notes = ("交給作業系統的預設瀏覽器，無法選設定檔或隱私模式；是否開新視窗由瀏覽器決定。",)

    def find_exe(self, sysenv, profile):
        return "webbrowser"

    def build(self, exe, profile, groups, opts):
        warnings = []
        if opts.private:
            warnings.append("系統預設瀏覽器無法指定隱私模式，已忽略「隱私」。")
        return [Command(argv=[], urls=g.urls, group=g.name, kind="webbrowser") for g in groups], warnings
