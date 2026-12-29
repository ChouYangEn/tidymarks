"""Bookmark identity = URL; every place a URL lives is a *location*.

One row in ``bookmarks`` per URL (across all accounts / browser profiles), so
tags are decided once.  Every occurrence (browser profile + folder, or an
uploaded file + folder) is a row in ``bookmark_locations``::

    bookmark_locations(id, bookmark_id, source_key, account, folder, root, title,
                       added_at, first_seen_at, last_seen_at, missing_since)
    UNIQUE(bookmark_id, source_key, folder)

``source_key`` says where the location came from: ``"chrome:Profile 5"``,
``"edge:Default"`` (a local browser profile: ``Profile.key``), ``"upload:<file>"``
(upload / paste) or ``"legacy:<account>"`` (created by the migration from the
old one-row-per-(url, account) schema; claimed by the next import that sees the
same folder + account).

``missing_since`` is set when a *full* re-scan of a local profile no longer
contains the location (deleted / moved in the browser) and cleared again when it
reappears.  Uploads never mark anything missing.

``bookmarks.folder`` / ``bookmarks.account`` stay as the primary (first seen)
location.  Bookmarks inserted by old code paths may have no location rows at
all; every reader here treats the primary columns as an implicit location.

Identity rule (``url_variants``): exact URL after ``strip()``; additionally
``https://host`` and ``https://host/`` (empty path vs. "/") are the same URL.
Other trailing-slash differences (``/a`` vs ``/a/``) are different URLs.

See docs/IMPORT.md.
"""
from __future__ import annotations

import os
import re
import sqlite3
from collections import OrderedDict
from datetime import datetime
from urllib.parse import urlsplit

from ..db import now_iso

LEGACY_PREFIX = "legacy:"
UPLOAD_PREFIX = "upload:"
LOC_FIELDS = ("id", "bookmark_id", "source_key", "account", "folder", "root", "title",
              "added_at", "first_seen_at", "last_seen_at", "missing_since")
TAG_SOURCE_RANK = {"manual": 3, "rule": 2, "ai": 1, "default": 0}
BOOKMARK_FILL = ("title", "folder", "account", "added_at", "modified_at", "page_summary")


# ------------------------------------------------------------------ identity
def url_variants(url: str) -> list[str]:
    """The URL plus its equivalent spelling ("scheme://host" <-> "scheme://host/")."""
    url = (url or "").strip()
    if not url:
        return []
    out = [url]
    try:
        parts = urlsplit(url)
    except ValueError:
        return out
    if parts.scheme.lower() in ("http", "https", "ftp") and parts.netloc:
        if parts.path == "":
            out.append(parts._replace(path="/").geturl())
        elif parts.path == "/" and not parts.query and not parts.fragment:
            out.append(parts._replace(path="").geturl())
    return out


def url_key(url: str) -> str:
    """Canonical grouping key used by the migration (same rule as url_variants)."""
    v = url_variants(url)
    return min(v, key=len) if v else ""


def find_bookmark_id(db, url: str) -> int | None:
    v = url_variants(url)
    if not v:
        return None
    r = db.execute(f"SELECT id FROM bookmarks WHERE url IN ({','.join('?' * len(v))}) "
                   "ORDER BY id LIMIT 1", v).fetchone()
    return r[0] if r else None


def is_bookmarklet(url: str | None) -> bool:
    return (url or "").strip().lower().startswith("javascript:")


def is_openable(url: str | None) -> bool:
    """True for URLs that may be rendered as a link / opened / fetched (never javascript:)."""
    return (url or "").strip().lower().startswith(("http://", "https://", "ftp://", "file:"))


def upload_key(account: str | None, name: str = "") -> str:
    """source_key of an upload / paste: "upload:<account>/<file>" (account part only
    when given), so the same file uploaded for two accounts keeps two locations."""
    account = (account or "").strip()
    return UPLOAD_PREFIX + (f"{account}/" if account else "") + (name or "")


def source_label(key: str) -> str:
    key = key or ""
    if key.startswith(LEGACY_PREFIX):
        return "舊資料"
    if key.startswith(UPLOAD_PREFIX):
        return "上傳：" + key[len(UPLOAD_PREFIX):]
    return key


