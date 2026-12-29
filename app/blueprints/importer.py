"""/import — upload / paste bookmark exports, or read local browsers directly.

Local browsers go through the strategy registry in ``services/bookmark_sources``
(see docs/IMPORT.md): this blueprint only talks to ``discover_all`` /
``find_profile`` / ``read_profile`` / ``profile_from_path`` and never opens a
path itself, so only files an adapter recognises can ever be read.
"""
from pathlib import Path

from flask import Blueprint, flash, jsonify, redirect, render_template, request, url_for

from ..db import get_db
from ..services import bookmark_sources as bsrc
from ..services.bookmark_import import ImportFormatError, parse_bookmarks
from ..services import history, locations

bp = Blueprint("importer", __name__)

PREVIEW_SAMPLES = 5


@bp.get("/import")
def import_page():
    db = get_db()
    accounts = db.execute(
        "SELECT account, COUNT(*) n FROM bookmarks GROUP BY account ORDER BY account").fetchall()
    total = db.execute("SELECT COUNT(*) FROM bookmarks").fetchone()[0]
    browsers = [{"id": s.id, "label": s.label} for s in bsrc.sources()]
    return render_template("import.html", accounts=accounts, total=total, browsers=browsers)


@bp.post("/import")
def import_submit():
    db = get_db()
    account = (request.form.get("account") or "").strip()
    sources = []
    for f in request.files.getlist("files"):
        if f and f.filename:
            sources.append((f.filename, f.read()))
    raw = (request.form.get("raw") or "").strip()
    if raw:
        sources.append(("貼上內容", raw))
    if not sources:
        flash("請選擇檔案或貼上書籤內容")
        return redirect(url_for("importer.import_page"))

    total_ins = total_loc = total_ex = 0
    for name, content in sources:
        try:
            items = parse_bookmarks(content)
        except ImportFormatError as e:
            flash(f"{name}：{e}")
            continue
        # uploads are partial snapshots: they add locations but never mark anything missing
        c = locations.import_items(db, items, account, source_key=locations.upload_key(account, name))
        total_ins += c["inserted"]
        total_loc += c["new_locations"]
        total_ex += c["existing"]
        flash(f"{name}：解析 {len(items)} 筆，新增書籤 {c['inserted']} 筆，"
              f"新增位置 {c['new_locations']} 處，已存在 {c['existing']} 筆")
    if len(sources) > 1:
        flash(f"合計新增書籤 {total_ins} 筆，新增位置 {total_loc} 處，已存在 {total_ex} 筆"
              f"（帳號：{account or '(未指定)'}）")
    return redirect(url_for("table.index"))


# ----------------------------------------------------------- local browsers
def _env(extra):
    dirs = [d for d in (extra if isinstance(extra, list) else [extra]) if d and str(d).strip()]
    return bsrc.Env.current(extra_dirs=[str(d).strip() for d in dirs])


@bp.get("/api/import/sources")
def api_sources():
    return jsonify({"browsers": bsrc.discover_all(_env(request.args.getlist("extra")))})


def _err(e: Exception) -> str:
    if isinstance(e, KeyError):
        return str(e.args[0]) if e.args else "KeyError"
    if isinstance(e, (bsrc.SourceReadError, bsrc.ImportFormatError, ImportFormatError)):
        return str(e)
    return f"{type(e).__name__}: {e}"


def _resolve_profiles(data, env):
    """[(label, Profile | None, error | None)] for the request, in order."""
    out = []
    if data.get("source"):
        sid, path = str(data.get("source")), str(data.get("path") or "").strip()
        label = f"{sid}: {path}"
        if not path:
            return [(label, None, "請輸入路徑")]
        try:
            prof = bsrc.get_source(sid).profile_from_path(Path(path).expanduser())
        except Exception as e:   # noqa: BLE001 - unknown source / adapter bug must not 500
            return [(label, None, _err(e))]
        if prof is None:
            return [(label, None, "這個路徑不是此瀏覽器的書籤檔或設定檔資料夾")]
        return [(prof.key, prof, None)]
    seen = set()
    for key in data.get("profiles") or []:
        key = str(key)
        if key in seen:
            continue
        seen.add(key)
        try:
            out.append((key, bsrc.find_profile(key, env), None))
        except Exception as e:   # noqa: BLE001
            out.append((key, None, _err(e)))
    return out


