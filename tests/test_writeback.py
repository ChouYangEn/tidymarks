"""Write organised bookmarks back to a browser profile (services/browser_writeback.py).

Every browser profile here is fake (built in tmp_path); the real machine is never touched.
"""
import hashlib
import json
from pathlib import Path

import pytest

from app.blueprints import exporter
from app.db import connect, now_iso
from app.services import bookmark_sources as bsrc
from app.services import browser_writeback as wb
from app.services.bookmark_sources.base import Env

T_ADD = "13300000000000000"      # WebKit µs (2022-06-20)


# ------------------------------------------------------------------ fixtures
def url(i, name, href, **kw):
    return dict({"date_added": T_ADD, "date_last_used": "0", "guid": f"00000000-0000-4000-8000-{i:012d}",
                 "id": str(i), "name": name, "type": "url", "url": href}, **kw)


def folder(i, name, children, **kw):
    return dict({"children": children, "date_added": T_ADD, "date_last_used": "0",
                 "date_modified": T_ADD, "guid": f"00000000-0000-4000-9000-{i:012d}",
                 "id": str(i), "name": name, "type": "folder"}, **kw)


def chrome_doc(sync=False, extra_root=False):
    roots = {
        "bookmark_bar": folder(1, "Bookmarks bar", [
            folder(10, "Old", [url(11, "Python", "https://python.org/")]),
            url(12, "Keep me", "https://keep.example/"),
        ], guid=wb.CHROMIUM_ROOT_UUIDS["bookmark_bar"]),
        "other": folder(2, "Other bookmarks", [
            url(13, "Python again", "https://python.org/"),
            url(14, "Figma", "https://figma.com/"),
        ], guid=wb.CHROMIUM_ROOT_UUIDS["other"]),
        "synced": folder(3, "Mobile bookmarks", [], guid=wb.CHROMIUM_ROOT_UUIDS["synced"]),
    }
    if extra_root:
        roots["workspaces_v2"] = folder(4, "Workspaces", [url(15, "WS", "https://ws.example/")])
    doc = {"roots": roots, "version": 1}
    if sync:
        doc["sync_metadata"] = "AAAA"
    doc["checksum"] = wb.chromium_checksums(roots)[0]
    return doc


def make_chrome(tmp_path, doc=None, *, encrypted=False, account=None):
    env = Env(platform="win32", home=tmp_path / "home", appdata=tmp_path / "Roaming",
              localappdata=tmp_path / "Local")
    d = tmp_path / "Local" / "Google" / "Chrome" / "User Data" / "Default"
    d.mkdir(parents=True)
    (d / "Bookmarks").write_text(json.dumps(doc or chrome_doc(), ensure_ascii=False, indent=3),
                                 encoding="utf-8")
    if encrypted:
        (d / "EncryptedBookmarks2").write_bytes(b"v10-encrypted-blob")
    if account is not None:
        (d / "AccountBookmarks").write_text(json.dumps(account), encoding="utf-8")
    return env, d


def load(p: Path):
    return json.loads(p.read_text(encoding="utf-8"))


def flat(doc):
    entries, folders = wb.chromium_doc_flat(doc)
    return sorted((k, "/".join(p), u, t) for k, p, u, t in entries), folders


def all_nodes(doc):
    out = []

    def walk(n):
        out.append(n)
        for c in n.get("children") or []:
            walk(c)
    for r in doc["roots"].values():
        if isinstance(r, dict):
            walk(r)
    return out


def assert_valid(doc):
    """What Chromium's BookmarkCodec needs: version 1, the 3 roots, unique ids/guids, checksum."""
    assert doc["version"] == 1
    assert {"bookmark_bar", "other", "synced"} <= set(doc["roots"])
    nodes = all_nodes(doc)
    ids = [n["id"] for n in nodes]
    guids = [n["guid"] for n in nodes]
    assert len(set(ids)) == len(ids) and all(int(i) > 0 for i in ids)
    assert len(set(guids)) == len(guids)
    for n in nodes:
        assert n["type"] in ("url", "folder")
        assert n["date_added"].isdigit()
    assert doc["checksum"] == wb.chromium_checksums(doc["roots"])[0]
    assert "sync_metadata" not in doc


def tree_from(rows, **kw):
    """rows: (title, url, folder)."""
    recs = [{"id": i + 1, "title": t, "url": u, "folder": f, "tags": {},
             "added_at": "2024-01-02T00:00:00+00:00"} for i, (t, u, f) in enumerate(rows)]
    return wb.build_desired(recs, **kw)