# ------------------------------------------------------------------ read
def _chunks(ids, n=500):
    ids = list(ids)
    for i in range(0, len(ids), n):
        yield ids[i:i + n]


def locations_for(db, bookmark_ids) -> dict[int, list[dict]]:
    """{bookmark_id: [location dicts]} (oldest first).  Ids without locations -> []."""
    ids = [int(i) for i in bookmark_ids]
    out: dict[int, list[dict]] = {i: [] for i in ids}
    for chunk in _chunks(ids):
        rows = db.execute(
            f"SELECT {', '.join(LOC_FIELDS)} FROM bookmark_locations "
            f"WHERE bookmark_id IN ({','.join('?' * len(chunk))}) "
            "ORDER BY first_seen_at, id", chunk).fetchall()
        for r in rows:
            d = {k: r[k] for k in LOC_FIELDS}
            d["source_label"] = source_label(d["source_key"])
            out.setdefault(d["bookmark_id"], []).append(d)
    return out


def summarize(row: dict, locs: list[dict]) -> dict:
    """Display helpers for one bookmark: distinct places other than the primary one."""
    primary = ((row.get("account") or ""), (row.get("folder") or ""))
    others = OrderedDict()
    for l in locs:
        k = ((l["account"] or ""), (l["folder"] or ""))
        if k != primary:
            others.setdefault(k, l)
    return {"extra": len(others), "missing": sum(1 for l in locs if l["missing_since"]),
            "present": sum(1 for l in locs if not l["missing_since"])}


def attach_fields(db, rows) -> list[dict]:
    """Bookmark rows as dicts with ``folders`` / ``accounts`` lists (primary first,
    then every location still present in its source) for the rules engine."""
    rows = [dict(r) for r in rows]
    locs = locations_for(db, [r["id"] for r in rows]) if rows else {}
    for r in rows:
        folders, accounts = [], []
        for f, a in [(r.get("folder"), r.get("account"))] + [
                (l["folder"], l["account"]) for l in locs.get(r["id"], []) if not l["missing_since"]]:
            if f and f not in folders:
                folders.append(f)
            if a and a not in accounts:
                accounts.append(a)
        r["folders"], r["accounts"] = folders, accounts
    return rows


