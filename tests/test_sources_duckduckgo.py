"""DuckDuckGo adapter: synthetic Core Data store (BookmarksModel 6 -> ZBOOKMARKENTITY)."""
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest

from app.services.bookmark_sources import Env, SourceReadError, get_source, read_profile
from app.services.bookmark_sources.base import ROOT_TOOLBAR
from app.services.bookmark_sources.duckduckgo import core_data_to_iso

T_2024 = (datetime(2024, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
          - datetime(2001, 1, 1, tzinfo=timezone.utc)).total_seconds()

# (pk, parent, order, isFolder, pendingDeletion, stub, title, url, uuid, modifiedAt)
ROWS = [
    (1, None, 0, 1, 0, 0, None, None, "bookmarks_root", None),
    (2, None, 0, 1, 0, 0, None, None, "favorites_root", None),
    (3, None, 0, 1, 0, 0, None, None, "desktop_favorites_root", None),
    (4, 1, 1, 1, 0, 0, "Dev", None, "f-dev", None),
    (5, 4, 0, 0, 0, 0, "Python", "https://python.org/", "b-py", T_2024),
    (6, 1, 0, 0, 0, 0, "DDG", "https://duckduckgo.com/", "b-ddg", None),
    (7, 1, 2, 0, 1, 0, "Gone", "https://deleted.example/", "b-del", None),
    (8, 1, 3, 0, 0, 1, "Stub", None, "b-stub", None),
    (9, 1, 4, 1, 1, 0, "Deleted folder", None, "f-del", None),
    (10, 9, 0, 0, 0, 0, "Inside deleted", "https://x.example/", "b-x", None),
    (11, 4, 1, 0, 0, 0, "JS", "javascript:alert(1)", "b-js", None),
    (12, 4, 2, 1, 0, 0, "a/b", None, "f-slash", None),
    (13, 12, 0, 0, 0, 0, "Slash", "https://slash.example/", "b-sl", None),
    (14, None, 0, 0, 0, 0, "Orphan", "https://orphan.example/", "b-or", None),
]


def make_store(path: Path, rows=ROWS, favorites=((2, 6),)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE ZBOOKMARKENTITY (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER,
            ZISFOLDER INTEGER, ZISPENDINGDELETION INTEGER, ZISSTUB INTEGER, ZPARENT INTEGER,
            Z_FOK_PARENT INTEGER, ZMODIFIEDAT TIMESTAMP, ZLASTCHILDRENPAYLOADRECEIVEDFROMSYNC VARCHAR,
            ZTITLE VARCHAR, ZURL VARCHAR, ZUUID VARCHAR);
        CREATE TABLE Z_1FAVORITES (Z_1FAVORITES INTEGER, Z_1FAVORITEFOLDERS INTEGER,
            Z_FOK_1FAVORITES INTEGER, PRIMARY KEY (Z_1FAVORITES, Z_1FAVORITEFOLDERS));
        CREATE TABLE Z_METADATA (Z_VERSION INTEGER PRIMARY KEY, Z_UUID VARCHAR, Z_PLIST BLOB);
    """)
    con.executemany(
        "INSERT INTO ZBOOKMARKENTITY (Z_PK, ZPARENT, Z_FOK_PARENT, ZISFOLDER, ZISPENDINGDELETION,"
        " ZISSTUB, ZTITLE, ZURL, ZUUID, ZMODIFIEDAT, Z_ENT, Z_OPT) VALUES (?,?,?,?,?,?,?,?,?,?,1,1)",
        rows)
    con.executemany("INSERT INTO Z_1FAVORITES (Z_1FAVORITEFOLDERS, Z_1FAVORITES) VALUES (?, ?)",
                    favorites)
    con.commit()
    con.close()
    return path


def mac_store(home: Path, bundle="com.duckduckgo.macos.browser") -> Path:
    return (home / "Library" / "Containers" / bundle / "Data" / "Library"
            / "Application Support" / "Bookmarks.sqlite")


@pytest.fixture
def src():
    return get_source("duckduckgo")


def test_registered(src):
    assert src.label == "DuckDuckGo"
    assert "匯出" in src.help


def test_core_data_time():
    assert core_data_to_iso(T_2024) == "2024-01-02T03:04:05+00:00"
    assert core_data_to_iso(None) is None


def test_discover_and_read_macos(tmp_path, src):
    make_store(mac_store(tmp_path))
    make_store(mac_store(tmp_path, "com.duckduckgo.mobile.ios"))
    profiles = src.discover(Env(platform="darwin", home=tmp_path))
    assert [p.profile_id for p in profiles] == ["com.duckduckgo.macos.browser",
                                               "com.duckduckgo.mobile.ios"]
    recs = read_profile(profiles[0])
    by_url = {r.url: r for r in recs}
    assert list(by_url) == ["https://duckduckgo.com/", "https://python.org/",
                            "javascript:alert(1)", "https://slash.example/"]   # bookmarklet kept
    ddg, py, _js, sl = by_url.values()
    assert ddg.folder_path == ("Bookmarks",) and ddg.tags == ("favorite",)
    assert py.folder_path == ("Bookmarks", "Dev") and py.tags == ()
    assert py.modified_at == "2024-01-02T03:04:05+00:00" and py.added_at is None
    assert sl.folder == "Bookmarks/Dev/a／b"
    assert all(r.root == ROOT_TOOLBAR and r.source == "duckduckgo" for r in recs)
    assert ddg.profile == "DuckDuckGo"


def test_sidecar_wal_is_copied(tmp_path, src):
    store = make_store(mac_store(tmp_path))
    con = sqlite3.connect(store)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA wal_autocheckpoint=0")
    con.execute("INSERT INTO ZBOOKMARKENTITY (Z_PK, ZPARENT, ZISFOLDER, ZTITLE, ZURL, ZUUID)"
                " VALUES (99, 1, 0, 'WAL', 'https://wal.example/', 'b-wal')")
    con.commit()
    try:
        assert Path(str(store) + "-wal").exists()
        recs = src.read(src.discover(Env(platform="darwin", home=tmp_path))[0])
        assert "https://wal.example/" in {r.url for r in recs}
    finally:
        con.close()


def test_not_installed(tmp_path, src):
    assert src.discover(Env(platform="darwin", home=tmp_path)) == []
    assert src.discover(Env(platform="win32", home=tmp_path, localappdata=tmp_path)) == []
    assert src.discover(Env(platform="linux", home=tmp_path)) == []


def test_windows_unknown_format_not_offered(tmp_path, src):
    local = tmp_path / "Local"
    db = local / "Packages" / "DuckDuckGo.DesktopBrowser_ya2fgkz3nks94" / "LocalState" / "browser-v1.db"
    db.parent.mkdir(parents=True)
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE something_else (id INTEGER)")
    con.close()
    assert src.discover(Env(platform="win32", home=tmp_path, localappdata=local)) == []


def test_windows_recognised_store(tmp_path, src):
    local = tmp_path / "Local"
    db = make_store(local / "Packages" / "DuckDuckGo.DesktopBrowser_abc" / "LocalState"
                    / "browser-v1.db")
    profiles = src.discover(Env(platform="win32", home=tmp_path, localappdata=local))
    assert len(profiles) == 1 and profiles[0].path == db
    assert len(read_profile(profiles[0])) == 4


def test_profile_from_path(tmp_path, src):
    store = make_store(tmp_path / "copy" / "Bookmarks.sqlite")
    assert src.profile_from_path(store).path == store
    assert src.profile_from_path(store.parent).path == store
    (tmp_path / "junk.sqlite").write_text("not sqlite")
    assert src.profile_from_path(tmp_path / "junk.sqlite") is None
    assert src.profile_from_path(tmp_path / "missing") is None


def test_extra_dirs(tmp_path, src):
    store = make_store(tmp_path / "backup" / "Bookmarks.sqlite")
    profiles = src.discover(Env(platform="linux", home=tmp_path,
                                extra_dirs=(store.parent,)))
    assert [p.path for p in profiles] == [store]


def test_read_errors(tmp_path, src):
    store = make_store(mac_store(tmp_path))
    profile = src.discover(Env(platform="darwin", home=tmp_path))[0]
    store.write_bytes(b"garbage" * 100)
    with pytest.raises(SourceReadError):
        src.read(profile)
    store.unlink()
    with pytest.raises(SourceReadError):
        src.read(profile)


def test_missing_optional_columns(tmp_path, src):
    db = tmp_path / "Bookmarks.sqlite"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE ZBOOKMARKENTITY (Z_PK INTEGER PRIMARY KEY, ZPARENT INTEGER,"
                " ZISFOLDER INTEGER, ZTITLE VARCHAR, ZURL VARCHAR, ZUUID VARCHAR)")
    con.executemany("INSERT INTO ZBOOKMARKENTITY VALUES (?,?,?,?,?,?)", [
        (1, None, 1, None, None, "bookmarks_root"),
        (2, 1, 0, "A", "https://a.example/", "a")])
    con.commit()
    con.close()
    recs = src.read(src.profile_from_path(db))
    assert [(r.url, r.folder_path) for r in recs] == [("https://a.example/", ("Bookmarks",))]