@pytest.fixture
def closed(monkeypatch):
    monkeypatch.setattr(wb, "is_browser_running", lambda source_id: False)


# ------------------------------------------------------------------ checksum
def test_checksum_matches_chromium_algorithm():
    """BookmarkCodec: pre-order over bookmark_bar, other, synced; folder = id + UTF-16LE title +
    "folder"; url = id + UTF-16LE title + "url" + url (bookmark_codec.cc UpdateChecksumWith*)."""
    roots = {"bookmark_bar": folder(1, "書籤列", [url(4, "A 範例", "https://a.example/?q=1")]),
             "other": folder(2, "Other bookmarks", [folder(5, "F", [])]),
             "synced": folder(3, "Mobile bookmarks", [])}
    u16 = lambda s: s.encode("utf-16-le")  # noqa: E731
    stream = (b"1" + u16("書籤列") + b"folder" + b"4" + u16("A 範例") + b"url"
              + b"https://a.example/?q=1" + b"2" + u16("Other bookmarks") + b"folder"
              + b"5" + u16("F") + b"folder" + b"3" + u16("Mobile bookmarks") + b"folder")
    md5, sha = wb.chromium_checksums(roots)
    assert md5 == hashlib.md5(stream).hexdigest()
    assert sha == hashlib.sha256(stream).hexdigest()
    assert md5 == "8f068622343402ca487ea6aececb047a"     # fixed sample


def test_checksum_includes_extra_roots_after_known_ones():
    doc = chrome_doc(extra_root=True)
    roots = dict(doc["roots"])
    reordered = {"workspaces_v2": roots.pop("workspaces_v2"), **roots}
    assert wb.chromium_checksums(reordered)[0] == doc["checksum"]


def test_webkit_time():
    assert wb.webkit_us("1970-01-01T00:00:00+00:00") == str(11644473600 * 10**6)
    assert wb.webkit_us("2024-01-02T00:00:00Z") == str((1704153600 + 11644473600) * 10**6)


# ------------------------------------------------------------------ desired tree
def test_build_desired_folders_maps_roots_and_unpatches_slash():
    tree = tree_from([("Py", "https://python.org/", "Bookmarks bar/Dev/A／B"),
                      ("FF", "https://ff.example/", "Bookmarks Menu/X"),
                      ("Loose", "https://loose.example/", "Imported/Z"),
                      ("NoFolder", "https://nf.example/", "")])
    entries, _ = wb.desired_flat(tree)
    got = {(k, p, u) for k, p, u, _ in entries}
    assert ("toolbar", ("Dev", "A/B"), "https://python.org/") in got
    assert ("menu", ("X",), "https://ff.example/") in got
    assert ("other", ("Imported", "Z"), "https://loose.example/") in got
    assert ("other", (), "https://nf.example/") in got


def test_build_desired_root_kinds_from_locations_and_top_folder():
    recs = [{"id": 7, "title": "A", "url": "https://a/", "folder": "我的最愛列/Dev", "tags": {}}]
    tree = wb.build_desired(recs, root_kinds={7: "toolbar"})
    assert list(tree) == ["toolbar"] and "Dev" in tree["toolbar"].children
    tree = wb.build_desired(recs, top_folder="整理好", target_root="toolbar")
    entries, _ = wb.desired_flat(tree)
    assert entries == [("toolbar", ("整理好", "我的最愛列", "Dev"), "https://a/", "A")]


def test_build_desired_tags_layout():
    schema = {"dimensions": [{"key": "topic", "question": "q", "multi": False,
                              "categories": [{"name": "程式"}, {"name": "設計"}]}]}
    recs = [{"id": 1, "title": "Py", "url": "https://python.org/", "folder": "Bar",
             "tags": {"topic": {"values": ["程式"]}}},
            {"id": 2, "title": "N", "url": "https://n/", "folder": "", "tags": {}}]
    tree = wb.build_desired(recs, layout="tags", schema=schema, dims=["topic"],
                            top_folder="依標籤", target_root="toolbar")
    entries, _ = wb.desired_flat(tree)
    assert ("toolbar", ("依標籤", "程式"), "https://python.org/", "Py") in entries
    assert ("toolbar", ("依標籤", "未分類"), "https://n/", "N") in entries


