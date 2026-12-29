"""Gecko adapters (Firefox / Tor places.sqlite + Firefox JSON backup).

Neither browser is installed on the dev machine, so places.sqlite fixtures are
built here with the real moz_* column names.
"""
import json
import sqlite3
from pathlib import Path

import pytest

from app.services import bookmark_sources as bs
from app.services.bookmark_sources import gecko
from app.services.bookmark_sources.base import Env, ImportFormatError, SourceReadError

FIXTURES = Path(__file__).parent / "fixtures" / "gecko"
T0 = 1_700_000_000_000_000          # 2023-11-14T22:13:20Z in microseconds
T0_ISO = "2023-11-14T22:13:20+00:00"

SCHEMA = """
CREATE TABLE moz_places (id INTEGER PRIMARY KEY, url LONGVARCHAR, title LONGVARCHAR,
  rev_host LONGVARCHAR, visit_count INTEGER DEFAULT 0, hidden INTEGER DEFAULT 0 NOT NULL,
  typed INTEGER DEFAULT 0 NOT NULL, frecency INTEGER DEFAULT -1 NOT NULL,
  last_visit_date INTEGER, guid TEXT, foreign_count INTEGER DEFAULT 0 NOT NULL,
  url_hash INTEGER DEFAULT 0 NOT NULL, description TEXT, preview_image_url TEXT,
  origin_id INTEGER);
CREATE TABLE moz_bookmarks (id INTEGER PRIMARY KEY, type INTEGER, fk INTEGER DEFAULT NULL,
  parent INTEGER, position INTEGER, title LONGVARCHAR, keyword_id INTEGER,
  folder_type TEXT, dateAdded INTEGER, lastModified INTEGER, guid TEXT,
  syncStatus INTEGER NOT NULL DEFAULT 0, syncChangeCounter INTEGER NOT NULL DEFAULT 1);
CREATE TABLE moz_keywords (id INTEGER PRIMARY KEY AUTOINCREMENT, keyword TEXT UNIQUE,
  place_id INTEGER, post_data TEXT);
"""

PLACES = [
    (1, "https://example.com/", "Example place title"),
    (2, "https://dev.example.com/docs", "Docs"),
    (3, "place:sort=8&maxResults=10", "Recent Tags"),
    (4, "https://m.example.com/", "Mobile"),
    (5, "javascript:alert(1)", "bookmarklet"),
    (6, "https://unfiled.example.com/", "Unfiled"),
]
# id, type, fk, parent, position, title, dateAdded, lastModified, guid
BOOKMARKS = [
    (1, 2, None, 0, 0, "", T0, T0, "root________"),
    (2, 2, None, 1, 0, "menu", T0, T0, "menu________"),
    (3, 2, None, 1, 1, "toolbar", T0, T0, "toolbar_____"),
    (4, 2, None, 1, 2, "tags", T0, T0, "tags________"),
    (5, 2, None, 1, 3, "unfiled", T0, T0, "unfiled_____"),
    (6, 2, None, 1, 4, "mobile", T0, T0, "mobile______"),
    (10, 2, None, 3, 0, "Dev", T0, T0, "folderDev___"),
    (11, 2, None, 10, 0, "Python/Flask", T0, T0, "folderPy____"),
    (20, 1, 1, 3, 1, "Example", T0, T0 + 5_000_000, "bm1_________"),
    (21, 1, 2, 11, 0, "Flask docs", T0, T0, "bm2_________"),
    (22, 3, None, 3, 2, "", T0, T0, "sep1________"),
    (23, 1, 3, 2, 0, "Recent Tags", T0, T0, "query1______"),
    (24, 1, 4, 6, 0, "Mobile site", T0, T0, "bm3_________"),
    (25, 1, 5, 2, 1, "bookmarklet", T0, T0, "bm4_________"),
    (26, 1, 6, 5, 0, None, 0, 0, "bm5_________"),
    # tags: tag folders under tags root, each holding a bookmark row per tagged place
    (30, 2, None, 4, 0, "python", T0, T0, "tag1________"),
    (31, 1, 2, 30, 0, None, T0, T0, "tagbm1______"),
    (32, 2, None, 4, 1, "web", T0, T0, "tag2________"),
    (33, 1, 2, 32, 0, None, T0, T0, "tagbm2______"),
    (34, 1, 1, 32, 1, None, T0, T0, "tagbm3______"),
]


def make_places(path: Path, *, wal=False, extra_bookmarks=(), keep_open=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path))
    if wal:
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA wal_autocheckpoint=0")
    con.executescript(SCHEMA)
    con.executemany("INSERT INTO moz_places (id, url, title) VALUES (?,?,?)", PLACES)
    con.executemany("INSERT INTO moz_bookmarks (id, type, fk, parent, position, title, "
                    "dateAdded, lastModified, guid) VALUES (?,?,?,?,?,?,?,?,?)",
                    [*BOOKMARKS, *extra_bookmarks])
    con.execute("INSERT INTO moz_keywords (keyword, place_id) VALUES ('fl', 2)")
    con.commit()
    if keep_open:
        return con
    con.close()
    return None


