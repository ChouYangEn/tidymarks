"""One bookmark per URL + bookmark_locations: migration, incremental import,
missing / reappear, replace mode, bookmarklets, filters, backup roundtrip."""
import json
import sqlite3
from pathlib import Path

import pytest

from app import db as dbmod
from app.services import export_io as xio
from app.services import history, locations, tags
from app.services.bookmark_sources import base

T0 = "2024-01-01T00:00:00+00:00"
T1 = "2024-02-01T00:00:00+00:00"
T2 = "2024-03-01T00:00:00+00:00"


# ----------------------------------------------------------------- migration
OLD_SCHEMA = """
CREATE TABLE bookmarks (id INTEGER PRIMARY KEY AUTOINCREMENT, url TEXT NOT NULL, title TEXT, folder TEXT,
  account TEXT, added_at TEXT, modified_at TEXT, page_summary TEXT, created_at TEXT NOT NULL, UNIQUE(url, account));
CREATE TABLE tags (bookmark_id INTEGER NOT NULL REFERENCES bookmarks(id) ON DELETE CASCADE, dim_key TEXT NOT NULL,
  value TEXT NOT NULL, source TEXT NOT NULL DEFAULT 'manual', confidence REAL, updated_at TEXT NOT NULL,
  rule_id TEXT, locked INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (bookmark_id, dim_key));
CREATE TABLE change_batches (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, actor TEXT NOT NULL,
  title TEXT NOT NULL, job_id TEXT, count INTEGER NOT NULL DEFAULT 0, note TEXT);
CREATE TABLE change_log (id INTEGER PRIMARY KEY AUTOINCREMENT,
  batch_id INTEGER NOT NULL REFERENCES change_batches(id) ON DELETE CASCADE, ts TEXT NOT NULL, kind TEXT NOT NULL,
  bookmark_id INTEGER, dim_key TEXT,
  old_value TEXT, old_source TEXT, old_locked INTEGER, old_rule_id TEXT, old_confidence REAL,
  new_value TEXT, new_source TEXT, new_locked INTEGER, new_rule_id TEXT, new_confidence REAL, reverted_by INTEGER);
"""


def _old_db(path):
    conn = sqlite3.connect(path)
    conn.executescript(OLD_SCHEMA)
    rows = [
        (1, "https://a.example/", "A", "Bar/F1", "acc1", T0),
        (2, "https://a.example/", "", "Bar/F2", "acc2", T1),           # same URL, other account
        (3, "https://b.example", "B", "", "acc1", T0),                  # no-path spelling ...
        (4, "https://b.example/", "B slash", "X", "acc1", T1),         # ... same URL with "/"
        (5, "https://c.example/x", "C", "G", "acc1", T0),
        (6, "https://c.example/x/", "C2", "G", "acc1", T0),            # different path: NOT merged
    ]
    for r in rows:
        conn.execute("INSERT INTO bookmarks(id, url, title, folder, account, created_at) VALUES (?,?,?,?,?,?)", r)
    conn.execute("UPDATE sqlite_sequence SET seq=20 WHERE name='bookmarks'")   # ids 7..20 were deleted
    conn.executemany("INSERT INTO tags VALUES (?,?,?,?,?,?,?,?)", [
        (1, "topic", "設計", "ai", 0.5, T2, None, 0),
        (2, "topic", "程式開發", "manual", None, T0, None, 1),       # locked manual beats newer ai
        (1, "intent", "常用工具", "manual", None, T0, None, 1),
        (2, "intent", "稍後閱讀", "ai", 0.9, T2, None, 0),           # keep 1's (locked)
        (2, "lang", "中文", "rule", None, T0, "r1", 0),              # only on the loser -> moved
        (3, "topic", "其他", "ai", 0.1, T0, None, 0),
        (4, "topic", "設計", "ai", 0.2, T1, None, 0),                # tie on lock+source: newer wins
    ])
    conn.execute("INSERT INTO change_batches(id, ts, actor, title, count) VALUES (1, ?, 'ai_job', 'AI', 1)", (T1,))
    conn.execute("INSERT INTO change_log(batch_id, ts, kind, bookmark_id, dim_key, new_value, new_source, "
                 "new_locked) VALUES (1, ?, 'tag', 2, 'intent', '稍後閱讀', 'ai', 0)", (T1,))
    conn.commit()
    conn.close()


