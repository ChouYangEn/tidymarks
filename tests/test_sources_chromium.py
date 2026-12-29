import json
import shutil
from pathlib import Path

import pytest

from app.services.bookmark_sources import (Env, SourceReadError, discover_all, get_source,
                                           read_profile, sources)
from app.services.bookmark_sources.chromium import ChromiumSource

FIX = Path(__file__).parent / "fixtures"
BOOKMARKS = FIX / "Bookmarks.json"


def make_user_data(ud: Path, profiles: dict, info: dict | None = None):
    """profiles: {dir name: bytes | None (=valid fixture) | False (=no Bookmarks file)}."""
    ud.mkdir(parents=True, exist_ok=True)
    for name, content in profiles.items():
        d = ud / name
        d.mkdir()
        if content is False:
            continue
        (d / "Bookmarks").write_bytes(BOOKMARKS.read_bytes() if content is None else content)
    if info is not None:
        (ud / "Local State").write_text(
            json.dumps({"profile": {"info_cache": info}}), encoding="utf-8")
    return ud


def win_env(tmp_path):
    return Env(platform="win32", home=tmp_path / "home", appdata=tmp_path / "Roaming",
               localappdata=tmp_path / "Local")


def test_registered():
    ids = {s.id for s in sources()}
    assert {"chrome", "edge", "brave", "vivaldi", "chromium"} <= ids
    for i in ("chrome", "edge"):
        s = get_source(i)
        assert isinstance(s, ChromiumSource) and s.family == "chromium" and s.help


def test_windows_discovery_names_and_read(tmp_path):
    env = win_env(tmp_path)
    make_user_data(env.localappdata / "Google" / "Chrome" / "User Data",
                   {"Default": False, "Profile 5": None, "Profile 7": None,
                    "System Profile": None, "Guest Profile": None, "Crashpad": None},
                   info={"Profile 5": {"name": "Me", "user_name": "me@gmail.com"},
                         "Profile 7": {"name": "Person 2", "gaia_name": "X", "user_name": ""}})
    profs = get_source("chrome").discover(env)
    assert [p.profile_id for p in profs] == ["Profile 5", "Profile 7"]
    p5, p7 = profs
    assert p5.name == "Profile 5（Me · me@gmail.com）" and p5.account_hint == "me@gmail.com"
    assert p7.name == "Profile 7（Person 2）" and p7.account_hint == "Google Chrome / Person 2"
    assert p5.key == "chrome:Profile 5" and p5.path.name == "Bookmarks"
    recs = read_profile(p5)
    assert len(recs) == 3
    assert all(r.source == "chrome" and r.profile == p5.name for r in recs)
    assert {r.root for r in recs} == {"toolbar", "other"}
    # nothing installed for Edge
    assert get_source("edge").discover(env) == []


def test_discover_all_includes_chromium_entries(tmp_path):
    env = win_env(tmp_path)
    make_user_data(env.localappdata / "Microsoft" / "Edge" / "User Data",
                   {"Default": None, "Profile 1": None})
    by = {e["source"]: e for e in discover_all(env)}
    assert [p["profile_id"] for p in by["edge"]["profiles"]] == ["Default", "Profile 1"]
    assert by["edge"]["profiles"][0]["name"] == "Default"
    assert by["edge"]["profiles"][0]["account_hint"] == "Microsoft Edge / Default"
    assert by["chrome"]["profiles"] == [] and by["chrome"]["error"] is None


def test_windows_without_localappdata_falls_back_to_home(tmp_path):
    env = Env(platform="win32", home=tmp_path)
    make_user_data(tmp_path / "AppData" / "Local" / "Vivaldi" / "User Data", {"Default": None})
    assert len(get_source("vivaldi").discover(env)) == 1


@pytest.mark.parametrize("platform,rel,source", [
    ("darwin", "Library/Application Support/Google/Chrome", "chrome"),
    ("darwin", "Library/Application Support/Microsoft Edge", "edge"),
    ("linux", ".config/google-chrome", "chrome"),
    ("linux", ".config/microsoft-edge", "edge"),
    ("linux", ".config/BraveSoftware/Brave-Browser", "brave"),
])
def test_mac_linux_layouts(tmp_path, platform, rel, source):
    env = Env(platform=platform, home=tmp_path)
    make_user_data(tmp_path / rel, {"Default": None, "Profile 2": None},
                   info={"Default": {"name": "工作"}})
    profs = get_source(source).discover(env)
    assert [p.profile_id for p in profs] == ["Default", "Profile 2"]
    assert profs[0].name == "Default（工作）"
    assert len(read_profile(profs[1])) == 3