# ------------------------------------------------------------------ chromium merge / replace
def test_merge_moves_dedupes_prunes_and_leaves_the_rest(tmp_path, closed):
    env, d = make_chrome(tmp_path)
    prof = bsrc.find_profile("chrome:Default", env)
    st = wb.strategy_for(prof)
    assert st.direct
    tree = tree_from([("Python 官網", "https://python.org/", "Bookmarks bar/Dev"),
                      ("New one", "https://new.example/", "Other bookmarks/Later")])
    pre = st.preview(prof, tree, "merge", {})
    s = pre["stats"]
    assert s["add"] == 1 and s["move"] == 1 and s["remove"] == 1   # the 2nd python.org copy
    assert s["folders_add"] == 2 and s["folders_remove"] == 1       # Dev, Later / Old emptied
    assert load(d / "Bookmarks") == chrome_doc()                     # preview never writes

    res = st.apply(prof, tree, "merge", {}, tmp_path / "bk")
    doc = load(d / "Bookmarks")
    assert_valid(doc)
    entries, folders = flat(doc)
    assert entries == sorted([
        ("toolbar", "Dev", "https://python.org/", "Python 官網"),
        ("toolbar", "", "https://keep.example/", "Keep me"),
        ("other", "", "https://figma.com/", "Figma"),
        ("other", "Later", "https://new.example/", "New one")])
    assert ("toolbar", ("Old",)) not in folders
    moved = next(n for n in all_nodes(doc) if n.get("url") == "https://python.org/")
    assert moved["guid"] == "00000000-0000-4000-8000-000000000011"   # same node, moved
    new = next(n for n in all_nodes(doc) if n.get("url") == "https://new.example/")
    assert int(new["id"]) > 14 and new["date_added"] == wb.webkit_us("2024-01-02T00:00:00+00:00")
    assert res["backup"]["files"] == ["Bookmarks"]


def test_merge_options_keep_copies_and_empty_folders(tmp_path, closed):
    env, d = make_chrome(tmp_path)
    prof = bsrc.find_profile("chrome:Default", env)
    tree = tree_from([("Python", "https://python.org/", "Bookmarks bar/Dev")])
    wb.strategy_for(prof).apply(prof, tree, "merge", {"dedupe": False, "prune_empty": False},
                                tmp_path / "bk")
    doc = load(d / "Bookmarks")
    assert_valid(doc)
    entries, folders = flat(doc)
    assert sum(1 for e in entries if e[2] == "https://python.org/") == 2
    assert ("toolbar", ("Old",)) in folders


def test_replace_makes_exact_tree_and_reuses_nodes(tmp_path, closed):
    env, d = make_chrome(tmp_path, chrome_doc(sync=True, extra_root=True))
    prof = bsrc.find_profile("chrome:Default", env)
    st = wb.strategy_for(prof)
    tree = tree_from([("Python", "https://python.org/", "Bookmarks bar/Old"),
                      ("JS", "javascript:alert(1)", "Bookmarks bar"),
                      ("New", "https://new.example/", "Other bookmarks/X")])
    pre = st.preview(prof, tree, "replace", {})
    assert pre["synced"] and any("同步" in w for w in pre["warnings"])
    assert pre["stats"]["remove"] == 3 and pre["stats"]["add"] == 2
    st.apply(prof, tree, "replace", {}, tmp_path / "bk")
    doc = load(d / "Bookmarks")
    assert_valid(doc)
    entries, folders = flat(doc)
    assert entries == sorted([("toolbar", "Old", "https://python.org/", "Python"),
                              ("toolbar", "", "javascript:alert(1)", "JS"),
                              ("other", "X", "https://new.example/", "New")])
    assert folders == {("toolbar", ("Old",)), ("other", ("X",))}
    py = next(n for n in all_nodes(doc) if n.get("url") == "https://python.org/")
    old_folder = next(n for n in all_nodes(doc) if n.get("name") == "Old")
    assert py["guid"].endswith("000000000011") and old_folder["guid"].endswith("000000000010")
    assert doc["roots"]["bookmark_bar"]["guid"] == wb.CHROMIUM_ROOT_UUIDS["bookmark_bar"]
    # Edge's extra root survives untouched and is part of the checksum
    assert doc["roots"]["workspaces_v2"]["children"][0]["url"] == "https://ws.example/"
    # and the importer reads our file back
    recs = bsrc.read_profile(prof)
    assert {r.url for r in recs} >= {"https://python.org/", "https://new.example/"}