def by_url(recs):
    return {r.url: r for r in recs}


# ----------------------------------------------------------------- places.sqlite
def test_read_places_structure(tmp_path):
    db = tmp_path / "prof" / "places.sqlite"
    make_places(db)
    recs = gecko.read_places(db)
    m = by_url(recs)

    assert "place:sort=8&maxResults=10" not in m            # queries skipped
    assert len([r for r in recs if r.url == "https://dev.example.com/docs"]) == 1  # tag rows not bookmarks

    ex = m["https://example.com/"]
    assert ex.folder_path == ("Bookmarks Toolbar",)
    assert ex.root == "toolbar"
    assert ex.title == "Example"
    assert ex.added_at == T0_ISO
    assert ex.modified_at == "2023-11-14T22:13:25+00:00"
    assert ex.tags == ("web",)

    docs = m["https://dev.example.com/docs"]
    assert docs.folder_path == ("Bookmarks Toolbar", "Dev", "Python/Flask")
    assert docs.tags == ("python", "web")
    assert docs.keyword == "fl"

    assert m["https://m.example.com/"].folder_path == ("Mobile Bookmarks",)
    assert m["https://m.example.com/"].root == "mobile"
    unf = m["https://unfiled.example.com/"]
    assert unf.folder_path == ("Other Bookmarks",) and unf.root == "other"
    assert unf.title == "Unfiled"                            # NULL title -> place title
    assert unf.added_at is None                              # 0 timestamp -> None


def test_read_profile_normalizes(tmp_path):
    db = tmp_path / "prof" / "places.sqlite"
    make_places(db)
    src = bs.get_source("firefox")
    prof = src.profile_from_path(db.parent)
    recs = bs.read_profile(prof)
    urls = {r.url for r in recs}
    assert "javascript:alert(1)" in urls                     # bookmarklets are kept
    docs = by_url(recs)["https://dev.example.com/docs"]
    assert docs.folder == "Bookmarks Toolbar/Dev/Python／Flask"
    assert docs.source == "firefox" and docs.profile == "prof"
    assert docs.to_item()["folder"] == docs.folder


def test_custom_root_title_kept(tmp_path):
    db = tmp_path / "places.sqlite"
    make_places(db)
    con = sqlite3.connect(str(db))
    con.execute("UPDATE moz_bookmarks SET title='書籤工具列' WHERE guid='toolbar_____'")
    con.commit()
    con.close()
    assert by_url(gecko.read_places(db))["https://example.com/"].folder_path == ("書籤工具列",)


def test_reads_uncheckpointed_wal(tmp_path):
    db = tmp_path / "prof" / "places.sqlite"
    con = make_places(db, wal=True, keep_open=True)    # browser "running": data still in -wal
    try:
        con.execute("INSERT INTO moz_places (id, url, title) VALUES (99, 'https://wal.example/', 'w')")
        con.execute("INSERT INTO moz_bookmarks (id, type, fk, parent, position, title, dateAdded, "
                    "lastModified, guid) VALUES (99, 1, 99, 3, 9, 'In WAL', ?, ?, 'walbm_______')",
                    (T0, T0))
        con.commit()
        assert (db.parent / "places.sqlite-wal").stat().st_size > 0
        recs = gecko.read_places(db)
    finally:
        con.close()
    assert by_url(recs)["https://wal.example/"].title == "In WAL"


def test_snapshot_cleans_up_and_errors(tmp_path):
    db = tmp_path / "places.sqlite"
    make_places(db)
    with gecko.snapshot(db) as copy:
        tmpdir = copy.parent
        assert copy.is_file() and tmpdir != db.parent
    assert not tmpdir.exists()

    with pytest.raises(SourceReadError, match="找不到"):
        gecko.read_places(tmp_path / "missing" / "places.sqlite")
    bad = tmp_path / "bad" / "places.sqlite"
    bad.parent.mkdir()
    bad.write_bytes(b"not a database at all" * 100)
    with pytest.raises(SourceReadError, match="無法讀取"):
        gecko.read_places(bad)