# ------------------------------------------------------------------ write
def record_location(db, bookmark_id: int, source_key: str, *, account: str = "",
                    folder: str = "", root: str = "", title=None, added_at=None,
                    ts: str | None = None) -> tuple[int, bool, bool]:
    """Add or refresh one location.  Returns (location_id, created, reappeared).

    An existing (bookmark, source_key, folder) row gets ``last_seen_at`` and its
    ``missing_since`` cleared.  A migrated ``legacy:`` location with the same
    folder + account is claimed (re-keyed to ``source_key``) instead of adding a
    duplicate."""
    ts = ts or now_iso()
    account, folder = (account or "").strip(), folder or ""
    r = db.execute("SELECT id, missing_since FROM bookmark_locations "
                   "WHERE bookmark_id=? AND source_key=? AND folder=?",
                   (bookmark_id, source_key, folder)).fetchone()
    if r is None:
        r = db.execute("SELECT id, missing_since FROM bookmark_locations WHERE bookmark_id=? "
                       "AND source_key LIKE 'legacy:%' AND folder=? AND account=? ORDER BY id LIMIT 1",
                       (bookmark_id, folder, account)).fetchone()
    if r is not None:
        db.execute("UPDATE bookmark_locations SET source_key=?, account=?, root=COALESCE(NULLIF(?, ''), root), "
                   "title=COALESCE(?, title), added_at=COALESCE(added_at, ?), last_seen_at=?, "
                   "missing_since=NULL WHERE id=?",
                   (source_key, account, root or "", title, added_at, ts, r[0]))
        return r[0], False, r[1] is not None
    cur = db.execute(
        "INSERT INTO bookmark_locations(bookmark_id, source_key, account, folder, root, title, "
        "added_at, first_seen_at, last_seen_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (bookmark_id, source_key, account, folder, root or "", title, added_at, ts, ts))
    return cur.lastrowid, True, False


def mark_missing(db, source_key: str, seen_location_ids, scan_ts: str | None = None) -> int:
    """After a full scan of ``source_key``: every location of that source not in
    ``seen_location_ids`` gets ``missing_since`` (if not already set).  Returns
    how many were newly marked."""
    scan_ts = scan_ts or now_iso()
    db.execute("CREATE TEMP TABLE IF NOT EXISTS _seen_locations(id INTEGER PRIMARY KEY)")
    db.execute("DELETE FROM _seen_locations")
    db.executemany("INSERT OR IGNORE INTO _seen_locations(id) VALUES (?)",
                   [(int(i),) for i in seen_location_ids])
    n = db.execute("UPDATE bookmark_locations SET missing_since=? WHERE source_key=? "
                   "AND missing_since IS NULL AND id NOT IN (SELECT id FROM _seen_locations)",
                   (scan_ts, source_key)).rowcount
    db.execute("DELETE FROM _seen_locations")
    return n


def import_items(db, items, account, *, source_key: str = "upload", full_scan: bool = False,
                 log_new: bool = False, ts: str | None = None, commit: bool = True) -> dict:
    """Incremental import.  New URL -> new bookmark + location; known URL -> add /
    refresh a location and only fill blank title / folder / account / times
    (tags and existing values are never overwritten).  ``full_scan`` (a whole
    local profile was read): locations of ``source_key`` not seen this time get
    ``missing_since``.  ``log_new``: log each new bookmark in the active history
    batch (replace mode, so restoring the batch removes them again).

    Returns {inserted, new_locations, existing, missing, reappeared}.
    """
    from . import history   # lazy: history -> db
    account = (account or "").strip()
    ts = ts or now_iso()
    c = {"inserted": 0, "new_locations": 0, "existing": 0, "missing": 0, "reappeared": 0}
    seen = set()
    try:
        for it in items:
            url = (it.get("url") or "").strip()
            if not url:
                continue
            folder = it.get("folder") or ""
            bid = find_bookmark_id(db, url)
            new = bid is None
            if new:
                cur = db.execute(
                    "INSERT INTO bookmarks(url, title, folder, account, added_at, modified_at, created_at) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (url, it.get("title"), folder, account, it.get("added_at"),
                     it.get("modified_at"), ts))
                bid = cur.lastrowid
                c["inserted"] += 1
            else:
                c["existing"] += 1
                db.execute(
                    """UPDATE bookmarks SET
                         title = COALESCE(NULLIF(title, ''), ?),
                         folder = COALESCE(NULLIF(folder, ''), ?),
                         account = COALESCE(NULLIF(account, ''), ?),
                         added_at = COALESCE(added_at, ?),
                         modified_at = COALESCE(modified_at, ?)
                       WHERE id=?""",
                    (it.get("title"), folder or None, account or None, it.get("added_at"),
                     it.get("modified_at"), bid))
            lid, created, back = record_location(
                db, bid, source_key, account=account, folder=folder, root=it.get("root") or "",
                title=it.get("title"), added_at=it.get("added_at"), ts=ts)
            seen.add(lid)
            if created and not new:
                c["new_locations"] += 1
            if back:
                c["reappeared"] += 1
            if new and log_new:
                history.log_bookmark_created(db, bid)
        if full_scan:
            c["missing"] = mark_missing(db, source_key, seen, ts)
        if commit:
            db.commit()
    except Exception:
        if commit:
            db.rollback()
        raise
    return c


def add_implicit_location(db, bookmark_id, *, account="", folder="", title=None, added_at=None,
                          ts=None):
    """Location for a bookmark that came without any (old backups, legacy rows)."""
    ts = ts or now_iso()
    db.execute("INSERT OR IGNORE INTO bookmark_locations(bookmark_id, source_key, account, folder, "
               "root, title, added_at, first_seen_at, last_seen_at) VALUES (?,?,?,?,?,?,?,?,?)",
               (bookmark_id, LEGACY_PREFIX + (account or ""), account or "", folder or "", "",
                title, added_at, ts, ts))


# ------------------------------------------------------------------ merge
def _cell_key(t):
    return (int(bool(t["locked"])), TAG_SOURCE_RANK.get(t["source"], -1), t["updated_at"] or "")