COUNT_KEYS = ("parsed", "inserted", "new_locations", "existing", "missing", "reappeared")


@bp.post("/api/import/local")
def api_import_local():
    """Read local browser profiles.  ``mode``: "add" (default, incremental: new
    URLs added, known URLs get a location, locations of this profile that are no
    longer in the browser are marked missing) or "replace" (delete every bookmark
    in one history batch, restorable from /history, then import)."""
    data = request.get_json(silent=True) or {}
    env = _env(data.get("extra") or [])
    targets = _resolve_profiles(data, env)
    if not targets:
        return jsonify({"error": "請至少勾選一個設定檔"}), 400
    mode = data.get("mode") or "add"
    if mode not in ("add", "replace"):
        return jsonify({"error": f"未知的匯入模式 {mode}"}), 400
    preview = bool(data.get("preview"))
    auto = (data.get("account_mode") or "auto") != "fixed"
    fixed_account = (data.get("account") or "").strip()

    results = []
    for key, prof, err in targets:
        res = {"key": key, "name": prof.name if prof else key,
               "source": prof.source_id if prof else "", "account": None, "error": err,
               **{k: 0 for k in COUNT_KEYS}, "skipped": 0}
        if prof is not None:
            res["account"] = (prof.account_hint or prof.name) if auto else fixed_account
            try:
                records = bsrc.read_profile(prof)
                res["parsed"] = len(records)
                res["_items"] = [dict(r.to_item(), root=r.root) for r in records]
                res["_key"] = prof.key
                if preview:
                    res["samples"] = [r.title for r in records[:PREVIEW_SAMPLES]]
                    res["folders"] = len({r.folder for r in records})
            except Exception as e:   # noqa: BLE001 - one profile never aborts the others
                res["error"] = _err(e)
        results.append(res)

    out = {"preview": preview, "mode": mode, "table_url": url_for("table.index")}
    if preview:
        out["current_bookmarks"] = get_db().execute("SELECT COUNT(*) FROM bookmarks").fetchone()[0]
    elif mode == "replace":
        bad = [r for r in results if r["error"]]
        if bad:
            return jsonify({"error": "有設定檔讀取失敗，為了安全沒有做任何變更："
                                     + "；".join(f"{r['name']}：{r['error']}" for r in bad),
                            "results": _public(results)}), 400
        db = get_db()
        names = "、".join(r["name"] for r in results)
        try:
            with history.batch(db, "import", f"用瀏覽器設定檔取代全部資料：{names}",
                               note="還原整批即可回到取代前的書籤與標籤") as bid:
                out["deleted"] = history.delete_all_bookmarks(db)
                for res in results:
                    _import_one(db, res, log_new=True)
            db.commit()
        except Exception as e:   # noqa: BLE001
            db.rollback()
            return jsonify({"error": f"取代失敗，沒有做任何變更：{_err(e)}"}), 500
        out["batch_id"] = bid
    else:
        db = get_db()
        for res in results:
            if res["error"] is None:
                try:
                    _import_one(db, res)
                    db.commit()
                except Exception as e:   # noqa: BLE001
                    db.rollback()
                    res["error"] = _err(e)
    totals = {k: 0 for k in COUNT_KEYS + ("skipped",)}
    for res in results:
        for k in totals:
            totals[k] += res[k]
    out["results"] = _public(results)
    out["totals"] = totals
    return jsonify(out)


def _import_one(db, res, *, log_new=False):
    """A whole profile was read: incremental import with missing-marking."""
    c = locations.import_items(db, res["_items"], res["account"], source_key=res["_key"],
                               full_scan=True, log_new=log_new, commit=False)
    res.update(c)
    res["skipped"] = c["existing"]      # old name, kept for API compatibility


def _public(results):
    return [{k: v for k, v in r.items() if not k.startswith("_")} for r in results]


@bp.post("/import/clear")
def clear_all():
    db = get_db()
    n = db.execute("SELECT COUNT(*) FROM bookmarks").fetchone()[0]
    with history.batch(db, "delete", "清空所有資料"):
        history.delete_all_bookmarks(db)
    db.commit()
    flash(f"已清空所有資料（刪除 {n} 筆書籤與其標籤）")
    return redirect(url_for("importer.import_page"))
