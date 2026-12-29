"""/api/import/sources + /api/import/local with fake strategies (independent of real adapters)."""
import json
from pathlib import Path

import pytest

from app.db import get_db
from app.services.bookmark_sources import base

DATA = {}   # path str -> list of (url, title, folder tuple)


class _FakeSource(base.BrowserSource):
    id = "test_fake_ok"
    label = "Fake Browser"
    family = "other"
    help = "fake help"

    def discover(self, env):
        out = []
        for d in env.extra_dirs:
            f = Path(d) / "fake_bookmarks.json"
            if f.exists():
                out.append(self.profile_from_path(f))
        return out

    def profile_from_path(self, path):
        path = Path(path)
        if path.name != "fake_bookmarks.json" or not path.is_file():
            return None
        meta = json.loads(path.read_text(encoding="utf-8"))
        return base.Profile(self.id, meta["id"], meta["name"], path,
                            account_hint=meta.get("account", ""))

    def read(self, profile):
        meta = json.loads(Path(profile.path).read_text(encoding="utf-8"))
        if meta.get("broken"):
            raise base.SourceReadError("檔案被鎖住")
        return [base.BookmarkRecord(url=u, title=t, folder_path=tuple(f)) for u, t, f in meta["items"]]


class _FakeMissing(base.BrowserSource):
    id = "test_fake_missing"
    label = "Missing Browser"
    help = "請先安裝"

    def discover(self, env):
        return []

    def read(self, profile):
        raise AssertionError


class _FakeCrash(base.BrowserSource):
    id = "test_fake_crash"
    label = "Crashy Browser"

    def discover(self, env):
        raise RuntimeError("boom")

    def read(self, profile):
        raise AssertionError


@pytest.fixture(autouse=True)
def fakes():
    for cls in (_FakeSource, _FakeMissing, _FakeCrash):
        base.register_source(cls)
    yield
    for cls in (_FakeSource, _FakeMissing, _FakeCrash):
        base._SOURCES.pop(cls.id, None)


def _profile_dir(tmp_path, name, pid, account, items, broken=False):
    d = tmp_path / name
    d.mkdir()
    (d / "fake_bookmarks.json").write_text(json.dumps(
        {"id": pid, "name": name, "account": account, "items": items, "broken": broken}),
        encoding="utf-8")
    return d


@pytest.fixture
def two_profiles(tmp_path, monkeypatch):
    a = _profile_dir(tmp_path, "A", "a", "alice@example.com", [
        ["https://a1.example/", "A1", ["Bar", "Dev"]],
        ["https://a2.example/", "A2", ["Bar"]],
        ["javascript:alert(1)", "bad", ["Bar"]]])
    b = _profile_dir(tmp_path, "B", "b", "bob", [["https://b1.example/", "B1", ["Other"]]])
    c = _profile_dir(tmp_path, "C", "c", "carol", [], broken=True)
    import os
    monkeypatch.setenv("BOOKMARK_SOURCE_DIRS", os.pathsep.join(map(str, (a, b, c))))
    return a, b, c


def test_sources_lists_found_missing_and_errors(client, two_profiles):
    data = client.get("/api/import/sources").get_json()
    by = {b["source"]: b for b in data["browsers"]}
    ok = by["test_fake_ok"]
    assert ok["label"] == "Fake Browser" and ok["error"] is None
    keys = {p["key"] for p in ok["profiles"]}
    assert keys == {"test_fake_ok:a", "test_fake_ok:b", "test_fake_ok:c"}
    pa = next(p for p in ok["profiles"] if p["key"] == "test_fake_ok:a")
    assert pa["account_hint"] == "alice@example.com" and pa["path"].endswith("fake_bookmarks.json")
    assert by["test_fake_missing"]["profiles"] == [] and by["test_fake_missing"]["help"] == "請先安裝"
    assert "boom" in by["test_fake_crash"]["error"]


def test_sources_extra_query_dir(client, tmp_path, monkeypatch):
    monkeypatch.delenv("BOOKMARK_SOURCE_DIRS", raising=False)
    d = _profile_dir(tmp_path, "Portable", "p", "", [])
    data = client.get("/api/import/sources", query_string={"extra": str(d)}).get_json()
    ok = next(b for b in data["browsers"] if b["source"] == "test_fake_ok")
    assert [p["key"] for p in ok["profiles"]] == ["test_fake_ok:p"]


