"""/export — 匯出 (table / summary / tag tree / backup / LLM), 回匯 (re-import) and
write-back to a browser profile (/api/export/browser/...)."""
from __future__ import annotations

import copy
import json
import re
import secrets
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode

from flask import (Blueprint, Response, current_app, flash, jsonify, redirect,
                   render_template, request, url_for)

from ..db import get_db
from ..schema_store import SchemaError, load_schema, save_schema, validate_schema
from ..services import clustering, history
from ..services import bookmark_sources as bsrc
from ..services import browser_writeback as wb
from ..services import export_io as xio
from ..services import writeback_guide as guide
from .table import EMPTY_ACCOUNT, UNTAGGED, parse_params

bp = Blueprint("exporter", __name__)

FILTER_KEYS = ("q", "account", "folder", "sort", "dir")
TOKEN_RE = re.compile(r"^[0-9a-f]{32}$")
UPLOAD_TTL = 24 * 3600
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


# ------------------------------------------------------------------ helpers
def _filter_args(args, schema) -> dict:
    """The table filter params present in ``args`` (for hidden fields / links)."""
    keys = list(FILTER_KEYS) + [f"f_{d['key']}" for d in schema.get("dimensions", [])]
    return {k: args.get(k) for k in keys if args.get(k)}


def _records(args, schema):
    return xio.fetch_records(get_db(), parse_params(args, schema))


def _stamp():
    return datetime.now().strftime("%Y%m%d-%H%M")