def test_written_file_parses_with_chromium_format(tmp_path, closed):
    env, d = make_chrome(tmp_path)
    prof = bsrc.find_profile("chrome:Default", env)
    tree = tree_from([("中文 標題", "https://zh.example/", "Bookmarks bar/資料夾")])
    wb.strategy_for(prof).apply(prof, tree, "replace", {}, tmp_path / "bk")
    recs = bsrc.parse_file((d / "Bookmarks").read_bytes())
    assert [(r.title, r.folder) for r in recs] == [("中文 標題", "Bookmarks bar/資料夾")]


# ------------------------------------------------------------------ safety
def test_refuses_while_running(tmp_path, monkeypatch):
    env, d = make_chrome(tmp_path)
    before = (d / "Bookmarks").read_bytes()
    prof = bsrc.find_profile("chrome:Default", env)
    monkeypatch.setattr(wb, "is_browser_running", lambda sid: True)
    with pytest.raises(wb.BrowserRunning):
        wb.strategy_for(prof).apply(prof, tree_from([("A", "https://a/", "")]), "replace", {},
                                    tmp_path / "bk")
    monkeypatch.setattr(wb, "is_browser_running", lambda sid: None)   # cannot check -> refuse
    with pytest.raises(wb.BrowserRunning):
        wb.strategy_for(prof).apply(prof, tree_from([("A", "https://a/", "")]), "replace", {},
                                    tmp_path / "bk")
    assert (d / "Bookmarks").read_bytes() == before
    assert not (tmp_path / "bk").exists()


def test_process_names_and_check(monkeypatch):
    assert wb.process_names("edge", "win32") == ("msedge.exe",)
    assert "Google Chrome" in wb.process_names("chrome", "darwin")
    monkeypatch.setattr(wb, "running_processes", lambda names: {names[0]})
    assert wb.is_browser_running("chrome") is True
    monkeypatch.setattr(wb, "running_processes", lambda names: set())
    assert wb.is_browser_running("chrome") is False
    monkeypatch.setattr(wb, "running_processes", lambda names: None)
    assert wb.is_browser_running("chrome") is None


def test_backup_restore_and_encrypted_copy(tmp_path, closed):
    env, d = make_chrome(tmp_path, encrypted=True)
    (d / "Bookmarks.bak").write_text("{}", encoding="utf-8")
    original = (d / "Bookmarks").read_bytes()
    prof = bsrc.find_profile("chrome:Default", env)
    st = wb.strategy_for(prof)
    tree = tree_from([("A", "https://a.example/", "Bookmarks bar")])
    pre = st.preview(prof, tree, "replace", {})
    assert any("EncryptedBookmarks2" in w for w in pre["warnings"])
    res = st.apply(prof, tree, "replace", {}, tmp_path / "bk")
    # Chrome prefers EncryptedBookmarks2 when it exists: it is moved aside so ours is read
    assert not (d / "EncryptedBookmarks2").exists()
    bdir = Path(res["backup"]["path"])
    assert bdir.parent.parent.name == "chrome" and bdir.parent.name == "Default"
    assert sorted(res["backup"]["files"]) == ["Bookmarks", "Bookmarks.bak", "EncryptedBookmarks2"]
    assert (bdir / "Bookmarks").read_bytes() == original
    # Chrome re-created the encrypted copy from our file before the user changed their mind
    (d / "EncryptedBookmarks2").write_bytes(b"new-encrypted")
    backups = wb.list_backups(tmp_path / "bk", prof)
    assert backups[0]["kind"] == "writeback"
    out = st.restore(prof, backups[0], tmp_path / "bk")
    assert (d / "Bookmarks").read_bytes() == original
    assert (d / "EncryptedBookmarks2").read_bytes() == b"v10-encrypted-blob"
    assert out["before_restore"]["kind"] == "before-restore"
    assert sorted(out["restored"]) == ["Bookmarks", "Bookmarks.bak", "EncryptedBookmarks2"]