def test_preview_writes_nothing(app, client, two_profiles):
    r = client.post("/api/import/local", json={"profiles": ["test_fake_ok:a"], "preview": True})
    data = r.get_json()
    assert r.status_code == 200 and data["preview"] is True
    res = data["results"][0]
    assert res["parsed"] == 3 and res["samples"] == ["A1", "A2", "bad"] and res["inserted"] == 0
    with app.app_context():
        assert get_db().execute("SELECT COUNT(*) FROM bookmarks").fetchone()[0] == 0


def test_import_auto_account_and_errors_do_not_abort(app, client, two_profiles):
    r = client.post("/api/import/local", json={
        "profiles": ["test_fake_ok:a", "test_fake_ok:c", "test_fake_ok:zzz", "nope:x",
                     "test_fake_ok:b"],
        "account_mode": "auto"})
    data = r.get_json()
    res = {x["key"]: x for x in data["results"]}
    assert res["test_fake_ok:a"]["inserted"] == 3 and res["test_fake_ok:a"]["error"] is None
    assert res["test_fake_ok:b"]["inserted"] == 1
    assert res["test_fake_ok:c"]["error"] == "檔案被鎖住"
    assert "找不到設定檔" in res["test_fake_ok:zzz"]["error"]
    assert "未知的瀏覽器來源" in res["nope:x"]["error"]
    assert data["totals"]["inserted"] == 4 and data["table_url"]
    with app.app_context():
        rows = get_db().execute("SELECT url, account, folder FROM bookmarks ORDER BY url").fetchall()
    assert [tuple(x) for x in rows] == [
        ("https://a1.example/", "alice@example.com", "Bar/Dev"),
        ("https://a2.example/", "alice@example.com", "Bar"),
        ("https://b1.example/", "bob", "Other"),
        ("javascript:alert(1)", "alice@example.com", "Bar")]                 # bookmarklet kept
    # again -> all duplicates
    again = client.post("/api/import/local", json={"profiles": ["test_fake_ok:a"]}).get_json()
    assert again["results"][0]["skipped"] == 3 and again["results"][0]["inserted"] == 0
    assert again["results"][0]["existing"] == 3 and again["results"][0]["missing"] == 0


def test_import_fixed_account(app, client, two_profiles):
    client.post("/api/import/local", json={"profiles": ["test_fake_ok:a", "test_fake_ok:b"],
                                           "account_mode": "fixed", "account": " me "})
    with app.app_context():
        accts = {r[0] for r in get_db().execute("SELECT account FROM bookmarks")}
    assert accts == {"me"}


def test_manual_path_only_accepts_adapter_files(app, client, tmp_path, monkeypatch):
    monkeypatch.delenv("BOOKMARK_SOURCE_DIRS", raising=False)
    d = _profile_dir(tmp_path, "Manual", "m", "manual@x", [["https://m.example/", "M", ["X"]]])
    secret = tmp_path / "secret.txt"
    secret.write_text("nope", encoding="utf-8")
    bad = client.post("/api/import/local", json={"source": "test_fake_ok", "path": str(secret)})
    assert bad.get_json()["results"][0]["error"] and bad.get_json()["totals"]["parsed"] == 0
    unknown = client.post("/api/import/local", json={"source": "nope", "path": str(secret)})
    assert "未知的瀏覽器來源" in unknown.get_json()["results"][0]["error"]
    ok = client.post("/api/import/local", json={
        "source": "test_fake_ok", "path": str(d / "fake_bookmarks.json")}).get_json()
    assert ok["results"][0]["inserted"] == 1 and ok["results"][0]["account"] == "manual@x"


def test_empty_request_is_400(client):
    assert client.post("/api/import/local", json={}).status_code == 400


def test_import_page_renders_local_card(client):
    html = client.get("/import").get_data(as_text=True)
    assert "從這台電腦的瀏覽器匯入" in html and "掃描本機瀏覽器" in html
    assert "import.js" in html and 'value="test_fake_ok"' in html


def test_upload_form_still_works(client):
    html = ('<!DOCTYPE NETSCAPE-Bookmark-file-1><DL><p><DT><H3>F</H3><DL><p>'
            '<DT><A HREF="https://up.example/">Up</A></DL><p></DL><p>')
    r = client.post("/import", data={"account": "u", "raw": html})
    assert r.status_code == 302