def merge_into(db, keep: int, losers) -> dict:
    """Merge bookmarks ``losers`` into ``keep`` (same URL).  Per column the best
    cell wins: locked > unlocked, then manual > rule > ai > default, then the most
    recent ``updated_at``.  Blank fields of ``keep`` are filled, locations and
    tag history move to ``keep``, losers are deleted (with a history snapshot).
    Must run inside a history batch."""
    from . import history, tags as tagsvc
    ids = [keep] + [int(i) for i in losers]
    cells: dict[str, list] = {}
    for bid in ids:
        for t in db.execute("SELECT * FROM tags WHERE bookmark_id=?", (bid,)):
            cells.setdefault(t["dim_key"], []).append(t)
    changed = 0
    for dim, cands in cells.items():
        best = max(cands, key=_cell_key)   # max() keeps the first (keep) on a full tie
        if best["bookmark_id"] == keep:
            continue
        mine = next((t for t in cands if t["bookmark_id"] == keep), None)
        if mine is not None and _cell_key(mine) == _cell_key(best) and mine["value"] == best["value"]:
            continue
        changed += int(tagsvc.write_cell(db, keep, dim, {
            "value": best["value"], "source": best["source"], "locked": bool(best["locked"]),
            "rule_id": best["rule_id"], "confidence": best["confidence"]}, commit=False))
    for loser in ids[1:]:
        lb = db.execute("SELECT * FROM bookmarks WHERE id=?", (loser,)).fetchone()
        if lb is None:
            continue
        sets = ", ".join(f"{f} = COALESCE(NULLIF({f}, ''), ?)" for f in BOOKMARK_FILL)
        db.execute(f"UPDATE bookmarks SET {sets} WHERE id=?",
                   [lb[f] if f in lb.keys() else None for f in BOOKMARK_FILL] + [keep])
        if not db.execute("SELECT 1 FROM bookmark_locations WHERE bookmark_id=?", (loser,)).fetchone():
            add_implicit_location(db, loser, account=lb["account"], folder=lb["folder"],
                                  title=lb["title"], added_at=lb["added_at"], ts=lb["created_at"])
        db.execute("UPDATE OR IGNORE bookmark_locations SET bookmark_id=? WHERE bookmark_id=?",
                   (keep, loser))
        db.execute("DELETE FROM bookmark_locations WHERE bookmark_id=?", (loser,))
        db.execute("UPDATE change_log SET bookmark_id=? WHERE kind='tag' AND bookmark_id=?",
                   (keep, loser))
        history.delete_bookmarks(db, [loser])
    return {"tags_changed": changed}


# ------------------------------------------------------------------ migration
_OLD_UNIQUE = re.compile(r"UNIQUE\s*\(\s*url\s*,\s*account\s*\)", re.I)


def _old_unique_index(conn):
    """Name + origin of a UNIQUE index on exactly (url, account), or None."""
    for idx in conn.execute("PRAGMA index_list(bookmarks)").fetchall():
        if not idx[2]:
            continue
        cols = [r[2] for r in conn.execute(f"PRAGMA index_info(\"{idx[1]}\")").fetchall()]
        if cols == ["url", "account"]:
            return idx[1], idx[3]
    return None


def needs_migration(conn) -> bool:
    return _old_unique_index(conn) is not None


def backup_file(conn, path: str) -> str | None:
    """Consistent copy of the database (sqlite backup API) next to it:
    ``<db>-bak-<YYYYmmdd-HHMMSS>`` (matches the gitignored ``data/*.db-*``)."""
    if not path or path == ":memory:" or not os.path.exists(path):
        return None
    dst_path = f"{path}-bak-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
    n = 1
    while os.path.exists(dst_path):
        n += 1
        dst_path = f"{path}-bak-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{n}"
    dst = sqlite3.connect(dst_path)
    try:
        conn.backup(dst)
        dst.execute("PRAGMA journal_mode = DELETE")   # one self-contained file
    finally:
        dst.close()
    return dst_path