def test_account_store(tmp_path, closed):
    acc = chrome_doc(sync=True)
    env, d = make_chrome(tmp_path, account=acc)
    prof = bsrc.find_profile("chrome:Default", env)
    st = wb.strategy_for(prof)
    assert st.stores(prof) == ["local", "account"]
    tree = tree_from([("A", "https://a.example/", "Bookmarks bar")])
    pre = st.preview(prof, tree, "merge", {})
    assert pre["store"] == "local" and any("AccountBookmarks" in w for w in pre["warnings"])
    st.apply(prof, tree, "merge", {"store": "account"}, tmp_path / "bk")
    doc = load(d / "AccountBookmarks")
    assert_valid(doc)
    assert "https://a.example/" in {n.get("url") for n in all_nodes(doc)}
    assert load(d / "Bookmarks") == chrome_doc()      # the other store is untouched
    local_ids = {n["id"] for n in all_nodes(chrome_doc())}
    new_ids = {n["id"] for n in all_nodes(doc)} - {n["id"] for n in all_nodes(acc)}
    assert not (new_ids & local_ids)                   # no id collisions across the two stores


# ------------------------------------------------------------------ firefox / html
def test_firefox_backup_json_parses_back():
    tree = tree_from([("Menu item", "https://m.example/", "Bookmarks Menu/Sub"),
                      ("Bar item", "https://t.example/", "Bookmarks bar"),
                      ("JS", "javascript:void(0)", "Other bookmarks/X"),
                      ("A/B name", "https://ab.example/", "Bookmarks bar/A／B")])
    data = wb.firefox_backup(tree)
    raw = json.dumps(data, ensure_ascii=False)
    assert bsrc.detect_format(raw).id == "firefox_json"
    recs = {r.url: r for r in bsrc.parse_file(raw)}
    assert recs["https://m.example/"].folder_path == ("Bookmarks Menu", "Sub")
    assert recs["https://t.example/"].folder_path == ("Bookmarks Toolbar",)
    assert recs["https://t.example/"].root == "toolbar"
    assert recs["javascript:void(0)"].folder_path == ("Other Bookmarks", "X")
    assert recs["https://ab.example/"].folder == "Bookmarks Toolbar/A／B"
    guids = []

    def walk(n):
        guids.append(n["guid"])
        assert isinstance(n["dateAdded"], int) and n["lastModified"] >= n["dateAdded"]
        for i, c in enumerate(n.get("children", [])):
            assert c["index"] == i
            walk(c)
    walk(data)
    assert len(guids) == len(set(guids)) and all(len(g) == 12 for g in guids)
    assert [c["root"] for c in data["children"]] == [
        "bookmarksMenuFolder", "toolbarFolder", "unfiledBookmarksFolder", "mobileFolder"]


def test_netscape_html_marks_roots():
    tree = tree_from([("Bar", "https://t.example/", "Bookmarks bar/D"),
                      ("Other", "https://o.example/", "Other bookmarks")])
    body = wb.netscape_html(tree)
    assert 'PERSONAL_TOOLBAR_FOLDER="true">書籤列' in body
    recs = {r.url: r for r in bsrc.parse_file(body)}
    assert recs["https://t.example/"].root == "toolbar"
    assert recs["https://t.example/"].folder_path[-1] == "D"


# ------------------------------------------------------------------ API
def insert(app, rows):
    conn = connect(app.config["DATABASE"])
    for title, u, f, topic in rows:
        cur = conn.execute("INSERT INTO bookmarks(url, title, folder, account, added_at, created_at) "
                           "VALUES (?,?,?,?,?,?)", (u, title, f, "me", None, now_iso()))
        if topic:
            conn.execute("INSERT INTO tags(bookmark_id, dim_key, value, source, updated_at) "
                         "VALUES (?,?,?,?,?)", (cur.lastrowid, "topic", topic, "manual", now_iso()))
    conn.commit()
    conn.close()


@pytest.fixture
def chrome_app(app, tmp_path, monkeypatch, closed):
    env, d = make_chrome(tmp_path)
    monkeypatch.setattr(exporter, "_wb_env", lambda extra: env)
    monkeypatch.setattr(bsrc.Env, "current", classmethod(lambda cls, extra_dirs=(): env))
    insert(app, [("Python", "https://python.org/", "Bookmarks bar/Dev", "程式開發"),
                 ("Design", "https://figma.com/", "Other bookmarks", "設計")])
    return d