def test_migration_merges_and_keeps_everything(tmp_path):
    path = str(tmp_path / "old.db")
    _old_db(path)
    dbmod.init_db(path)
    baks = list(tmp_path.glob("old.db-bak-*"))
    assert len(baks) == 1
    with sqlite3.connect(baks[0]) as b:   # the backup is the untouched old database
        assert b.execute("SELECT COUNT(*) FROM bookmarks").fetchone()[0] == 6
    c = dbmod.connect(path)
    assert [r[0] for r in c.execute("SELECT id FROM bookmarks ORDER BY id")] == [1, 3, 5, 6]
    a = c.execute("SELECT * FROM bookmarks WHERE id=1").fetchone()
    assert a["title"] == "A" and a["folder"] == "Bar/F1" and a["account"] == "acc1"   # primary kept
    locs = locations.locations_for(c, [1, 3])
    assert {(l["account"], l["folder"]) for l in locs[1]} == {("acc1", "Bar/F1"), ("acc2", "Bar/F2")}
    assert {(l["account"], l["folder"]) for l in locs[3]} == {("acc1", ""), ("acc1", "X")}
    assert all(l["source_key"].startswith("legacy:") for l in locs[1])
    t = tags.get_tags(c)
    assert t[1]["topic"]["value"] == "程式開發" and t[1]["topic"]["locked"] is True
    assert t[1]["intent"]["value"] == "常用工具"
    assert t[1]["lang"]["value"] == "中文" and t[1]["lang"]["rule_id"] == "r1"
    assert t[3]["topic"]["value"] == "設計"
    # the merge is one visible history batch; old history of the loser now points at the survivor
    mb = c.execute("SELECT * FROM change_batches WHERE actor='merge'").fetchall()
    assert len(mb) == 1 and "2 筆" in mb[0]["title"]
    assert c.execute("SELECT bookmark_id FROM change_log WHERE batch_id=1").fetchone()[0] == 1
    deleted = c.execute("SELECT bookmark_id FROM change_log WHERE batch_id=? AND kind='bookmark'",
                        (mb[0]["id"],)).fetchall()
    assert sorted(r[0] for r in deleted) == [2, 4]
    # restoring a merged-away bookmark is refused (its URL lives in #1 now), not a crash
    plan = history.plan_restore(c, batch_id=mb[0]["id"])
    assert all(e["status"] == "missing" for e in plan["entries"] if e["kind"] == "bookmark")
    # UNIQUE(url) now, the AUTOINCREMENT counter survived, FKs still cascade
    with pytest.raises(sqlite3.IntegrityError):
        c.execute("INSERT INTO bookmarks(url, account, created_at) VALUES ('https://a.example/', 'zzz', 'x')")
    new = c.execute("INSERT INTO bookmarks(url, created_at) VALUES ('https://new.example/', 'x')").lastrowid
    assert new == 21
    c.execute("DELETE FROM bookmarks WHERE id=1")
    assert c.execute("SELECT COUNT(*) FROM tags WHERE bookmark_id=1").fetchone()[0] == 0
    assert c.execute("SELECT COUNT(*) FROM bookmark_locations WHERE bookmark_id=1").fetchone()[0] == 0
    c.rollback()
    c.close()
    # idempotent: a second start changes nothing and makes no new backup
    dbmod.init_db(path)
    assert len(list(tmp_path.glob("old.db-bak-*"))) == 1
    c = dbmod.connect(path)
    assert c.execute("SELECT COUNT(*) FROM change_batches WHERE actor='merge'").fetchone()[0] == 1
    assert c.execute("SELECT COUNT(*) FROM bookmarks").fetchone()[0] == 4
    c.close()


def test_migration_without_duplicates_and_empty_db(tmp_path):
    path = str(tmp_path / "old.db")
    conn = sqlite3.connect(path)
    conn.executescript(OLD_SCHEMA)
    conn.commit()
    conn.close()
    dbmod.init_db(path)
    assert not list(tmp_path.glob("old.db-bak-*"))      # nothing to protect
    c = dbmod.connect(path)
    assert not locations.needs_migration(c)
    c.close()


# ----------------------------------------------------------------- import
@pytest.fixture
def conn(app):
    c = dbmod.connect(app.config["DATABASE"])
    yield c
    c.close()


def _items(*specs):
    return [{"url": u, "title": t, "folder": f} for u, t, f in specs]


