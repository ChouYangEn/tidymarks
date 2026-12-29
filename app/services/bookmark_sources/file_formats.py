"""File-format strategies: Netscape bookmark HTML and Chromium ``Bookmarks`` JSON.

Netscape HTML is the interchange format every browser exports (Chrome, Edge,
Firefox, Tor Browser, DuckDuckGo, Safari, Brave ...). The parser here is a
tolerant state machine that copes with each one's quirks:

* Chrome / Edge: ``PERSONAL_TOOLBAR_FOLDER="true"`` on the toolbar ``<H3>``
  ("Bookmarks bar", "Favorites bar", localized names kept as-is).
* Firefox / Tor: ``<H1>Bookmarks Menu</H1>`` with menu items directly in the
  root ``<DL>``, ``UNFILED_BOOKMARKS_FOLDER``, ``<DD>`` descriptions,
  ``SHORTCUTURL`` (keyword), ``TAGS="a,b"``, ``ICON`` / ``ICON_URI``, ``<HR>``
  separators, ``LAST_MODIFIED`` sometimes in microseconds.
* Safari / DuckDuckGo / hand-made files: lowercase tags, unclosed ``<DT>`` /
  ``<A>`` / ``<DL>``.

Both parsers emit :class:`BookmarkRecord` with ``folder_path`` tuples (a folder
called "A/B" stays one segment; :func:`normalize` turns it into "A／B").
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser

from .base import (ROOT_MENU, ROOT_MOBILE, ROOT_OTHER, ROOT_TOOLBAR, ROOT_UNKNOWN,
                   BookmarkRecord, FileFormat, ImportFormatError, iso_utc, register_format)

WEBKIT_EPOCH = datetime(1601, 1, 1, tzinfo=timezone.utc)


# ------------------------------------------------------------------ time helpers
def unix_to_iso(value) -> str | None:
    """Unix timestamp (seconds; ms/us tolerated) -> ISO-8601 UTC, or None."""
    try:
        n = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    if n <= 0:
        return None
    if n > 10**14:      # microseconds (Firefox LAST_MODIFIED / PRTime)
        n //= 10**6
    elif n > 10**11:    # milliseconds
        n //= 1000
    try:
        return iso_utc(datetime.fromtimestamp(n, tz=timezone.utc))
    except (OverflowError, OSError, ValueError):
        return None


def webkit_to_iso(value) -> str | None:
    """Chrome/WebKit timestamp (microseconds since 1601-01-01) -> ISO, or None."""
    try:
        n = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    if n <= 0:
        return None
    try:
        return iso_utc(WEBKIT_EPOCH + timedelta(microseconds=n))
    except OverflowError:
        return None


# ------------------------------------------------------------- Netscape HTML
# Root folders some exporters write without a marker attribute (lower-cased).
_ROOT_BY_NAME = {
    "other bookmarks": ROOT_OTHER, "other favorites": ROOT_OTHER, "其他書籤": ROOT_OTHER,
    "其他我的最愛": ROOT_OTHER, "其他书签": ROOT_OTHER, "其他收藏夹": ROOT_OTHER,
    "mobile bookmarks": ROOT_MOBILE, "mobile favorites": ROOT_MOBILE,
    "行動裝置書籤": ROOT_MOBILE, "移动设备书签": ROOT_MOBILE,
}


def _attr_true(v) -> bool:
    return str(v or "").strip().lower() in ("true", "1", "yes")


class _NetscapeParser(HTMLParser):
    """Tolerant state machine: <H3> names the folder opened by the next <DL>."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.records: list[BookmarkRecord] = []
        self.stack: list[tuple[str, str] | None] = []   # (folder name, root kind) per open <DL>
        self.pending: tuple[str, str] | None = None
        self.firefox_style = False
        self._h3: list[str] | None = None
        self._h3_kind = ROOT_UNKNOWN
        self._a: dict | None = None

    # -- tags
    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "dl":
            self._close_h3()
            self._finish_a()
            self.stack.append(self.pending)
            self.pending = None
        elif tag == "h3":
            self._finish_a()
            self._close_h3()
            self._h3 = []
            if _attr_true(a.get("personal_toolbar_folder")):
                self._h3_kind = ROOT_TOOLBAR
            elif _attr_true(a.get("unfiled_bookmarks_folder")):
                self._h3_kind = ROOT_OTHER
                self.firefox_style = True
            else:
                self._h3_kind = ROOT_UNKNOWN
        elif tag == "a":
            self._finish_a()
            self._close_h3()
            self.pending = None
            tags = tuple(t.strip() for t in a.get("tags", "").split(",") if t.strip())
            self._a = {"href": a.get("href", ""), "add": a.get("add_date"),
                       "mod": a.get("last_modified"), "kw": a.get("shortcuturl", ""),
                       "tags": tags, "text": []}
        elif tag in ("dt", "dd", "p", "hr", "h1"):
            self._finish_a()
            if tag in ("dt", "dd", "hr"):
                self._close_h3()

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if tag == "h3":
            self._close_h3()
        elif tag == "a":
            self._finish_a()
        elif tag == "dl":
            self._finish_a()
            self._close_h3()
            if self.stack:
                self.stack.pop()
            self.pending = None

    def handle_data(self, data):
        if self._h3 is not None:
            self._h3.append(data)
        elif self._a is not None:
            self._a["text"].append(data)

    # -- helpers
    def _close_h3(self):
        if self._h3 is None:
            return
        name = " ".join("".join(self._h3).split())
        kind = self._h3_kind or _ROOT_BY_NAME.get(name.lower(), ROOT_UNKNOWN)
        self.pending = (name, kind)
        self._h3 = None
        self._h3_kind = ROOT_UNKNOWN

    def _finish_a(self):
        a, self._a = self._a, None
        if a is None or not a["href"]:
            return
        folders = [f for f in self.stack if f is not None]
        root = folders[0][1] if folders else ROOT_UNKNOWN
        self.records.append(BookmarkRecord(
            url=a["href"], title="".join(a["text"]),
            folder_path=tuple(f[0] for f in folders),
            added_at=unix_to_iso(a["add"]), modified_at=unix_to_iso(a["mod"]),
            root=root, tags=a["tags"], keyword=a["kw"]))

    def close(self):
        super().close()
        self._finish_a()


