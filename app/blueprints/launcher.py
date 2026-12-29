"""/api/launch — open bookmarks in a chosen browser / profile / mode (docs/LAUNCHER.md).

Local-only, JSON-only (a cross-site <form> cannot send application/json without a CORS
preflight, which Flask does not answer), and every URL goes through the launcher's scheme
filter before it reaches an argv list. ``dry_run`` returns the exact commands without
running anything.
"""
from __future__ import annotations

from flask import Blueprint, current_app, jsonify, request

from ..db import get_db
from ..services import launcher as L
from ..services.bookmark_sources import Env
from ..services.launcher import winapi

bp = Blueprint("launcher", __name__)

LOCAL_ADDRS = {"127.0.0.1", "::1", "localhost"}


def _sysenv(extra) -> L.SysEnv:
    dirs = [str(d).strip() for d in (extra if isinstance(extra, list) else [extra])
            if d and str(d).strip()]
    return L.SysEnv.current(Env.current(extra_dirs=dirs))


def _local_only():
    if (request.remote_addr or "") not in LOCAL_ADDRS:
        return jsonify({"error": "只接受本機請求"}), 403
    return None


@bp.get("/api/launch/targets")
def api_targets():
    deny = _local_only()
    if deny:
        return deny
    return jsonify({"targets": L.targets(_sysenv(request.args.getlist("extra"))),
                    "confirm_over": L.CONFIRM_OVER, "max_urls": L.MAX_URLS,
                    "pyvda": winapi.pyvda_available()})


def _ids(values) -> list[int]:
    out = []
    for v in values or []:
        try:
            out.append(int(v))
        except (TypeError, ValueError):
            continue
    return out


def _load_items(ids: list[int], group_by: str) -> list[dict]:
    """Bookmarks by id, in the requested order (unknown ids are ignored)."""
    if not ids:
        return []
    db = get_db()
    rows = {}
    for i in range(0, len(ids), 500):
        part = ids[i:i + 500]
        q = ",".join("?" * len(part))
        for r in db.execute(f"SELECT id, url, title, folder, account FROM bookmarks WHERE id IN ({q})",
                            part):
            rows[r["id"]] = dict(r)
    if group_by.startswith("tag:") and rows:
        from ..services.vectorize import parse_values
        dim = group_by[4:]
        keys = list(rows)
        for i in range(0, len(keys), 500):
            part = keys[i:i + 500]
            q = ",".join("?" * len(part))
            for r in db.execute(f"SELECT bookmark_id, value FROM tags WHERE dim_key = ? "
                                f"AND bookmark_id IN ({q})", [dim, *part]):
                vals = parse_values(r["value"])
                if vals:
                    rows[r["bookmark_id"]].setdefault("tags", {})[dim] = vals[0]
    return [rows[i] for i in dict.fromkeys(ids) if i in rows]


def _collect_items(data: dict, group_by: str) -> list[dict]:
    items: list[dict] = []
    for g in data.get("groups") or []:
        if not isinstance(g, dict):
            continue
        name = str(g.get("name") or "").strip() or L.UNGROUPED
        for it in _load_items(_ids(g.get("bookmark_ids")), "folder"):
            it["group"] = name
            items.append(it)
        for u in g.get("urls") or []:
            items.append({"url": u, "group": name})
    items += _load_items(_ids(data.get("bookmark_ids")), group_by)
    items += [{"url": u} for u in data.get("urls") or []]
    return items


@bp.post("/api/launch")
def api_launch():
    deny = _local_only()
    if deny:
        return deny
    if not request.is_json:
        return jsonify({"error": "請用 JSON 送出"}), 415
    data = request.get_json(silent=True) or {}
    dry = bool(data.get("dry_run"))
    group_by = str(data.get("group_by") or "folder")
    try:
        opts = L.Options.from_json(data.get("options"))
        sysenv = _sysenv(data.get("extra") or [])
        items = _collect_items(data, group_by)
        if not items:
            return jsonify({"error": "沒有要開啟的書籤"}), 400
        p = L.plan(str(data.get("target") or ""), items, opts, group_by=group_by, sysenv=sysenv)
    except L.LaunchError as e:
        return jsonify({"error": str(e)}), 400

    out = L.plan_json(p, sysenv.platform)
    n = p["url_count"]
    if n > L.MAX_URLS:
        return jsonify({**out, "error": f"一次最多開 {L.MAX_URLS} 個網址（這次 {n} 個）"}), 400
    if dry:
        return jsonify({**out, "dry_run": True, "launched": 0})
    if n == 0:
        return jsonify({**out, "error": "沒有可開啟的網址（只支援 http / https / ftp / file）"}), 400
    if n > L.CONFIRM_OVER and not data.get("confirm"):
        return jsonify({**out, "need_confirm": True,
                        "error": f"要開 {n} 個分頁，請確認"}), 409

    popen = current_app.config.get("LAUNCH_POPEN")
    open_url = current_app.config.get("LAUNCH_OPEN_URL")
    follow = current_app.config.get("LAUNCH_FOLLOW_UP", winapi.follow_up_async)
    if current_app.testing and (popen is None or open_url is None):
        return jsonify({"error": "測試模式不會真的開瀏覽器（請注入 LAUNCH_POPEN / LAUNCH_OPEN_URL）"}), 500

    strat = p["strategy"]
    handle = (strat.window_class and strat.family != "other"
              and (opts.focus == "background" or opts.desktop == "current"))
    before = winapi.browser_windows(strat.window_class, p["exe"]) if handle else set()
    prev_fg = winapi.foreground_window() if handle else 0
    kw = {"popen": popen} if popen else {}
    if open_url:
        kw["open_url"] = open_url
    res = L.execute(p["commands"], opts, **kw)
    if handle and res.launched and opts.new_window and follow:
        follow(strat.window_class, p["exe"], before, prev_fg,
               background=opts.focus == "background" and strat.supports_background,
               pin_desktop=opts.desktop == "current", expect=len(p["groups"]))
    status = 200 if not res.errors or res.launched else 500
    return jsonify({**out, "dry_run": False, "launched": res.launched,
                    "errors": res.errors}), status