def test_api_preview_apply_restore(client, app, chrome_app):
    d = chrome_app
    t = client.get("/api/export/browser/targets").get_json()["profiles"]
    chrome = next(p for p in t if p["key"] == "chrome:Default")
    assert chrome["direct"] and chrome["last_backup"] is None
    body = {"profile": "chrome:Default", "mode": "replace", "scope": "tags", "tag_dim": "topic",
            "tag_values": ["程式開發"]}
    pre = client.post("/api/export/browser/preview", json=body).get_json()
    assert pre["selected"] == 1 and pre["direct"] and pre["token"]
    # apply without / with a stale token is refused
    r = client.post("/api/export/browser/apply", json=body)
    assert r.status_code == 409
    r = client.post("/api/export/browser/apply", json=dict(body, token=pre["token"], mode="merge"))
    assert r.status_code == 409
    r = client.post("/api/export/browser/apply", json=dict(body, token=pre["token"]))
    assert r.status_code == 200, r.get_json()
    entries, _ = flat(load(d / "Bookmarks"))
    assert entries == [("toolbar", "Dev", "https://python.org/", "Python")]
    bk = Path(app.config["DATABASE"]).parent / "browser_backups" / "chrome" / "Default"
    assert bk.is_dir()
    t = client.get("/api/export/browser/targets").get_json()["profiles"]
    assert next(p for p in t if p["key"] == "chrome:Default")["last_backup"]
    r = client.post("/api/export/browser/restore", json={"profile": "chrome:Default"})
    assert r.status_code == 200, r.get_json()
    assert load(d / "Bookmarks") == chrome_doc()


def test_api_running_and_filter_scope(client, chrome_app, monkeypatch):
    body = {"profile": "chrome:Default", "mode": "merge", "scope": "filter",
            "filter": {"q": "figma"}}
    pre = client.post("/api/export/browser/preview", json=body).get_json()
    assert pre["selected"] == 1
    monkeypatch.setattr(wb, "is_browser_running", lambda sid: True)
    r = client.post("/api/export/browser/apply", json=dict(body, token=pre["token"]))
    assert r.status_code == 409 and "正在執行" in r.get_json()["error"]


def test_api_errors_and_file(client, chrome_app):
    r = client.post("/api/export/browser/preview", json={"profile": "chrome:Nope"})
    assert r.status_code == 400 and "找不到" in r.get_json()["error"]
    r = client.post("/api/export/browser/preview",
                    json={"profile": "chrome:Default", "scope": "tags", "tag_dim": "topic"})
    assert r.status_code == 400
    r = client.post("/api/export/browser/file",
                    json={"profile": "chrome:Default", "mode": "merge", "only_new": False})
    assert r.status_code == 200 and b"NETSCAPE-Bookmark-file-1" in r.data
    # only_new (default): python.org / figma.com already exist in the profile -> nothing left
    r = client.post("/api/export/browser/file", json={"profile": "chrome:Default", "mode": "merge"})
    assert b"python.org" not in r.data


def test_export_page_sections(client):
    html = client.get("/export").get_data(as_text=True)
    for s in ["寫回瀏覽器", "備份 / 還原", "匯出表格", "交給外部 AI 分類", "統計摘要",
              'id="wb-root"', "export_writeback.js"]:
        assert s in html


def test_reimport_create_new_records_location(app):
    """回匯 with create_new: the new bookmark gets a bookmark_locations row (upload:<acc>/<file>)."""
    from app.services import export_io as xio
    from app.services import locations
    conn = connect(app.config["DATABASE"])
    schema = json.loads(Path(app.config["SCHEMA_PATH"]).read_text(encoding="utf-8"))
    records, _ = xio.rows_to_records([
        {"url": "https://brand-new.example/", "title": "New", "account": "acc1", "folder": "A/B"},
        {"url": "https://brand-new.example/", "title": "New", "account": "acc2", "folder": "C"},
    ], schema)
    plan = xio.run_reimport(conn, schema, records, {"create_new": True, "filename": "x.csv"},
                            apply=True)
    assert plan["stats"]["created"] == 1
    bid = conn.execute("SELECT id FROM bookmarks WHERE url=?",
                       ("https://brand-new.example/",)).fetchone()[0]
    locs = locations.locations_for(conn, [bid])[bid]
    assert {(x["source_key"], x["folder"]) for x in locs} == {
        (locations.upload_key("acc1", "x.csv"), "A/B"), (locations.upload_key("acc2", "x.csv"), "C")}
    conn.close()


# ------------------------------------------------------------------ wizard: sync detection
from app.services import writeback_guide as guide  # noqa: E402


def _prefs(d, prefs):
    (d / "Preferences").write_text(json.dumps(prefs), encoding="utf-8")