def parse_netscape_records(text: str) -> list[BookmarkRecord]:
    p = _NetscapeParser()
    p.feed(text or "")
    p.close()
    if p.firefox_style:   # Firefox/Tor: items straight in the root <DL> are the Bookmarks Menu
        for r in p.records:
            if not r.folder_path and not r.root:
                r.root = ROOT_MENU
    return p.records


@register_format
class NetscapeHtmlFormat(FileFormat):
    id = "netscape_html"
    label = "Netscape 書籤 HTML（Chrome / Edge / Firefox / Safari 匯出）"
    priority = 50

    def sniff(self, text, raw=None):
        s = (text or "").lstrip("\ufeff \t\r\n")
        if s.startswith("{"):
            return False
        low = s[:4096].lower()
        return "netscape-bookmark-file" in low or "<dl" in low or "<a " in s.lower()

    def parse(self, text, raw=None):
        return parse_netscape_records(text)


# ---------------------------------------------------------------- Chromium JSON
CHROMIUM_ROOTS = {"bookmark_bar": ("Bookmarks bar", ROOT_TOOLBAR),
                  "other": ("Other bookmarks", ROOT_OTHER),
                  "synced": ("Mobile bookmarks", ROOT_MOBILE)}
_ROOTS_RE = re.compile(r'"roots"\s*:\s*\{')


def parse_chromium_records(data) -> list[BookmarkRecord]:
    """Chromium ``Bookmarks`` JSON (str, bytes or already-loaded dict) -> records."""
    if isinstance(data, (bytes, bytearray)):
        data = bytes(data).decode("utf-8-sig", errors="replace")
    if isinstance(data, str):
        try:
            data = json.loads(data.lstrip("\ufeff"))
        except json.JSONDecodeError as e:
            raise ImportFormatError(f"JSON 解析失敗：{e}") from e
    roots = data.get("roots") if isinstance(data, dict) else None
    if not isinstance(roots, dict):
        raise ImportFormatError("不是 Chromium Bookmarks JSON（缺少 roots）")
    out: list[BookmarkRecord] = []

    def walk(node, path, kind):
        if not isinstance(node, dict):
            return
        if node.get("type") == "url":
            if node.get("url"):
                out.append(BookmarkRecord(
                    url=node["url"], title=node.get("name") or "", folder_path=path,
                    added_at=webkit_to_iso(node.get("date_added")),
                    modified_at=webkit_to_iso(node.get("date_modified")
                                              or node.get("date_last_used")),
                    root=kind))
            return
        for child in node.get("children") or []:
            if isinstance(child, dict) and child.get("type") == "folder":
                walk(child, path + (child.get("name") or "",), kind)
            else:
                walk(child, path, kind)

    for key, node in roots.items():
        if not isinstance(node, dict) or "children" not in node:
            continue   # e.g. "sync_transaction_version"
        default_name, kind = CHROMIUM_ROOTS.get(key, (key, ROOT_UNKNOWN))
        walk(node, (node.get("name") or default_name,), kind)
    return out


@register_format
class ChromiumJsonFormat(FileFormat):
    id = "chromium_json"
    label = "Chromium Bookmarks JSON（Chrome / Edge / Brave 設定檔裡的 Bookmarks 檔）"
    priority = 40

    def sniff(self, text, raw=None):
        s = (text or "").lstrip("\ufeff \t\r\n")
        return s.startswith("{") and bool(_ROOTS_RE.search(s))

    def parse(self, text, raw=None):
        return parse_chromium_records(text)
