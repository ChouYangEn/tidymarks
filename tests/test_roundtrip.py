"""Roundtrip guarantee: canonical records -> DB -> Netscape HTML export -> parse_file() -> same data.

The interchange/export format is Netscape bookmark HTML (every browser imports it).
Folders are rebuilt from the stored ``folder`` column by export_io.tag_tree(keep_folder=True)
with no tag dimensions, i.e. exactly what /export/tagtree.html?keep_folder=1&flat=1 does.
"""
from app.db import get_db
from app.services import export_io as xio
from app.services.bookmark_import import insert_bookmarks
from app.services.bookmark_sources import BookmarkRecord, normalize_all, parse_file
from app.services.bookmark_sources.base import ROOT_OTHER, ROOT_TOOLBAR

RECORDS = [
    BookmarkRecord("https://docs.python.org/3/", "Python 3 Docs",
                   ("Bookmarks bar", "Dev", "Python"), "2023-11-14T22:13:20+00:00",
                   "2023-11-14T23:13:20+00:00", root=ROOT_TOOLBAR),
    BookmarkRecord("https://github.com/", "GitHub & friends <3", ("Bookmarks bar", "Dev"),
                   "2024-01-02T03:04:05+00:00", root=ROOT_TOOLBAR),
    BookmarkRecord("https://a-b.example/", "slash folder", ("Bookmarks bar", "A/B"),
                   None, root=ROOT_TOOLBAR),
    BookmarkRecord("https://zh.wikipedia.org/wiki/貓", "貓 — 維基百科 🐱", ("Other bookmarks", "動物"),
                   None, root=ROOT_OTHER),
    BookmarkRecord("https://other.example/?q=1&x=\"y\"", "", ("Other bookmarks",),
                   "2020-05-06T07:08:09Z", root=ROOT_OTHER),
    BookmarkRecord("ftp://ftp.example.com/pub/", "FTP  site", ("Other bookmarks", "深/層", "第三層"),
                   "2019-01-01T00:00:00+00:00", root=ROOT_OTHER),
]


def _key(r):
    d = r.to_item() if isinstance(r, BookmarkRecord) else r
    return (d["url"], d["title"], d["folder"], d["added_at"])


def _expected():
    recs = normalize_all(RECORDS)
    assert len(recs) == len(RECORDS)
    return recs


def test_normalize_patching():
    by = {r.url: r for r in _expected()}
    assert by["https://a-b.example/"].folder == "Bookmarks bar/A／B"
    assert by["ftp://ftp.example.com/pub/"].folder == "Other bookmarks/深／層/第三層"
    assert by["ftp://ftp.example.com/pub/"].title == "FTP site"
    assert by["https://other.example/?q=1&x=\"y\""].title == "https://other.example/?q=1&x=\"y\""
    assert by["https://other.example/?q=1&x=\"y\""].added_at == "2020-05-06T07:08:09+00:00"


def test_roundtrip_via_export_io(app):
    expected = _expected()
    with app.app_context():
        db = get_db()
        ins, skip = insert_bookmarks(db, [r.to_item() for r in expected], "rt")
        assert (ins, skip) == (len(expected), 0)
        rows = [dict(r) for r in db.execute(
            "SELECT url, title, folder, added_at, modified_at FROM bookmarks")]
    nodes = xio.tag_tree(rows, {"dimensions": []}, [], keep_folder=True)
    html = xio.netscape_html(nodes)
    back = parse_file(html)
    assert {_key(r) for r in back} == {_key(r) for r in expected}
    # modified_at survives too where present
    py = next(r for r in back if r.url == "https://docs.python.org/3/")
    assert py.modified_at == "2023-11-14T23:13:20+00:00"
    # and parse_file(bytes) gives the same
    assert {_key(r) for r in parse_file(html.encode("utf-8"))} == {_key(r) for r in back}


def test_roundtrip_via_exporter_route(app, client):
    expected = _expected()
    with app.app_context():
        insert_bookmarks(get_db(), [r.to_item() for r in expected], "rt")
    r = client.get("/export/tagtree.html", query_string={"keep_folder": "1", "flat": "1"})
    assert r.status_code == 200
    back = parse_file(r.data)
    assert {_key(x) for x in back} == {_key(x) for x in expected}


def test_exporter_with_root_folder_still_works(app, client):
    with app.app_context():
        insert_bookmarks(get_db(), [r.to_item() for r in _expected()], "rt")
    r = client.get("/export/tagtree.html", query_string={"keep_folder": "1", "root": "我的書籤"})
    back = parse_file(r.data)
    assert len(back) == len(RECORDS)
    assert all(x.folder_path[0] == "我的書籤" for x in back)
    assert {x.folder.split("/", 1)[1] for x in back} == {r.folder for r in _expected()}