def _local_state(d, info):
    (d.parent / "Local State").write_text(json.dumps({"profile": {"info_cache": {d.name: info}}}),
                                          encoding="utf-8")


def test_sync_state_account_storage(tmp_path):
    env, d = make_chrome(tmp_path, account=chrome_doc())
    _prefs(d, {})
    st = guide.chromium_sync_state(d)
    assert (st["state"], st["kind"], st["label"]) == ("on", "account", "已開啟同步")


def test_sync_state_full_sync_from_metadata_or_consent(tmp_path):
    env, d = make_chrome(tmp_path, chrome_doc(sync=True))
    assert guide.chromium_sync_state(d)["kind"] == "full"
    (d / "Bookmarks").write_text(json.dumps(chrome_doc()), encoding="utf-8")
    _prefs(d, {"google": {"services": {"consented_to_sync": True}},
               "sync": {"keep_everything_synced": True, "bookmarks": True}})
    _local_state(d, {"user_name": "me@example.com", "is_consented_primary_account": True})
    st = guide.chromium_sync_state(d)
    assert (st["state"], st["kind"], st["account"]) == ("on", "full", "me@example.com")
    # favourites / bookmarks toggle switched off (Edge: 設定 → 設定檔 → 同步 → 我的最愛)
    _prefs(d, {"google": {"services": {"consented_to_sync": True}},
               "sync": {"keep_everything_synced": False, "bookmarks": False}})
    assert guide.chromium_sync_state(d)["state"] == "off"


def test_sync_state_off_and_unknown(tmp_path):
    env, d = make_chrome(tmp_path)
    _prefs(d, {"sync": {"bookmarks": True}})          # Edge default prefs, nobody signed in
    _local_state(d, {"user_name": "", "gaia_id": "", "is_consented_primary_account": False})
    assert guide.chromium_sync_state(d)["state"] == "off"
    (d / "Preferences").unlink()
    st = guide.chromium_sync_state(d)
    assert st["state"] == "unknown" and st["label"] == "不確定有沒有同步"


def test_sync_state_firefox(tmp_path):
    d = tmp_path / "ff"
    d.mkdir()
    assert guide.gecko_sync_state(d)["state"] == "unknown"
    (d / "prefs.js").write_text('user_pref("browser.x", 1);\n', encoding="utf-8")
    assert guide.gecko_sync_state(d)["state"] == "off"
    (d / "prefs.js").write_text('user_pref("services.sync.username", "a@b.c");\n', encoding="utf-8")
    assert guide.gecko_sync_state(d)["state"] == "on"
    (d / "prefs.js").write_text('user_pref("services.sync.username", "a@b.c");\n'
                                'user_pref("services.sync.engine.bookmarks", false);\n', encoding="utf-8")
    assert guide.gecko_sync_state(d)["state"] == "off"


def test_friendly_name(tmp_path):
    env, d = make_chrome(tmp_path)
    _local_state(d, {"name": "工作用", "user_name": "me@example.com"})
    prof = bsrc.find_profile("chrome:Default", env)
    assert guide.friendly_name(prof) == "Chrome — 工作用（me@example.com）"


# ------------------------------------------------------------------ wizard: add-only mode
def test_add_only_never_moves_or_deletes(tmp_path, closed):
    acc = {"roots": {"bookmark_bar": folder(101, "Bookmarks bar", [url(102, "Acc", "https://acc.example/")]),
                     "other": folder(103, "Other bookmarks", []),
                     "synced": folder(104, "Mobile bookmarks", [])}, "version": 1}
    env, d = make_chrome(tmp_path, chrome_doc(sync=True), account=acc)
    prof = bsrc.find_profile("chrome:Default", env)
    st = wb.strategy_for(prof)
    tree = tree_from([("Python moved", "https://python.org/", "Bookmarks bar/Elsewhere"),
                      ("In account", "https://acc.example/", "Bookmarks bar"),
                      ("Brand new", "https://new.example/", "Other bookmarks/Later")])
    pre = st.preview(prof, tree, "add", {"store": "account", "mode": "add"})
    s = pre["stats"]
    assert (s.get("add"), s.get("move", 0), s.get("remove", 0), s.get("retitle", 0)) == (1, 0, 0, 0)
    assert s["already"] == 2 and pre["store"] == "local"
    st.apply(prof, tree, "add", {"store": "account", "mode": "add"}, tmp_path / "bk")
    doc = load(d / "Bookmarks")
    assert_valid(doc)
    before, _ = flat(chrome_doc())
    after, _ = flat(doc)
    assert set(before) <= set(after)                                  # nothing moved / renamed / removed
    assert set(after) - set(before) == {("other", "Later", "https://new.example/", "Brand new")}
    assert load(d / "AccountBookmarks") == acc                        # account store untouched