def migrate_url_identity(conn, path: str | None = None) -> dict | None:
    """Old schema (UNIQUE(url, account), no locations) -> one bookmark per URL.

    Idempotent: does nothing once the old unique index is gone.  Steps (one
    transaction): back up the file, create a ``legacy:<account>`` location for
    every row, merge rows with the same URL into the oldest (history batch
    actor ``merge``), rebuild ``bookmarks`` with UNIQUE(url) keeping ids and
    the AUTOINCREMENT counter.
    """
    old = _old_unique_index(conn)
    if old is None:
        return None
    from . import history
    conn.commit()
    has_rows = conn.execute("SELECT 1 FROM bookmarks LIMIT 1").fetchone() is not None
    bak = backup_file(conn, path) if has_rows else None
    conn.execute("PRAGMA foreign_keys = OFF")
    prev_iso = conn.isolation_level
    conn.isolation_level = None
    result = {"backup": bak, "merged": 0, "groups": 0, "locations": 0}
    try:
        conn.execute("BEGIN IMMEDIATE")
        seq = conn.execute("SELECT seq FROM sqlite_sequence WHERE name='bookmarks'").fetchone()
        seq = seq[0] if seq else 0
        result["locations"] = conn.execute(
            "INSERT OR IGNORE INTO bookmark_locations(bookmark_id, source_key, account, folder, root, "
            "title, added_at, first_seen_at, last_seen_at) "
            "SELECT id, 'legacy:' || COALESCE(account, ''), COALESCE(account, ''), COALESCE(folder, ''), "
            "'', title, added_at, created_at, created_at FROM bookmarks "
            "WHERE id NOT IN (SELECT bookmark_id FROM bookmark_locations)").rowcount
        groups: dict[str, list[int]] = {}
        for r in conn.execute("SELECT id, url FROM bookmarks ORDER BY id").fetchall():
            groups.setdefault(url_key(r[1]), []).append(r[0])
        dups = [g for g in groups.values() if len(g) > 1]
        if dups:
            n = sum(len(g) - 1 for g in dups)
            with history.batch(conn, "merge", f"合併重複網址：{n} 筆併入 {len(dups)} 筆書籤",
                               note="升級為「同一網址＝一筆書籤」時自動合併；原本的位置保留在「另有 N 處」"):
                for g in dups:
                    merge_into(conn, g[0], g[1:])
            result["merged"], result["groups"] = n, len(dups)
        _rebuild_unique(conn, old, seq)
        conn.execute("DELETE FROM tags WHERE bookmark_id NOT IN (SELECT id FROM bookmarks)")
        conn.execute("DELETE FROM bookmark_locations WHERE bookmark_id NOT IN (SELECT id FROM bookmarks)")
        bad = conn.execute("PRAGMA foreign_key_check").fetchall()
        if bad:
            raise RuntimeError(f"migration left {len(bad)} foreign key problems")
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.isolation_level = prev_iso
        conn.execute("PRAGMA foreign_keys = ON")
    return result


def _rebuild_unique(conn, old, seq):
    name, origin = old
    if origin != "u":                       # a CREATE UNIQUE INDEX: just swap the index
        conn.execute(f"DROP INDEX \"{name}\"")
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_bookmarks_url ON bookmarks(url)")
        return
    sql = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='bookmarks'").fetchone()[0]
    new_sql, n = _OLD_UNIQUE.subn("UNIQUE(url)", sql)
    if not n:
        raise RuntimeError("cannot find UNIQUE(url, account) in the bookmarks table definition")
    new_sql = re.sub(r"^\s*CREATE\s+TABLE\s+(IF\s+NOT\s+EXISTS\s+)?[\"`\[]?bookmarks[\"`\]]?",
                     "CREATE TABLE bookmarks__new", new_sql, count=1, flags=re.I)
    cols = ", ".join(f'"{r[1]}"' for r in conn.execute("PRAGMA table_info(bookmarks)").fetchall())
    conn.execute("DROP TABLE IF EXISTS bookmarks__new")
    conn.execute(new_sql)
    conn.execute(f"INSERT INTO bookmarks__new({cols}) SELECT {cols} FROM bookmarks")
    conn.execute("DROP TABLE bookmarks")
    conn.execute("ALTER TABLE bookmarks__new RENAME TO bookmarks")
    cur = conn.execute("SELECT seq FROM sqlite_sequence WHERE name='bookmarks'").fetchone()
    if cur is None:
        conn.execute("INSERT INTO sqlite_sequence(name, seq) VALUES ('bookmarks', ?)", (seq,))
    elif (cur[0] or 0) < seq:
        conn.execute("UPDATE sqlite_sequence SET seq=? WHERE name='bookmarks'", (seq,))
