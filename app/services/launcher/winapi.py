"""Windows-only window handling after a launch (ctypes only; no pywin32).

Why this exists: a Chromium/Firefox browser that is already running ignores how *our*
child process was started (STARTUPINFO.wShowWindow) - the child just hands the URLs to
the running browser and exits, and the running browser creates and activates the window.
So "open in background" is done afterwards: find top-level windows of the browser's
class + executable that did not exist before the launch and minimise them WITHOUT
activating (SW_SHOWMINNOACTIVE), then give the focus back to the window that had it.

Virtual desktops: Windows has no public API to move windows between desktops. A new
top-level window is created on the current desktop, so the launcher simply always opens
NEW windows when "current desktop" is chosen. If the optional ``pyvda`` package is
installed, new windows are additionally pinned to the current desktop (belt and braces).

Everything here is best effort: every failure is swallowed and reported as False.
"""
from __future__ import annotations

import sys
import threading
import time

IS_WIN = sys.platform.startswith("win")
SW_SHOWMINNOACTIVE = 7


def _api():
    import ctypes
    from ctypes import wintypes
    u32, k32 = ctypes.WinDLL("user32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
    u32.EnumWindows.argtypes = [ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM),
                                wintypes.LPARAM]
    u32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    u32.IsWindowVisible.argtypes = [wintypes.HWND]
    u32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
    u32.GetWindow.restype = wintypes.HWND
    u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    u32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    u32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    u32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    u32.GetForegroundWindow.restype = wintypes.HWND
    u32.SetForegroundWindow.argtypes = [wintypes.HWND]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                               ctypes.POINTER(wintypes.DWORD)]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    return ctypes, wintypes, u32, k32


def _exe_of(ctypes, wintypes, k32, pid: int, cache: dict) -> str:
    if pid in cache:
        return cache[pid]
    path = ""
    h = k32.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
    if h:
        try:
            buf = ctypes.create_unicode_buffer(1024)
            n = wintypes.DWORD(1024)
            if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
                path = buf.value
        finally:
            k32.CloseHandle(h)
    cache[pid] = path.lower()
    return cache[pid]


def browser_windows(window_class: str, exe: str) -> set[int]:
    """Visible, unowned top-level windows of ``window_class`` belonging to ``exe``."""
    if not IS_WIN or not window_class:
        return set()
    try:
        ctypes, wintypes, u32, k32 = _api()
    except Exception:
        return set()
    want = (exe or "").lower().replace("/", "\\")
    want_name = want.rsplit("\\", 1)[-1]
    out: set[int] = set()
    cache: dict = {}

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, _):
        try:
            if not u32.IsWindowVisible(hwnd) or u32.GetWindow(hwnd, 4):   # GW_OWNER
                return True
            # real browser windows have a title and are not tool windows (popups, hover cards)
            if not u32.GetWindowTextLengthW(hwnd) or (u32.GetWindowLongW(hwnd, -20) & 0x80):
                return True
            buf = ctypes.create_unicode_buffer(256)
            u32.GetClassNameW(hwnd, buf, 256)
            if buf.value != window_class:
                return True
            pid = wintypes.DWORD()
            u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            path = _exe_of(ctypes, wintypes, k32, pid.value, cache)
            # same exe file name (full path may differ: launcher stub vs. real binary);
            # unreadable process (elevated) -> keep, the before/after diff still applies
            if not path or path == want or path.rsplit("\\", 1)[-1] == want_name:
                out.add(int(hwnd))
        except Exception:
            pass
        return True

    try:
        u32.EnumWindows(cb, 0)
    except Exception:
        return set()
    return out


def foreground_window() -> int:
    if not IS_WIN:
        return 0
    try:
        return int(_api()[2].GetForegroundWindow() or 0)
    except Exception:
        return 0


def pyvda_available() -> bool:
    try:
        import pyvda  # noqa: F401  optional, not a dependency
        return True
    except Exception:
        return False


def _to_current_desktop(hwnds) -> None:
    try:
        from pyvda import AppView, VirtualDesktop
        cur = VirtualDesktop.current()
        for h in hwnds:
            try:
                AppView(hwnd=h).move(cur)
            except Exception:
                pass
    except Exception:
        pass


def follow_up(window_class: str, exe: str, before: set[int], prev_fg: int, *,
              background: bool, pin_desktop: bool, expect: int, timeout: float = 6.0,
              poll: float = 0.25) -> dict:
    """Wait for up to ``expect`` new browser windows, then minimise / pin them."""
    result = {"found": 0, "minimized": 0, "pinned": False}
    if not IS_WIN or not window_class:
        return result
    deadline = time.monotonic() + timeout
    handled: set[int] = set()
    try:
        _, _, u32, _ = _api()
    except Exception:
        return result
    while time.monotonic() < deadline:
        new = browser_windows(window_class, exe) - before - handled
        for h in new:
            handled.add(h)
            if background:
                try:
                    u32.ShowWindow(h, SW_SHOWMINNOACTIVE)
                    result["minimized"] += 1
                except Exception:
                    pass
        if new and pin_desktop and pyvda_available():
            _to_current_desktop(new)
            result["pinned"] = True
        if len(handled) >= max(expect, 1):
            break
        time.sleep(poll)
    result["found"] = len(handled)
    if background and prev_fg:
        try:
            if int(u32.GetForegroundWindow() or 0) in handled:
                u32.SetForegroundWindow(prev_fg)
        except Exception:
            pass
    return result


def follow_up_async(*args, **kw) -> threading.Thread:
    t = threading.Thread(target=follow_up, args=args, kwargs=kw, daemon=True,
                         name="launcher-follow-up")
    t.start()
    return t