def test_add_mode_api_and_file(client, chrome_app):
    body = {"profile": "chrome:Default", "mode": "add"}
    pre = client.post("/api/export/browser/preview", json=body).get_json()
    assert pre["mode"] == "add" and pre["stats"].get("add", 0) == 0 and pre["stats"]["already"] == 2
    assert pre["friendly"].startswith("Chrome")
    r = client.post("/api/export/browser/file", json=dict(body, only_new=False))
    assert b"python.org" not in r.data        # add mode always leaves out what the browser has


# ------------------------------------------------------------------ wizard: checklist
def test_targets_have_friendly_sync_and_running(client, chrome_app):
    t = client.get("/api/export/browser/targets").get_json()["profiles"]
    chrome = next(p for p in t if p["key"] == "chrome:Default")
    assert chrome["friendly"].startswith("Chrome — ") and chrome["running"] is False
    assert chrome["sync"]["state"] in ("on", "off", "unknown")


def test_check_endpoint_rechecks_browser_running(client, chrome_app, monkeypatch):
    monkeypatch.setattr(wb, "is_browser_running", lambda sid: True)
    r = client.post("/api/export/browser/check", json={"profile": "chrome:Default", "mode": "add"})
    data = r.get_json()
    assert r.status_code == 200 and not data["ready"]
    assert [i["id"] for i in data["items"]] == ["close"] and data["items"][0]["ok"] is False
    assert "完全關掉" in data["items"][0]["title"]
    monkeypatch.setattr(wb, "is_browser_running", lambda sid: False)
    data = client.post("/api/export/browser/check", json={"profile": "chrome:Default", "mode": "add"}).get_json()
    assert data["ready"] and data["items"][0]["ok"] is True
    r = client.post("/api/export/browser/check", json={"profile": "chrome:Nope"})
    assert r.status_code == 404


def test_checklist_sync_items_by_state(tmp_path):
    env, d = make_chrome(tmp_path, chrome_doc(sync=True))
    prof = bsrc.find_profile("chrome:Default", env)
    c = guide.checklist(prof, "replace", running=False)
    ids = [i["id"] for i in c["items"]]
    assert ids == ["sync_off", "cloud_clear", "close"]
    assert c["items"][0]["ok"] is False and "舊書籤再放回來" in c["items"][0]["why"]
    assert any(guide.CHROME_CLEAR_URL in h for h in c["items"][1]["how"])
    assert c["alternative"] is None and not c["ready"]
    assert any("同步打開" in x for x in c["after"])
    c = guide.checklist(prof, "merge", running=False)
    assert c["alternative"]["mode"] == "add"
    c = guide.checklist(prof, "add", running=False)
    assert [i["id"] for i in c["items"]] == ["close"] and c["ready"]
    # sync turned off -> the re-check passes
    (d / "Bookmarks").write_text(json.dumps(chrome_doc()), encoding="utf-8")
    _prefs(d, {})
    c = guide.checklist(prof, "replace", running=False)
    assert c["sync"]["state"] == "off" and [i["id"] for i in c["items"]] == ["close"]


def test_checklist_account_storage_needs_no_sync_steps(tmp_path):
    env, d = make_chrome(tmp_path, account=chrome_doc())
    prof = bsrc.find_profile("chrome:Default", env)
    c = guide.checklist(prof, "replace", running=False)
    assert [i["id"] for i in c["items"]] == ["close"] and c["notes"]


def test_edge_checklist_uses_edge_steps(tmp_path):
    env = Env(platform="win32", home=tmp_path / "home", appdata=tmp_path / "Roaming",
              localappdata=tmp_path / "Local")
    d = tmp_path / "Local" / "Microsoft" / "Edge" / "User Data" / "Default"
    d.mkdir(parents=True)
    (d / "Bookmarks").write_text(json.dumps(chrome_doc(sync=True)), encoding="utf-8")
    prof = bsrc.find_profile("edge:Default", env)
    c = guide.checklist(prof, "replace", running=False)
    assert "Microsoft" in c["items"][0]["why"]
    assert any("重設同步" in h for h in c["items"][1]["how"])
