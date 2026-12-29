"""Open bookmarks in a chosen browser / profile / mode. See base.py and docs/LAUNCHER.md.

Public surface used by the blueprint:

* :func:`targets` - every browser strategy + the importer's discovered profiles + capabilities
* :func:`resolve_target` - "chrome:Profile 5" -> (strategy, Profile | None, exe); rejects unknown keys
* :func:`make_groups` - bookmarks -> windows (same / separate / group by folder, account, tag ...)
* :func:`plan` - the exact argv lists that would run (``dry_run`` shows these)
* :func:`execute` (base.py) - run them through an injectable ``popen``
"""
from __future__ import annotations

import sys

from ..bookmark_sources import get_source
from ..bookmark_sources.base import Env, Profile
from . import strategies as _strategies  # noqa: F401  (registers every strategy)
from .base import (CONFIRM_OVER, MAX_URLS, Command, ExecResult, Group, LaunchError,  # noqa: F401
                   LaunchStrategy, Options, SysEnv, execute, filter_urls, get_strategy,
                   register_strategy, strategies, url_launchable)

UNGROUPED = "(未分組)"


def _discover(sid: str, env: Env) -> tuple[list[Profile], str | None]:
    try:
        src = get_source(sid)
    except KeyError:
        return [], None
    try:
        return src.discover(env), None
    except Exception as e:   # one broken adapter never hides the others
        return [], f"{type(e).__name__}: {e}"


def targets(sysenv: SysEnv | None = None) -> list[dict]:
    sysenv = sysenv or SysEnv.current()
    out = []
    for s in strategies():
        profiles, err = _discover(s.id, sysenv.env) if s.supports_profiles or s.id == "tor" else ([], None)
        entry = {"id": s.id, "label": s.label, "family": s.family,
                 "capabilities": s.capabilities(), "notes": list(s.notes),
                 "available": False, "exe": None, "profiles": [], "error": err}
        try:
            if s.id == "tor":
                for p in profiles:
                    exe = s.find_exe(sysenv, p)
                    entry["profiles"].append({"key": p.key, "name": p.name, "available": bool(exe)})
                    entry["exe"] = entry["exe"] or exe
                entry["available"] = any(p["available"] for p in entry["profiles"])
            else:
                exe = s.find_exe(sysenv, None)
                entry["exe"], entry["available"] = exe, bool(exe)
                default_name = ("上次使用的設定檔" if s.family == "chromium"
                                else "預設設定檔" if s.supports_profiles else s.label)
                entry["profiles"].append({"key": f"{s.id}:", "name": default_name,
                                          "available": bool(exe)})
                for p in profiles:
                    entry["profiles"].append({"key": p.key, "name": p.name, "available": bool(exe)})
        except Exception as e:   # noqa: BLE001
            entry["error"] = f"{type(e).__name__}: {e}"
        out.append(entry)
    return out


def resolve_target(key: str, sysenv: SysEnv) -> tuple[LaunchStrategy, Profile | None, str]:
    key = str(key or "")
    sid, sep, pid = key.partition(":")
    if not sid or not sep:
        raise LaunchError(f"目標格式錯誤：{key!r}（應為 瀏覽器:設定檔）")
    strat = get_strategy(sid)
    profile = None
    if pid:
        if not (strat.supports_profiles or strat.id == "tor"):
            raise LaunchError(f"{strat.label} 不支援選擇設定檔")
        profiles, _ = _discover(sid, sysenv.env)
        profile = next((p for p in profiles if p.profile_id == pid), None)
        if profile is None:
            raise LaunchError(f"找不到設定檔：{key}")
    exe = strat.find_exe(sysenv, profile)
    if not exe:
        raise LaunchError(f"找不到 {strat.label} 的執行檔（是否已安裝？）")
    return strat, profile, exe


def _group_key(item: dict, group_by: str) -> str:
    if item.get("group"):
        return str(item["group"])
    if group_by == "account":
        return item.get("account") or "(未指定帳號)"
    if group_by.startswith("tag:"):
        return (item.get("tags") or {}).get(group_by[4:]) or "(未標記)"
    return item.get("folder") or "(無資料夾)"


def make_groups(items: list[dict], opts: Options, group_by: str = "folder"
                ) -> tuple[list[Group], list[dict]]:
    """items [{url, title?, folder?, account?, tags?{dim: value}, group?}] -> (groups, skipped)."""
    kept, skipped = filter_urls([it.get("url") for it in items])
    ok = set(kept)
    items = [it for it in items if isinstance(it.get("url"), str) and it["url"].strip() in ok]
    if opts.window == "same":
        groups = [Group("全部", kept)] if kept else []
    elif opts.window == "separate":
        seen, groups = set(), []
        for it in items:
            u = it["url"].strip()
            if u not in seen:
                seen.add(u)
                groups.append(Group(it.get("title") or u, [u]))
    else:
        by: dict[str, list[str]] = {}
        for it in items:
            u = it["url"].strip()
            lst = by.setdefault(_group_key(it, group_by or "folder"), [])
            if u not in lst:
                lst.append(u)
        groups = [Group(k, v) for k, v in by.items()]
    return groups, skipped


def plan(target: str, items: list[dict], opts: Options, *, group_by: str = "folder",
         sysenv: SysEnv | None = None) -> dict:
    sysenv = sysenv or SysEnv.current()
    strat, profile, exe = resolve_target(target, sysenv)
    groups, skipped = make_groups(items, opts, group_by)
    warnings: list[str] = []
    if opts.private and not strat.supports_private:
        if strat.always_private:
            warnings.append(f"{strat.label} 一律是隱私模式。")
        elif strat.id not in ("default", "duckduckgo"):   # those warn in build()
            warnings.append(f"{strat.label} 不支援隱私模式，已忽略。")
    if opts.focus == "background":
        if not strat.supports_background:
            warnings.append(f"{strat.label} 無法控制背景開啟，視窗會正常出現。")
        elif not sysenv.platform.startswith("win"):
            warnings.append("背景開啟目前只在 Windows 上處理（其他系統視窗會正常出現）。")
    commands, w = strat.build(exe, profile, groups, opts) if groups else ([], [])
    warnings += w
    return {"strategy": strat, "profile": profile, "exe": exe, "groups": groups,
            "commands": commands, "warnings": warnings, "skipped": skipped,
            "url_count": sum(len(g.urls) for g in groups)}


def plan_json(p: dict, platform: str = sys.platform) -> dict:
    s = p["strategy"]
    return {"target": {"id": s.id, "label": s.label,
                       "profile": p["profile"].name if p["profile"] else None,
                       "exe": p["exe"], "capabilities": s.capabilities()},
            "commands": [c.to_json(platform) for c in p["commands"]],
            "groups": [{"name": g.name, "urls": len(g.urls)} for g in p["groups"]],
            "warnings": p["warnings"], "skipped": p["skipped"], "url_count": p["url_count"]}