def test_incremental_import_missing_and_reappear(conn):
    key = "chrome:Default"
    c = locations.import_items(conn, _items(("https://a/", "A", "Bar"), ("https://b/", "B", "Bar"),
                                            ("https://a/", "A again", "Bar/Dup")),
                               "me", source_key=key, full_scan=True)
    assert c == {"inserted": 2, "new_locations": 1, "existing": 1, "missing": 0, "reappeared": 0}
    aid = locations.find_bookmark_id(conn, "https://a")       # "https://a" == "https://a/"
    tags.set_tag(conn, aid, "topic", "設計", source="manual", locked=True)
    conn.execute("UPDATE bookmarks SET title='我改的' WHERE id=?", (aid,))
    conn.commit()
    # next scan: b deleted in the browser, a moved from Bar/Dup to Other; title / tags untouched
    c = locations.import_items(conn, _items(("https://a/", "A new", "Bar"), ("https://a/", "A", "Other")),
                               "me", source_key=key, full_scan=True)
    assert c["inserted"] == 0 and c["new_locations"] == 1 and c["missing"] == 2
    assert conn.execute("SELECT title FROM bookmarks WHERE id=?", (aid,)).fetchone()[0] == "我改的"
    assert tags.get_tags(conn, [aid])[aid]["topic"]["value"] == "設計"
    assert conn.execute("SELECT COUNT(*) FROM bookmarks").fetchone()[0] == 2     # nothing is deleted
    miss = {(r[0], r[1]) for r in conn.execute(
        "SELECT b.url, l.folder FROM bookmark_locations l JOIN bookmarks b ON b.id=l.bookmark_id "
        "WHERE l.missing_since IS NOT NULL")}
    assert miss == {("https://a/", "Bar/Dup"), ("https://b/", "Bar")}
    # another source never touches chrome's locations; uploads never mark missing
    locations.import_items(conn, _items(("https://z/", "Z", "")), "", source_key="upload:x.html")
    assert conn.execute("SELECT COUNT(*) FROM bookmark_locations WHERE missing_since IS NOT NULL").fetchone()[0] == 2
    # b comes back
    c = locations.import_items(conn, _items(("https://a/", "A", "Bar"), ("https://a/", "A", "Other"),
                                            ("https://b/", "B", "Bar")), "me", source_key=key, full_scan=True)
    assert c["reappeared"] == 1 and c["missing"] == 0
    assert conn.execute("SELECT COUNT(*) FROM bookmark_locations WHERE missing_since IS NOT NULL").fetchone()[0] == 1


def test_same_url_other_account_is_one_bookmark(conn):
    locations.import_items(conn, _items(("https://a/", "A", "Bar")), "alice", source_key="chrome:P1")
    c = locations.import_items(conn, _items(("https://a/", "A", "Work")), "bob", source_key="edge:Default")
    assert c["inserted"] == 0 and c["new_locations"] == 1
    bid = locations.find_bookmark_id(conn, "https://a/")
    assert {l["account"] for l in locations.locations_for(conn, [bid])[bid]} == {"alice", "bob"}
    f = locations.attach_fields(conn, conn.execute("SELECT * FROM bookmarks").fetchall())[0]
    assert f["folders"] == ["Bar", "Work"] and f["accounts"] == ["alice", "bob"]
    from app.services import rules
    fields = rules.extract_fields(f)
    assert rules.evaluate({"field": "account", "op": "equals", "value": "bob"}, fields)
    assert rules.evaluate({"field": "folder", "op": "folder_under", "value": "Work"}, fields)


def test_legacy_location_is_claimed(conn):
    bid = conn.execute("INSERT INTO bookmarks(url, title, folder, account, created_at) "
                       "VALUES ('https://a/', 'A', 'Bar', 'me', ?)", (T0,)).lastrowid
    locations.add_implicit_location(conn, bid, account="me", folder="Bar", ts=T0)
    c = locations.import_items(conn, _items(("https://a/", "A", "Bar")), "me", source_key="chrome:Default",
                               full_scan=True)
    assert c["new_locations"] == 0
    assert [l["source_key"] for l in locations.locations_for(conn, [bid])[bid]] == ["chrome:Default"]


# ----------------------------------------------------------------- web: filters, bookmarklets
def _paste(client, account, links):
    body = "".join(f'<DT><A HREF="{u}">{t}</A>' for u, t in links)
    html = f'<!DOCTYPE NETSCAPE-Bookmark-file-1><DL><p><DT><H3>{account}夾</H3><DL><p>{body}</DL><p></DL><p>'
    return client.post("/import", data={"account": account, "raw": html}, follow_redirects=True)