# ----------------------------------------------------------------- Firefox discovery
def write(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_firefox_profiles_ini_windows(tmp_path):
    appdata = tmp_path / "Roaming"
    base = appdata / "Mozilla" / "Firefox"
    elsewhere = tmp_path / "D" / "ffprof"
    write(base / "profiles.ini", f"""[Install308046B0AF4A39CB]
Default=Profiles/abcd.default-release
Locked=1

[Profile1]
Name=default
IsRelative=1
Path=Profiles/xyz.default
Default=1

[Profile0]
Name=default-release
IsRelative=1
Path=Profiles/abcd.default-release

[Profile2]
Name=work
IsRelative=0
Path={elsewhere}

[Profile3]
Name=empty
IsRelative=1
Path=Profiles/noplaces

[General]
StartWithLastProfile=1
Version=2
""")
    make_places(base / "Profiles" / "xyz.default" / "places.sqlite")
    make_places(base / "Profiles" / "abcd.default-release" / "places.sqlite")
    make_places(elsewhere / "places.sqlite")
    (base / "Profiles" / "noplaces").mkdir(parents=True)

    env = Env(platform="win32", home=tmp_path / "home", appdata=appdata)
    profs = bs.get_source("firefox").discover(env)
    assert [p.profile_id for p in profs][0] == "Profiles/abcd.default-release"   # default first
    names = {p.profile_id: p for p in profs}
    abs_id = str(elsewhere).replace("\\", "/")             # ids always use "/"
    assert set(names) == {"Profiles/abcd.default-release", "Profiles/xyz.default", abs_id}
    d = names["Profiles/abcd.default-release"]
    assert d.name == "default-release (預設)" and d.extra["default"]
    assert d.account_hint == "Firefox / default-release (預設)"
    assert names[abs_id].path == elsewhere / "places.sqlite"
    assert names[abs_id].account_hint == "Firefox / work"
    assert not names["Profiles/xyz.default"].extra["default"]


def test_firefox_installs_ini_and_linux_snap(tmp_path):
    home = tmp_path / "home"
    base = home / ".mozilla" / "firefox"
    write(base / "profiles.ini", "[Profile0]\nName=a\nIsRelative=1\nPath=a.default\n\n"
                                 "[Profile1]\nName=b\nIsRelative=1\nPath=b.dev\n")
    write(base / "installs.ini", "[46F492E0ACFF84D4]\nDefault=b.dev\nLocked=1\n")
    make_places(base / "a.default" / "places.sqlite")
    make_places(base / "b.dev" / "places.sqlite")
    snap = home / "snap" / "firefox" / "common" / ".mozilla" / "firefox"
    write(snap / "profiles.ini", "[Profile0]\nName=snappy\nIsRelative=1\nPath=s.default\n")
    make_places(snap / "s.default" / "places.sqlite")

    profs = bs.get_source("firefox").discover(Env(platform="linux", home=home))
    ids = [p.profile_id for p in profs]
    assert ids[0] == "b.dev"
    assert set(ids) == {"a.default", "b.dev", "snap/s.default"}
    assert bs.find_profile("firefox:snap/s.default", Env(platform="linux", home=home)).name == "snappy"


def test_firefox_macos_and_missing(tmp_path):
    home = tmp_path / "home"
    base = home / "Library" / "Application Support" / "Firefox"
    write(base / "profiles.ini", "[Profile0]\nName=mac\nIsRelative=1\nPath=Profiles/m.default\n")
    make_places(base / "Profiles" / "m.default" / "places.sqlite")
    assert [p.name for p in bs.get_source("firefox").discover(Env(platform="darwin", home=home))] == ["mac"]
    assert bs.get_source("firefox").discover(Env(platform="win32", home=home)) == []   # no appdata
    assert bs.get_source("firefox").discover(Env(platform="linux", home=tmp_path / "none")) == []


def test_firefox_profile_from_path(tmp_path):
    db = tmp_path / "x.default" / "places.sqlite"
    make_places(db)
    src = bs.get_source("firefox")
    assert src.profile_from_path(db).path == db
    assert src.profile_from_path(db.parent).path == db
    assert src.profile_from_path(tmp_path) is None


# ----------------------------------------------------------------- Tor Browser
def test_tor_windows_desktop_and_extra_dirs(tmp_path):
    home = tmp_path / "home"
    install = home / "Desktop" / "Tor Browser"
    prof = install / "Browser" / "TorBrowser" / "Data" / "Browser" / "profile.default"
    make_places(prof / "places.sqlite")
    # user-configured: once as install dir, once as a bare profile dir
    other_install = tmp_path / "USB" / "Tor Browser"
    other_prof = other_install / "Browser" / "TorBrowser" / "Data" / "Browser" / "profile.default"
    make_places(other_prof / "places.sqlite")
    bare = tmp_path / "bare.default"
    make_places(bare / "places.sqlite")

    env = Env(platform="win32", home=home, localappdata=tmp_path / "Local",
              extra_dirs=(other_install, bare, install))   # duplicate install deduped
    profs = bs.get_source("tor").discover(env)
    assert [p.path for p in profs] == [prof / "places.sqlite", other_prof / "places.sqlite",
                                       bare / "places.sqlite"]
    assert all("不保存瀏覽紀錄" in p.note for p in profs)
    assert profs[0].extra["install"] == str(install)

    only = bs.get_source("tor").discover(Env(platform="win32", home=home))
    assert len(only) == 1 and only[0].name == "Tor Browser"
    recs = bs.read_profile(bs.find_profile(only[0].key, Env(platform="win32", home=home)))
    assert recs and all(r.source == "tor" for r in recs)


def test_tor_linux_launcher_and_macos(tmp_path):
    home = tmp_path / "home"
    prof = (home / ".local" / "share" / "torbrowser" / "tbb" / "x86_64" / "tor-browser"
            / "Browser" / "TorBrowser" / "Data" / "Browser" / "profile.default")
    make_places(prof / "places.sqlite")
    assert [p.path for p in bs.get_source("tor").discover(Env(platform="linux", home=home))] == [
        prof / "places.sqlite"]

    mac = home / "Library" / "Application Support" / "TorBrowser-Data" / "Browser" / "abc.default"
    make_places(mac / "places.sqlite")
    assert [p.path for p in bs.get_source("tor").discover(Env(platform="darwin", home=home))] == [
        mac / "places.sqlite"]


def test_tor_profile_from_path(tmp_path):
    install = tmp_path / "Tor Browser"
    prof = install / "Browser" / "TorBrowser" / "Data" / "Browser" / "profile.default"
    make_places(prof / "places.sqlite")
    src = bs.get_source("tor")
    for p in (install, install / "Browser", prof, prof / "places.sqlite"):
        got = src.profile_from_path(p)
        assert got is not None and got.path == prof / "places.sqlite", p
    assert src.profile_from_path(tmp_path / "nothing") is None


# ----------------------------------------------------------------- Firefox JSON backup
def test_firefox_json_backup():
    raw = (FIXTURES / "bookmarks-backup.json").read_bytes()
    fmt = bs.detect_format(raw.decode("utf-8"), raw)
    assert fmt is not None and fmt.id == "firefox_json"
    recs = bs.parse_file(raw)
    m = by_url(recs)
    assert "place:sort=8&maxResults=10" not in m
    gh = m["https://github.com/"]
    assert gh.folder_path == ("Bookmarks Toolbar", "Dev")
    assert gh.root == "toolbar" and gh.tags == ("code", "git") and gh.keyword == "gh"
    assert gh.added_at == T0_ISO
    assert gh.source == "firefox_json"
    assert m["https://news.example.com/"].folder_path == ("Bookmarks Menu",)
    assert m["https://news.example.com/"].tags == ("news",)       # from tagsFolder
    assert m["https://other.example.com/"].folder_path == ("Other Bookmarks",)
    assert m["https://m.example.com/"].root == "mobile"


def test_firefox_json_sniff_does_not_steal_chromium():
    fmt = gecko.FirefoxJsonFormat()
    assert not fmt.sniff('{"roots": {"bookmark_bar": {"children": []}}, "version": 1}')
    assert not fmt.sniff("<!DOCTYPE NETSCAPE-Bookmark-file-1>")
    assert fmt.sniff('{"guid":"root________","type":"text/x-moz-place-container"}')
    with pytest.raises(ImportFormatError):
        fmt.parse('{"type": "text/x-moz-place", "uri": "https://x"}')


def test_firefox_jsonlz4(monkeypatch):
    body = json.dumps({"guid": "root________", "typeCode": 2, "children": [
        {"guid": "toolbar_____", "typeCode": 2, "title": "toolbar", "children": [
            {"typeCode": 1, "title": "X", "uri": "https://x.example/"}]}]}).encode()
    raw = gecko.MOZLZ4_MAGIC + len(body).to_bytes(4, "little") + b"<compressed>"
    fmt = bs.detect_format(bs.decode_bytes(raw), raw)
    assert fmt is not None and fmt.id == "firefox_json"
    try:
        import lz4.block  # noqa: F401
    except ImportError:
        with pytest.raises(ImportFormatError, match="lz4"):
            fmt.parse("", raw)
        return
    import lz4.block
    raw = gecko.MOZLZ4_MAGIC + len(body).to_bytes(4, "little") + lz4.block.compress(
        body, store_size=False)
    assert [r.url for r in bs.parse_file(raw)] == ["https://x.example/"]


# ----------------------------------------------------------------- registry
def test_registry():
    ids = {s.id for s in bs.sources()}
    assert {"firefox", "tor"} <= ids
    assert bs.get_source("firefox").family == "gecko" and bs.get_source("tor").family == "gecko"
    assert "firefox_json" in {f.id for f in bs.formats()}
    chromium = [f for f in bs.formats() if "chromium" in f.id]
    if chromium:
        ff = next(f for f in bs.formats() if f.id == "firefox_json")
        assert all(ff.priority < c.priority for c in chromium)