def test_corrupt_bookmarks_falls_back_to_bak(tmp_path):
    env = win_env(tmp_path)
    ud = make_user_data(env.localappdata / "Google" / "Chrome" / "User Data",
                        {"Default": b"{ half written"})
    shutil.copy(BOOKMARKS, ud / "Default" / "Bookmarks.bak")
    (p,) = get_source("chrome").discover(env)
    assert len(read_profile(p)) == 3


def test_corrupt_without_bak_raises(tmp_path):
    env = win_env(tmp_path)
    make_user_data(env.localappdata / "Google" / "Chrome" / "User Data",
                   {"Default": b"{ half written", "Profile 1": b'{"no": "roots"}'})
    a, b = get_source("chrome").discover(env)
    with pytest.raises(SourceReadError):
        read_profile(a)
    with pytest.raises(SourceReadError):
        read_profile(b)


def test_missing_file_raises(tmp_path):
    env = win_env(tmp_path)
    ud = make_user_data(env.localappdata / "Google" / "Chrome" / "User Data", {"Default": None})
    (p,) = get_source("chrome").discover(env)
    (ud / "Default" / "Bookmarks").unlink()
    with pytest.raises(SourceReadError):
        read_profile(p)


def test_only_bak_is_discovered(tmp_path):
    env = win_env(tmp_path)
    ud = make_user_data(env.localappdata / "Google" / "Chrome" / "User Data", {"Default": False})
    shutil.copy(BOOKMARKS, ud / "Default" / "Bookmarks.bak")
    (p,) = get_source("chrome").discover(env)
    assert p.path.name == "Bookmarks.bak" and p.note
    assert len(read_profile(p)) == 3


def test_corrupt_local_state_is_ignored(tmp_path):
    env = win_env(tmp_path)
    ud = make_user_data(env.localappdata / "Google" / "Chrome" / "User Data", {"Default": None})
    (ud / "Local State").write_text("not json", encoding="utf-8")
    (p,) = get_source("chrome").discover(env)
    assert p.name == "Default"


def test_profile_from_path(tmp_path):
    ud = make_user_data(tmp_path / "Google" / "Chrome" / "User Data", {"Profile 3": None},
                        info={"Profile 3": {"name": "A", "user_name": "a@x.com"}})
    chrome, edge, generic = get_source("chrome"), get_source("edge"), get_source("chromium")
    for picked in (ud / "Profile 3", ud / "Profile 3" / "Bookmarks"):
        p = chrome.profile_from_path(picked)
        assert p is not None and p.source_id == "chrome" and p.account_hint == "a@x.com"
        assert len(read_profile(p)) == 3
        assert edge.profile_from_path(picked) is None
    # a copied Bookmarks file anywhere: only the generic Chromium source claims it
    loose = tmp_path / "Downloads" / "Bookmarks"
    loose.parent.mkdir()
    shutil.copy(BOOKMARKS, loose)
    assert chrome.profile_from_path(loose) is None
    p = generic.profile_from_path(loose)
    assert p is not None and len(read_profile(p)) == 3
    (tmp_path / "Downloads" / "notes.txt").write_text("hello", encoding="utf-8")
    assert generic.profile_from_path(tmp_path / "Downloads" / "notes.txt") is None
    assert generic.profile_from_path(tmp_path / "nope") is None


def test_account_bookmarks_store(tmp_path):
    """Newer Chrome: signed-in account bookmarks live in AccountBookmarks (same JSON)."""
    env = win_env(tmp_path)
    ud = make_user_data(env.localappdata / "Google" / "Chrome" / "User Data",
                        {"Profile 5": False, "Profile 7": None})
    shutil.copy(BOOKMARKS, ud / "Profile 5" / "AccountBookmarks")
    (ud / "Profile 5" / "EncryptedAccountBookmarks2").write_bytes(b"v20\x00\x01")
    shutil.copy(FIX / "chromium" / "edge_Bookmarks.json", ud / "Profile 7" / "AccountBookmarks")
    p5, p7 = get_source("chrome").discover(env)
    assert p5.path.name == "AccountBookmarks" and "AccountBookmarks" in p5.note
    assert len(read_profile(p5)) == 3
    assert len(read_profile(p7)) == 3 + 4          # local + account stores merged
    # one broken store fails the whole read (never a silent partial import)
    (ud / "Profile 7" / "AccountBookmarks").write_bytes(b"{ broken")
    with pytest.raises(SourceReadError):
        read_profile(p7)
    # picking the profile folder reads every store; picking one file reads only it
    assert len(read_profile(get_source("chrome").profile_from_path(ud / "Profile 5"))) == 3