def test_filters_match_any_location(client):
    _paste(client, "a@x", [("https://one/", "One"), ("https://two/", "Two")])
    r = _paste(client, "b@x", [("https://one/", "One")])
    assert "新增書籤 0 筆，新增位置 1 處，已存在 1 筆" in r.get_data(as_text=True)
    j = client.get("/api/table").get_json()
    assert j["total"] == 2
    assert client.get("/api/table?account=b@x").get_json()["total"] == 1
    assert client.get("/api/table?folder=b@x夾").get_json()["total"] == 1
    assert client.get("/api/table?q=b@x夾").get_json()["total"] == 1
    assert client.get("/api/table?loc=multi").get_json()["total"] == 1
    assert client.get("/api/table?loc=missing").get_json()["total"] == 0
    html = client.get("/").get_data(as_text=True)
    assert "另有 1 處" in html and 'value="b@x"' in html


def test_bookmarklet_kept_but_never_linked(client):
    _paste(client, "", [("javascript:alert(document.cookie)", "Evil"), ("https://ok/", "OK")])
    rows = client.get("/api/table?loc=bookmarklet").get_json()["rows"]
    assert [r["url"] for r in rows] == ["javascript:alert(document.cookie)"]
    html = client.get("/").get_data(as_text=True)
    assert 'href="javascript:' not in html.lower() and "小書籤" in html
    assert 'href="https://ok/"' in html
    for path in ("/clusters", "/history"):
        assert 'href="javascript:' not in client.get(path).get_data(as_text=True).lower()
    assert not locations.is_openable(" javascript:x") and locations.is_openable("https://a")
    # still dropped: place:, about:, chrome:, data:
    for bad in ("place:sort=8", "about:blank", "chrome://settings", "data:text/html,x"):
        assert base.normalize(base.BookmarkRecord(url=bad)) is None


# ----------------------------------------------------------------- replace mode
class _Fake(base.BrowserSource):
    id = "test_loc_fake"
    label = "Loc Fake"

    def discover(self, env):
        return [p for p in (self.profile_from_path(Path(d) / "loc.json") for d in env.extra_dirs) if p]

    def profile_from_path(self, path):
        path = Path(path)
        if path.name != "loc.json" or not path.is_file():
            return None
        return base.Profile(self.id, "P", "P", path, account_hint="me")

    def read(self, profile):
        return [base.BookmarkRecord(url=u, title=t, folder_path=tuple(f))
                for u, t, f in json.loads(Path(profile.path).read_text(encoding="utf-8"))]


@pytest.fixture
def fake_profile(tmp_path, monkeypatch):
    base.register_source(_Fake)
    d = tmp_path / "prof"
    d.mkdir()
    monkeypatch.setenv("BOOKMARK_SOURCE_DIRS", str(d))
    yield d / "loc.json"
    base._SOURCES.pop(_Fake.id, None)


