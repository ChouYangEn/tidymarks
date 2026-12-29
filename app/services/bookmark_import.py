"""Bookmark import facade (kept for existing callers).

The real work lives in :mod:`app.services.bookmark_sources` (strategy pattern:
one adapter per file format / browser, a canonical ``BookmarkRecord`` format and
shared ``normalize()`` patching). This module keeps the old public API:

* :func:`parse_bookmarks` - auto-detect + parse -> list of flat dicts
  ``{"url", "title", "folder", "added_at", "modified_at"}`` (``folder`` is a
  "/"-joined path; a "/" inside one folder name becomes "／").
* :func:`parse_netscape_html`, :func:`parse_chrome_json` - single-format parsers
  (legacy output: folder segments joined verbatim).
* :func:`insert_bookmarks` - write parsed items to the database.
"""
from __future__ import annotations

import sqlite3

from ..db import now_iso
from .bookmark_sources import base as _base
from .bookmark_sources.base import ImportFormatError, decode_bytes, normalize  # noqa: F401
from .bookmark_sources.file_formats import (parse_chromium_records,  # noqa: F401
                                            parse_netscape_records, unix_to_iso,
                                            webkit_to_iso)

# old string ids returned by detect_format(), for compatibility
_LEGACY_IDS = {"chromium_json": "chrome_json"}


def _legacy_items(records) -> list[dict]:
    """Normalize URL/title/times but join folder names verbatim (pre-refactor output)."""
    out = []
    for rec in records:
        n = normalize(rec)
        if n is None:
            continue
        item = n.to_item()
        item["folder"] = "/".join(" ".join(str(p).split()) or "(未命名)" for p in rec.folder_path)
        out.append(item)
    return out


def parse_netscape_html(text: str) -> list[dict]:
    return _legacy_items(parse_netscape_records(text))


def parse_chrome_json(data) -> list[dict]:
    return _legacy_items(parse_chromium_records(data))


def detect_format(text: str) -> str | None:
    """Return 'chrome_json', 'netscape_html' (or another registered format id) or None."""
    fmt = _base.detect_format(text or "")
    return None if fmt is None else _LEGACY_IDS.get(fmt.id, fmt.id)


def parse_bookmarks(content) -> list[dict]:
    """Auto-detect format of ``content`` (str or bytes) and parse it.

    Raises :class:`ImportFormatError` when the format is not recognised.
    """
    return [r.to_item() for r in _base.parse_file(content)]


# ---------------------------------------------------------------------- insert
def insert_bookmarks(db: sqlite3.Connection, items: list[dict], account: str | None
                     ) -> tuple[int, int]:
    """Insert parsed bookmarks for ``account``.  Returns (inserted, skipped_duplicates).

    Duplicates are detected via UNIQUE(url, account).  An existing row is kept
    but missing title/folder/added_at/modified_at are filled in.  ``account``
    None is stored as '' so the UNIQUE constraint works (NULLs never collide).
    """
    account = (account or "").strip()
    created = now_iso()
    inserted = skipped = 0
    for it in items:
        url = (it.get("url") or "").strip()
        if not url:
            continue
        cur = db.execute(
            """INSERT OR IGNORE INTO bookmarks(url, title, folder, account, added_at,
                                               modified_at, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (url, it.get("title"), it.get("folder"), account,
             it.get("added_at"), it.get("modified_at"), created))
        if cur.rowcount:
            inserted += 1
        else:
            skipped += 1
            db.execute(
                """UPDATE bookmarks SET
                     title = COALESCE(NULLIF(title, ''), ?),
                     folder = COALESCE(NULLIF(folder, ''), ?),
                     added_at = COALESCE(added_at, ?),
                     modified_at = COALESCE(modified_at, ?)
                   WHERE url=? AND account=?""",
                (it.get("title"), it.get("folder"), it.get("added_at"),
                 it.get("modified_at"), url, account))
    db.commit()
    return inserted, skipped