def _download(body, filename, mimetype):
    if isinstance(body, str):
        body = body.encode("utf-8")
    return Response(body, mimetype=mimetype,
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


def _no_xlsx():
    flash("伺服器未安裝 openpyxl，無法產生 XLSX；請改用 CSV，或執行 pip install openpyxl。")
    return redirect(url_for("exporter.export_page", **_filter_args(request.args, load_schema())))


def _cross(args, schema):
    keys = [d["key"] for d in schema.get("dimensions", [])]
    cx = args.get("cx") if args.get("cx") in keys else (keys[0] if keys else None)
    cy = args.get("cy") if args.get("cy") in keys else (keys[1] if len(keys) > 1 else None)
    return cx, cy


def _depth(args):
    try:
        return max(1, min(int(args.get("depth", 1)), 5))
    except ValueError:
        return 1


def _upload_dir() -> Path:
    d = current_app.config.get("UPLOAD_DIR") or (Path(current_app.config["DATABASE"]).parent
                                                 / "uploads")
    d = Path(d)
    d.mkdir(parents=True, exist_ok=True)
    return d


def _cleanup(d: Path):
    cutoff = time.time() - UPLOAD_TTL
    for f in d.glob("reimport_*"):
        try:
            if f.stat().st_mtime < cutoff:
                f.unlink()
        except OSError:
            pass


def _save_upload(raw: bytes, meta: dict) -> str:
    d = _upload_dir()
    _cleanup(d)
    token = secrets.token_hex(16)
    (d / f"reimport_{token}.bin").write_bytes(raw)
    (d / f"reimport_{token}.json").write_text(json.dumps(meta, ensure_ascii=False),
                                              encoding="utf-8")
    return token


def _load_upload(token: str):
    if not token or not TOKEN_RE.match(token):
        return None, None
    d = _upload_dir()
    b, m = d / f"reimport_{token}.bin", d / f"reimport_{token}.json"
    if not b.exists() or not m.exists():
        return None, None
    return b.read_bytes(), json.loads(m.read_text(encoding="utf-8"))


def _drop_upload(token: str):
    if token and TOKEN_RE.match(token):
        for ext in ("bin", "json"):
            try:
                (_upload_dir() / f"reimport_{token}.{ext}").unlink()
            except OSError:
                pass


def _reimport_opts(form) -> dict:
    return {"policy": form.get("policy", "keep_manual"),
            "source": form.get("source", "manual"),
            "create_new": form.get("create_new") == "1",
            "clear_empty": form.get("clear_empty") == "1",
            "restore_mode": "replace" if form.get("restore_mode") == "replace" else "merge",
            "restore_schema": form.get("restore_schema") == "1"}


def _schema_compare(current, backup_schema):
    cur = {d["key"]: d for d in current.get("dimensions", [])}
    new = {d["key"]: d for d in (backup_schema or {}).get("dimensions", [])}
    return {"added": [k for k in new if k not in cur],
            "removed": [k for k in cur if k not in new],
            "changed": [k for k in new if k in cur and new[k] != cur[k]],
            "same": json.dumps(current, sort_keys=True) == json.dumps(backup_schema or {},
                                                                       sort_keys=True)}


def _process(raw, meta, apply=False, confirm_schema=False):
    """Run the (dry-run or real) re-import.  Returns a result dict for the template."""
    db = get_db()
    current = load_schema()
    parsed = xio.parse_upload(meta.get("filename", ""), raw)
    opts = dict(meta["opts"], filename=meta.get("filename") or "")
    res = {"kind": parsed["kind"], "format": parsed["format"], "filename": meta.get("filename"),
           "opts": opts}
    if parsed["kind"] == "table":
        records, info = xio.rows_to_records(parsed["rows"], current)
        if not info["dims"] and not opts.get("create_new"):
            res["warning"] = "沒有辨識到任何分類欄位（請確認欄位名稱為 key、「問句 [key]」或問句全文）。"
        res["plan"] = xio.run_reimport(db, current, records, opts, apply=apply, info=info)
        return res

    backup = parsed["backup"]
    res["backup"] = {"exported_at": backup.get("exported_at"),
                     "bookmarks": len(backup["bookmarks"]),
                     "tags": sum(len(b.get("tags") or {}) for b in backup["bookmarks"]),
                     "has_schema": isinstance(backup.get("schema"), dict),
                     "schema_cmp": _schema_compare(current, backup.get("schema")),
                     "current_bookmarks": db.execute("SELECT COUNT(*) FROM bookmarks").fetchone()[0]}
    use_schema = current
    new_schema = None
    if opts.get("restore_schema") and isinstance(backup.get("schema"), dict):
        new_schema = validate_schema(copy.deepcopy(backup["schema"]))
        use_schema = new_schema
    if apply and new_schema is not None and not confirm_schema:
        raise xio.ReimportError("要還原標籤定義，請勾選「確認以備份覆蓋標籤定義」。")
    if opts.get("restore_mode") == "replace":
        if apply:
            res["restored"] = xio.restore_backup_replace(db, backup, commit=False)
        res["plan"] = None
    else:
        records = xio.backup_to_records(backup)
        res["plan"] = xio.run_reimport(db, use_schema, records, opts, apply=apply,
                                       commit=False)
    if apply:
        try:
            if new_schema is not None:
                saved = save_schema(new_schema)
                history.log_schema(db, current, saved)
            db.commit()
        except Exception:
            db.rollback()
            raise
        res["schema_restored"] = new_schema is not None
    return res


def _page_context(args):
    db = get_db()
    schema = load_schema()
    fargs = _filter_args(args, schema)
    records = _records(args, schema)
    cx, cy = _cross(args, schema)
    depth = _depth(args)
    accounts = [r[0] for r in db.execute(
        "SELECT DISTINCT account FROM bookmarks ORDER BY account").fetchall()]
    folders = [r[0] for r in db.execute(
        "SELECT DISTINCT folder FROM bookmarks WHERE folder <> '' ORDER BY folder").fetchall()]
    grand_total = db.execute("SELECT COUNT(*) FROM bookmarks").fetchone()[0]
    return dict(
        schema=schema, fargs=fargs, filter_qs=urlencode(fargs), count=len(records),
        grand_total=grand_total, accounts=accounts, folders=folders,
        UNTAGGED=UNTAGGED, EMPTY_ACCOUNT=EMPTY_ACCOUNT, has_xlsx=xio.HAS_XLSX,
        summary=xio.summary_tables(records, schema, cross=(cx, cy), folder_depth=depth),
        cx=cx, cy=cy, depth=depth, policies=xio.POLICIES,
        prompt_jsonl=xio.llm_prompt(schema, "jsonl"),
        cluster_all_url=url_for("clusters.clusters_export_html"),
        wb_dims=[{"key": d["key"], "question": d["question"],
                  "categories": [c["name"] for c in d.get("categories", [])]}
                 for d in schema.get("dimensions", [])],
    )


# ------------------------------------------------------------------- pages
@bp.get("/export")
def export_page():
    return render_template("export.html", **_page_context(request.args))


@bp.get("/export/table.<fmt>")
def export_table(fmt):
    schema = load_schema()
    style = "question" if request.args.get("header") == "question" else "key"
    meta = request.args.get("meta") == "1"
    summ = request.args.get("summary") == "1"
    records = _records(request.args, schema)
    name = f"bookmarks_{_stamp()}"
    if fmt == "csv":
        headers, rows = xio.table_rows(records, schema, style, meta, summ)
        return _download(xio.to_csv(headers, rows), f"{name}.csv", "text/csv; charset=utf-8")
    if fmt == "xlsx":
        if not xio.HAS_XLSX:
            return _no_xlsx()
        headers, rows = xio.table_rows(records, schema, style, meta, summ)
        return _download(xio.table_xlsx(headers, rows, schema, style), f"{name}.xlsx", XLSX_MIME)
    if fmt == "json":
        headers, rows = xio.table_rows(records, schema, style, meta, summ, as_lists=True)
        body = json.dumps(xio.table_json(headers, rows, schema), ensure_ascii=False, indent=1)
        return _download(body, f"{name}.json", "application/json")
    return Response("不支援的格式", status=404)


@bp.get("/export/summary.<fmt>")
def export_summary(fmt):
    schema = load_schema()
    records = _records(request.args, schema)
    tables = xio.summary_tables(records, schema, cross=_cross(request.args, schema),
                                folder_depth=_depth(request.args))
    name = f"bookmark_summary_{_stamp()}"
    if fmt == "csv":
        return _download(xio.multi_csv(tables), f"{name}.csv", "text/csv; charset=utf-8")
    if fmt == "xlsx":
        if not xio.HAS_XLSX:
            return _no_xlsx()
        sheets = [(t["name"], t["headers"], t["rows"]) for t in tables]
        return _download(xio.to_xlsx(sheets), f"{name}.xlsx", XLSX_MIME)
    return Response("不支援的格式", status=404)


@bp.get("/export/tagtree.html")
def export_tagtree():
    schema = load_schema()
    records = _records(request.args, schema)
    keys = [k for k in request.args.getlist("tree_dim") if k]
    seen, dims = set(), []
    for k in keys:           # keep order, drop duplicates / "(不使用)"
        if k not in seen:
            seen.add(k)
            dims.append(k)
    nodes = xio.tag_tree(records, schema, dims, keep_folder=request.args.get("keep_folder") == "1",
                         multi_mode="all" if request.args.get("multi") == "all" else "first")
    root = (request.args.get("root") or "").strip()
    if request.args.get("flat") == "1":
        root = None
    elif not root:
        root = f"依標籤整理 {datetime.now():%Y-%m-%d}"
    return _download(xio.netscape_html(nodes, root_name=root),
                     f"bookmarks_by_tags_{datetime.now():%Y%m%d}.html", "text/html")


@bp.get("/export/backup.json")
def export_backup():
    data = xio.make_backup(get_db(), load_schema())
    return _download(json.dumps(data, ensure_ascii=False, indent=1),
                     f"tidymarks_backup_{_stamp()}.json", "application/json")


@bp.get("/export/llm.<fmt>")
def export_llm(fmt):
    schema = load_schema()
    records = _records(request.args, schema)
    if request.args.get("only_missing") == "1":
        keys = [d["key"] for d in schema.get("dimensions", [])]
        records = [r for r in records if any(k not in r["tags"] for k in keys)]
    headers, rows = xio.llm_rows(records, schema)
    name = f"bookmarks_to_classify_{_stamp()}"
    if fmt == "jsonl":
        return _download(xio.llm_jsonl(headers, rows), f"{name}.jsonl", "application/x-ndjson")
    if fmt == "csv":
        return _download(xio.to_csv(headers, rows), f"{name}.csv", "text/csv; charset=utf-8")
    return Response("不支援的格式", status=404)


@bp.get("/export/llm_prompt.txt")
def export_llm_prompt():
    fmt = "csv" if request.args.get("fmt") == "csv" else "jsonl"
    return _download(xio.llm_prompt(load_schema(), fmt), "classify_prompt.txt",
                     "text/plain; charset=utf-8")


# ---------------------------------------------------------------- re-import
@bp.post("/export/reimport")
def reimport_preview():
    f = request.files.get("file")
    raw = f.read() if f else b""
    if not raw:
        flash("請選擇要回匯的檔案。")
        return redirect(url_for("exporter.export_page") + "#reimport")
    meta = {"filename": f.filename or "", "opts": _reimport_opts(request.form),
            "uploaded_at": datetime.now().isoformat(timespec="seconds")}
    try:
        result = _process(raw, meta, apply=False)
    except (xio.ReimportError, SchemaError, ValueError) as e:
        flash(f"無法讀取檔案：{e}")
        return redirect(url_for("exporter.export_page") + "#reimport")
    token = _save_upload(raw, meta)
    ctx = _page_context(request.args)
    return render_template("export.html", preview=result, token=token, **ctx)


@bp.post("/export/reimport/confirm")
def reimport_confirm():
    token = request.form.get("token", "")
    raw, meta = _load_upload(token)
    if raw is None:
        flash("找不到暫存的上傳檔（可能已過期或已匯入），請重新上傳。")
        return redirect(url_for("exporter.export_page") + "#reimport")
    try:
        with history.batch(get_db(), "reimport", f"回匯：{meta.get('filename') or '檔案'}"):
            result = _process(raw, meta, apply=True,
                              confirm_schema=request.form.get("confirm_schema") == "1")
        get_db().commit()
    except (xio.ReimportError, SchemaError, ValueError) as e:
        flash(f"匯入失敗，未做任何變更：{e}")
        ctx = _page_context(request.args)
        try:
            preview = _process(raw, meta, apply=False)
        except Exception:  # pragma: no cover - same file parsed fine before
            return redirect(url_for("exporter.export_page") + "#reimport")
        return render_template("export.html", preview=preview, token=token, **ctx)
    _drop_upload(token)
    clustering.clear_cache()
    ctx = _page_context(request.args)
    return render_template("export.html", applied=result, **ctx)


# ------------------------------------------------------ write back to a browser
# See docs/EXPORT.md and services/browser_writeback.py.


def _wb_backup_root() -> Path:
    d = current_app.config.get("BROWSER_BACKUP_DIR") or (
        Path(current_app.config["DATABASE"]).parent / "browser_backups")
    return Path(d)


def _wb_env(extra):
    dirs = [d for d in (extra if isinstance(extra, list) else [extra]) if d and str(d).strip()]
    return bsrc.Env.current(extra_dirs=[str(d).strip() for d in dirs])


def _wb_params(data: dict) -> dict:
    """Normalised write-back request (also what the preview token covers)."""
    schema = load_schema()
    keys = [d["key"] for d in schema.get("dimensions", [])]
    filt = data.get("filter") if isinstance(data.get("filter"), dict) else {}
    vals = data.get("tag_values") if isinstance(data.get("tag_values"), list) else []
    return {
        "profile": str(data.get("profile") or ""),
        "mode": data.get("mode") if data.get("mode") in wb.MODES else "merge",
        "layout": data.get("layout") if data.get("layout") in wb.LAYOUTS else "folders",
        "dims": [k for k in (data.get("dims") or []) if k in keys],
        "keep_folder": bool(data.get("keep_folder")),
        "multi": "all" if data.get("multi") == "all" else "first",
        "top_folder": " ".join(str(data.get("top_folder") or "").split())[:100],
        "target_root": data.get("target_root") if data.get("target_root") in wb.ROOT_KINDS
        else wb.ROOT_OTHER,
        "scope": data.get("scope") if data.get("scope") in ("all", "filter", "tags") else "all",
        "filter": {str(k): str(v) for k, v in filt.items() if v not in (None, "")},
        "tag_dim": data.get("tag_dim") if data.get("tag_dim") in keys else "",
        "tag_values": [str(v) for v in vals if str(v)],
        "store": "account" if data.get("store") == "account" else "local",
        "dedupe": data.get("dedupe", True) is not False,
        "prune_empty": data.get("prune_empty", True) is not False,
        "only_new": data.get("only_new", True) is not False,
        "extra": [str(x) for x in (data.get("extra") or []) if str(x).strip()],
    }


def _wb_records(p: dict, schema) -> list[dict]:
    from werkzeug.datastructures import MultiDict
    if p["scope"] == "filter":
        return _records(MultiDict(p["filter"]), schema)
    records = _records(MultiDict(), schema)
    if p["scope"] == "tags":
        if not p["tag_dim"] or not p["tag_values"]:
            raise wb.WritebackError("請選擇要寫回的標籤值。")
        want = set(p["tag_values"])

        def hit(r):
            t = r["tags"].get(p["tag_dim"])
            vals = t["values"] if t and t.get("values") else []
            return bool(want & set(vals)) or (UNTAGGED in want and not vals)
        records = [r for r in records if hit(r)]
    return records


def _wb_root_kinds(records) -> dict:
    """bookmark id -> root kind of its primary location (when bookmark_locations exists)."""
    try:
        from ..services import locations as locsvc
    except ImportError:
        return {}
    try:
        locs = locsvc.locations_for(get_db(), [r["id"] for r in records])
    except Exception:   # noqa: BLE001 - table not migrated yet etc.: guess from names
        return {}
    out = {}
    for r in records:
        rows = locs.get(r["id"]) or []
        main = next((x for x in rows if (x.get("folder") or "") == (r.get("folder") or "")),
                    rows[0] if rows else None)
        if main and main.get("root"):
            out[r["id"]] = main["root"]
    return out


def _wb_prepare(data):
    p = _wb_params(data)
    if not p["profile"]:
        raise wb.WritebackError("請先選擇要寫回的瀏覽器設定檔。")
    try:
        profile = bsrc.find_profile(p["profile"], _wb_env(p["extra"]))
    except KeyError as e:
        raise wb.WritebackError(str(e.args[0]) if e.args else "找不到設定檔") from None
    schema = load_schema()
    records = _wb_records(p, schema)
    if not records:
        raise wb.WritebackError("沒有符合條件的書籤。")
    tree = wb.build_desired(records, layout=p["layout"], schema=schema, dims=p["dims"],
                            keep_folder=p["keep_folder"], multi=p["multi"],
                            top_folder=p["top_folder"], target_root=p["target_root"],
                            root_kinds=_wb_root_kinds(records))
    strategy = wb.strategy_for(profile)
    return p, profile, strategy, tree, len(records)


def _wb_error(e, status=400):
    return jsonify({"error": str(e)}), status


def _wb_preview_payload(p, profile, strategy, tree, n):
    res = strategy.preview(profile, tree, p["mode"], p)
    tok_params = {k: v for k, v in p.items() if k != "extra"}
    res.update({"profile": profile.to_json(), "selected": n, "mode": p["mode"],
                "friendly": guide.friendly_name(profile), "sync": guide.sync_state(profile),
                "steps": strategy.steps(p["mode"], profile), "direct": strategy.direct,
                "token": wb.plan_token(tok_params, strategy.signature(profile, p),
                                       res.get("stats", {}))})
    return res


@bp.get("/api/export/browser/targets")
def api_wb_targets():
    root = _wb_backup_root()
    out = []
    running: dict = {}
    for b in bsrc.discover_all(_wb_env(request.args.getlist("extra"))):
        for prof in b["profiles"]:
            try:
                profile = bsrc.find_profile(prof["key"], _wb_env(request.args.getlist("extra")))
            except KeyError:
                continue
            st = wb.strategy_for(profile)
            backups = [x for x in wb.list_backups(root, profile) if x.get("kind") == "writeback"]
            if profile.source_id not in running:
                running[profile.source_id] = wb.is_browser_running(profile.source_id)
            prof.update({"browser": b["label"], "family": b["family"], "direct": st.direct,
                         "stores": st.stores(profile) if st.direct else [],
                         "last_backup": backups[0] if backups else None,
                         "friendly": guide.friendly_name(profile),
                         "browser_short": guide.short_label(profile.source_id),
                         "sync": guide.sync_state(profile),
                         "running": running[profile.source_id]})
            out.append(prof)
    return jsonify({"profiles": out})


@bp.post("/api/export/browser/preview")
def api_wb_preview():
    try:
        p, profile, strategy, tree, n = _wb_prepare(request.get_json(silent=True) or {})
        return jsonify(_wb_preview_payload(p, profile, strategy, tree, n))
    except wb.WritebackError as e:
        return _wb_error(e)


@bp.post("/api/export/browser/check")
def api_wb_check():
    """The wizard's 準備 checklist for {profile, mode}; called again by 「幫我檢查」."""
    data = request.get_json(silent=True) or {}
    try:
        profile = bsrc.find_profile(str(data.get("profile") or ""), _wb_env(data.get("extra") or []))
    except KeyError as e:
        return _wb_error(e.args[0] if e.args else "找不到設定檔", 404)
    mode = data.get("mode") if data.get("mode") in wb.MODES else "merge"
    res = guide.checklist(profile, mode)
    res.update({"profile": profile.to_json(), "mode": mode,
                "friendly": guide.friendly_name(profile)})
    return jsonify(res)


@bp.post("/api/export/browser/apply")
def api_wb_apply():
    data = request.get_json(silent=True) or {}
    try:
        p, profile, strategy, tree, n = _wb_prepare(data)
        if not strategy.direct:
            raise wb.WritebackError("這個瀏覽器不能直接寫入，請下載檔案後依步驟匯入。")
        fresh = _wb_preview_payload(p, profile, strategy, tree, n)
        if not data.get("token") or data.get("token") != fresh["token"]:
            return jsonify({"error": "書籤或選項在預覽之後變了，請重新預覽再寫入。",
                            "preview": fresh}), 409
        res = strategy.apply(profile, tree, p["mode"], p, _wb_backup_root())
    except wb.BrowserRunning as e:
        return _wb_error(e, 409)
    except wb.WritebackError as e:
        return _wb_error(e)
    res["profile"] = profile.to_json()
    return jsonify(res)


@bp.post("/api/export/browser/file")
def api_wb_file():
    try:
        p, profile, strategy, tree, _n = _wb_prepare(request.get_json(silent=True) or {})
        files = wb.files_for(strategy, profile, tree, p["mode"], p)
    except wb.WritebackError as e:
        return _wb_error(e)
    f = files[0]
    return _download(f["body"], f["name"], f["mime"])


@bp.get("/api/export/browser/backups")
def api_wb_backups():
    try:
        profile = bsrc.find_profile(request.args.get("profile", ""),
                                    _wb_env(request.args.getlist("extra")))
    except KeyError as e:
        return _wb_error(e.args[0] if e.args else "找不到設定檔", 404)
    return jsonify({"backups": wb.list_backups(_wb_backup_root(), profile)})


@bp.post("/api/export/browser/restore")
def api_wb_restore():
    data = request.get_json(silent=True) or {}
    try:
        profile = bsrc.find_profile(str(data.get("profile") or ""), _wb_env(data.get("extra") or []))
    except KeyError as e:
        return _wb_error(e.args[0] if e.args else "找不到設定檔", 404)
    strategy = wb.strategy_for(profile)
    if not hasattr(strategy, "restore"):
        return _wb_error("這個瀏覽器沒有由本程式寫入過，沒有可還原的備份。")
    backups = [b for b in wb.list_backups(_wb_backup_root(), profile)
               if b.get("kind") == "writeback"]
    if data.get("backup"):
        backups = [b for b in backups if b["id"] == data["backup"]]
    if not backups:
        return _wb_error("找不到寫回前的備份。", 404)
    try:
        res = strategy.restore(profile, backups[0], _wb_backup_root())
    except wb.BrowserRunning as e:
        return _wb_error(e, 409)
    except (wb.WritebackError, OSError) as e:
        return _wb_error(e)
    res["backup"] = backups[0]
    return jsonify(res)