def test_api_add_marks_missing_and_replace_is_restorable(app, client, fake_profile):
    fake_profile.write_text(json.dumps([["https://a/", "A", ["Bar"]], ["https://b/", "B", ["Bar"]]]),
                            encoding="utf-8")
    _paste(client, "", [("https://old/", "Old")])
    old_id = client.get("/api/table?q=old").get_json()["rows"][0]["id"]
    client.post("/api/table/tag", json={"bookmark_id": old_id, "dim_key": "topic", "value": "設計"})
    r = client.post("/api/import/local", json={"profiles": ["test_loc_fake:P"]}).get_json()
    assert r["totals"]["inserted"] == 2 and r["results"][0]["missing"] == 0
    fake_profile.write_text(json.dumps([["https://a/", "A", ["Bar"]]]), encoding="utf-8")
    r = client.post("/api/import/local", json={"profiles": ["test_loc_fake:P"], "mode": "add"}).get_json()
    assert r["totals"]["missing"] == 1 and r["totals"]["existing"] == 1
    assert client.get("/api/table?loc=missing").get_json()["total"] == 1
    assert client.get("/api/table").get_json()["total"] == 3            # nothing deleted

    assert client.post("/api/import/local", json={"profiles": ["test_loc_fake:P"],
                                                  "mode": "zzz"}).status_code == 400
    prev = client.post("/api/import/local", json={"profiles": ["test_loc_fake:P"], "mode": "replace",
                                                  "preview": True}).get_json()
    assert prev["current_bookmarks"] == 3 and client.get("/api/table").get_json()["total"] == 3
    r = client.post("/api/import/local", json={"profiles": ["test_loc_fake:P"], "mode": "replace"}).get_json()
    assert r["deleted"] == 3 and r["totals"]["inserted"] == 1 and r["batch_id"]
    urls = [x["url"] for x in client.get("/api/table").get_json()["rows"]]
    assert urls == ["https://a/"]
    # undo the whole replace from 變更紀錄: old bookmarks, tags and locations come back
    pv = client.post("/api/history/restore/preview", json={"batch_id": r["batch_id"]}).get_json()
    assert pv["counts"].get("ok") == 4 and not pv["counts"].get("missing")
    res = client.post("/api/history/restore", json={"batch_id": r["batch_id"]}).get_json()
    assert res["restored"] == 4
    rows = client.get("/api/table?page_size=100").get_json()["rows"]
    assert sorted(x["url"] for x in rows) == ["https://a/", "https://b/", "https://old/"]
    old = next(x for x in rows if x["url"] == "https://old/")
    assert old["id"] == old_id and old["tags"]["topic"]["value"] == "設計"
    assert client.get("/api/table?loc=missing").get_json()["total"] == 1   # b's missing flag restored


def test_replace_refuses_when_a_profile_fails(app, client, fake_profile):
    _paste(client, "", [("https://keep/", "Keep")])
    r = client.post("/api/import/local", json={"profiles": ["test_loc_fake:nope"], "mode": "replace"})
    assert r.status_code == 400 and "沒有做任何變更" in r.get_json()["error"]
    assert client.get("/api/table").get_json()["total"] == 1


# ----------------------------------------------------------------- backup / history
def test_backup_roundtrip_keeps_locations(conn):
    locations.import_items(conn, _items(("https://a/", "A", "Bar")), "alice", source_key="chrome:P1",
                           full_scan=True)
    locations.import_items(conn, _items(("https://a/", "A", "Work")), "bob", source_key="edge:D")
    locations.import_items(conn, [], "alice", source_key="chrome:P1", full_scan=True)   # -> missing
    data = json.loads(json.dumps(xio.make_backup(conn, {"dimensions": []})))
    assert len(data["bookmarks"][0]["locations"]) == 2
    xio.restore_backup_replace(conn, data)
    bid = conn.execute("SELECT id FROM bookmarks").fetchone()[0]
    locs = locations.locations_for(conn, [bid])[bid]
    assert {(l["source_key"], l["folder"], bool(l["missing_since"])) for l in locs} == {
        ("chrome:P1", "Bar", True), ("edge:D", "Work", False)}


def test_old_backup_without_locations_and_duplicate_urls(conn):
    data = {"format": xio.BACKUP_FORMAT, "version": 1, "bookmarks": [
        {"id": 1, "url": "https://a/", "title": "A", "folder": "F1", "account": "acc1",
         "tags": {"topic": {"value": "設計", "source": "ai", "updated_at": T0}}},
        {"id": 2, "url": "https://a/", "title": "A", "folder": "F2", "account": "acc2",
         "tags": {"topic": {"value": "程式開發", "source": "manual", "locked": True}}},
    ]}
    res = xio.restore_backup_replace(conn, data)
    assert res["bookmarks"] == 1 and res["merged"] == 1
    locs = locations.locations_for(conn, [1])[1]
    assert {(l["account"], l["folder"]) for l in locs} == {("acc1", "F1"), ("acc2", "F2")}
    assert tags.get_tags(conn, [1])[1]["topic"]["value"] == "程式開發"


def test_delete_and_restore_bookmark_keeps_locations(conn):
    locations.import_items(conn, _items(("https://a/", "A", "Bar"), ("https://a/", "A", "Dev")), "me",
                           source_key="chrome:P1")
    bid = locations.find_bookmark_id(conn, "https://a/")
    with history.batch(conn, "delete", "刪除") as b:
        history.delete_bookmarks(conn, [bid])
    conn.commit()
    assert conn.execute("SELECT COUNT(*) FROM bookmark_locations").fetchone()[0] == 0
    history.restore(conn, batch_id=b)
    assert {l["folder"] for l in locations.locations_for(conn, [bid])[bid]} == {"Bar", "Dev"}
