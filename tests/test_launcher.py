"""Launcher: command building per strategy/option, URL filtering, grouping, exe discovery,
API (dry_run, confirm, unknown targets). No browser is ever started: Popen is a fake."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.services import launcher as L
from app.services.bookmark_sources.base import Env, Profile
from app.services.launcher import base as LB
from app.services.launcher.base import Command, Group, Options, SysEnv

CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
FIREFOX = r"C:\Program Files\Mozilla Firefox\firefox.exe"


def fake_sysenv(tmp_path, files=(), reg=None, subkeys=None, platform="win32", which=None):
    files = {str(Path(f)).lower() for f in files}
    reg = reg or {}
    subkeys = subkeys or {}
    env = Env(platform=platform, home=tmp_path / "home", appdata=tmp_path / "Roaming",
              localappdata=tmp_path / "Local")
    return SysEnv(env=env,
                  reg_query=lambda hive, key, value="": reg.get((hive, key)),
                  reg_subkeys=lambda hive, key: subkeys.get((hive, key), []),
                  which=lambda name: (which or {}).get(name),
                  is_file=lambda p: str(Path(p)).lower() in files,
                  program_dirs=(Path(r"C:\Program Files"), Path(r"C:\Program Files (x86)"),
                                tmp_path / "Local"))


def chrome_profile(pid="Profile 5", root=Path(r"C:\U\Google\Chrome\User Data")):
    d = root / pid.split("@")[0]
    return Profile(source_id="chrome", profile_id=pid, name=f"{pid}（me）", path=d / "Bookmarks",
                   extra={"profile_dir": str(d)})


def ff_profile(name="work", default=False, pid="Profiles/abc.work"):
    p = Path(r"C:\R\Mozilla\Firefox") / pid / "places.sqlite"
    return Profile(source_id="firefox", profile_id=pid, name=name + (" (預設)" if default else ""),
                   path=p, extra={"default": default})


def one(urls, name="全部"):
    return [Group(name, list(urls))]


# ----------------------------------------------------------------- url filtering
def test_filter_urls_only_safe_schemes_and_dedupe():
    kept, skipped = L.filter_urls([
        "https://a.com", "http://b.com", "ftp://c.org/x", "file:///C:/x.html",
        "javascript:alert(1)", "data:text/html,hi", "chrome://settings", "about:blank",
        "--incognito", "-new-window", "", None, 5, "https://a.com", "https://x.com/\nbad"])
    assert kept == ["https://a.com", "http://b.com", "ftp://c.org/x", "file:///C:/x.html"]
    assert len(skipped) == 10


# ----------------------------------------------------------------- chromium
def test_chrome_same_window_new_window_profile_and_terminator():
    s = L.get_strategy("chrome")
    cmds, w = s.build(CHROME, chrome_profile(), one(["https://a.com", "https://b.com"]), Options())
    assert w == []
    assert [c.argv for c in cmds] == [[CHROME, "--profile-directory=Profile 5", "--new-window",
                                       "--", "https://a.com", "https://b.com"]]


def test_chrome_private_and_edge_inprivate():
    cmds, _ = L.get_strategy("chrome").build(CHROME, None, one(["https://a.com"]),
                                              Options(private=True))
    assert cmds[0].argv == [CHROME, "--incognito", "--new-window", "--", "https://a.com"]
    cmds, _ = L.get_strategy("edge").build(EDGE, None, one(["https://a.com"]), Options(private=True))
    assert "--inprivate" in cmds[0].argv and "--incognito" not in cmds[0].argv


def test_chrome_any_desktop_same_window_reuses_existing_window():
    o = Options(desktop="any", window="same")
    assert not o.new_window
    cmds, _ = L.get_strategy("chrome").build(CHROME, None, one(["https://a.com"]), o)
    assert "--new-window" not in cmds[0].argv
    # separate windows always need new windows, whatever the desktop option
    assert Options(desktop="any", window="separate").new_window


def test_chrome_separate_windows_one_command_each():
    groups, _ = L.make_groups([{"url": "https://a.com", "title": "A"},
                               {"url": "https://b.com", "title": "B"}], Options(window="separate"))
    cmds, _ = L.get_strategy("chrome").build(CHROME, None, groups, Options(window="separate"))
    assert [c.argv[-1] for c in cmds] == ["https://a.com", "https://b.com"]
    assert all("--new-window" in c.argv for c in cmds)
    assert [c.group for c in cmds] == ["A", "B"]


def test_chrome_profile_from_other_user_data_dir_adds_user_data_dir():
    prof = chrome_profile("Default@X", root=Path(r"D:\Portable\Data"))
    args = L.get_strategy("chrome").profile_args(prof)
    assert args == ["--user-data-dir=" + str(Path(r"D:\Portable\Data")), "--profile-directory=Default"]


def test_long_url_lists_are_chunked_and_later_chunks_reuse_window(monkeypatch):
    monkeypatch.setattr(LB, "MAX_CMDLINE", 200)
    urls = [f"https://example.com/{i:03d}/" + "x" * 30 for i in range(12)]
    cmds, _ = L.get_strategy("chrome").build(CHROME, None, one(urls), Options())
    assert len(cmds) > 1
    assert "--new-window" in cmds[0].argv
    assert all("--new-window" not in c.argv for c in cmds[1:])
    assert [u for c in cmds for u in c.urls] == urls
    assert all(len(c.display("win32")) < 260 for c in cmds)


# ----------------------------------------------------------------- firefox / tor
def test_firefox_default_profile_new_window_then_tabs():
    cmds, w = L.get_strategy("firefox").build(FIREFOX, ff_profile(default=True),
                                               one(["https://a.com", "https://b.com"]), Options())
    assert cmds[0].argv == [FIREFOX, "-new-window", "https://a.com", "-new-tab", "https://b.com"]
    assert w == []


def test_firefox_named_profile_and_existing_window():
    cmds, _ = L.get_strategy("firefox").build(FIREFOX, ff_profile("work"), one(["https://a.com"]),
                                               Options(desktop="any"))
    assert cmds[0].argv == [FIREFOX, "-P", "work", "-new-tab", "https://a.com"]
    assert "-no-remote" not in cmds[0].argv


def test_firefox_private_uses_private_window_and_warns_for_separate():
    groups = [Group("a", ["https://a.com"]), Group("b", ["https://b.com"])]
    cmds, w = L.get_strategy("firefox").build(FIREFOX, None, groups, Options(private=True, window="separate"))
    assert cmds[0].argv == [FIREFOX, "-private-window", "https://a.com"]
    assert w and "私密" in w[0]


def test_tor_is_always_private_and_ignores_private_flag(tmp_path):
    inst = tmp_path / "Tor Browser"
    exe = inst / "Browser" / "firefox.exe"
    prof = Profile(source_id="tor", profile_id="x", name="Tor Browser", path=Path("p"),
                   extra={"install": str(inst)})
    sysenv = fake_sysenv(tmp_path, files=[exe])
    s = L.get_strategy("tor")
    assert s.find_exe(sysenv, prof) == str(exe)
    cmds, _ = s.build(str(exe), prof, one(["https://a.com"]), Options(private=True))
    assert cmds[0].argv == [str(exe), "-new-window", "https://a.com"]
    assert s.capabilities()["always_private"] and not s.capabilities()["private"]


# ----------------------------------------------------------------- ddg / default
def test_duckduckgo_has_no_flags_and_warns(tmp_path):
    s = L.get_strategy("duckduckgo")
    cmds, w = s.build(r"C:\DDG\DuckDuckGo.exe", None, one(["https://a.com", "https://b.com"]),
                      Options(private=True, window="separate"))
    assert cmds[0].argv == [r"C:\DDG\DuckDuckGo.exe", "https://a.com", "https://b.com"]
    assert len(w) == 2
    assert not any(s.capabilities()[k] for k in ("profiles", "private", "new_window", "background"))


def test_duckduckgo_exe_discovery_windows_alias_and_mac(tmp_path):
    alias = tmp_path / "Local" / "Microsoft" / "WindowsApps" / "DuckDuckGo.exe"
    assert L.get_strategy("duckduckgo").find_exe(fake_sysenv(tmp_path), None) is None
    assert L.get_strategy("duckduckgo").find_exe(fake_sysenv(tmp_path, files=[alias]), None) == str(alias)


def test_default_browser_uses_webbrowser_and_ignores_private():
    cmds, w = L.get_strategy("default").build("webbrowser", None, one(["https://a.com"]),
                                               Options(private=True))
    assert cmds[0].kind == "webbrowser" and cmds[0].argv == []
    assert w


# ----------------------------------------------------------------- exe discovery
def test_chrome_exe_from_app_paths_registry(tmp_path):
    key = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe"
    sysenv = fake_sysenv(tmp_path, files=[r"D:\Chrome\chrome.exe"],
                         reg={("HKLM", key): '"D:\\Chrome\\chrome.exe"'})
    assert L.get_strategy("chrome").find_exe(sysenv, None) == r"D:\Chrome\chrome.exe"


def test_exe_program_files_fallback_and_missing(tmp_path):
    sysenv = fake_sysenv(tmp_path, files=[EDGE])
    assert L.get_strategy("edge").find_exe(sysenv, None) == EDGE
    assert L.get_strategy("chrome").find_exe(sysenv, None) is None
    assert L.get_strategy("brave").find_exe(sysenv, None) is None


def test_exe_from_start_menu_internet(tmp_path):
    base = r"SOFTWARE\Clients\StartMenuInternet"
    sysenv = fake_sysenv(tmp_path, files=[r"E:\FF\firefox.exe"],
                         subkeys={("HKCU", base): ["Firefox-308046B0AF4A39CB"]},
                         reg={("HKCU", base + r"\Firefox-308046B0AF4A39CB\shell\open\command"):
                              '"E:\\FF\\firefox.exe"'})
    assert L.get_strategy("firefox").find_exe(sysenv, None) == r"E:\FF\firefox.exe"


def test_chromium_does_not_use_chrome_app_path(tmp_path):
    key = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe"
    sysenv = fake_sysenv(tmp_path, files=[CHROME], reg={("HKLM", key): CHROME})
    assert L.get_strategy("chromium").find_exe(sysenv, None) is None


def test_linux_and_mac_exe(tmp_path):
    lin = fake_sysenv(tmp_path, platform="linux", which={"google-chrome-stable": "/usr/bin/gc"})
    assert L.get_strategy("chrome").find_exe(lin, None) == "/usr/bin/gc"
    app = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
    mac = fake_sysenv(tmp_path, platform="darwin", files=[app])
    assert L.get_strategy("chrome").find_exe(mac, None) == str(app)


# ----------------------------------------------------------------- grouping
ITEMS = [
    {"url": "https://a.com", "title": "A", "folder": "Dev", "account": "x", "tags": {"topic": "程式"}},
    {"url": "https://b.com", "title": "B", "folder": "News", "account": "y"},
    {"url": "https://c.com", "title": "C", "folder": "Dev", "account": "y", "tags": {"topic": "程式"}},
    {"url": "javascript:void(0)", "title": "bm", "folder": "Dev"},
    {"url": "https://a.com", "title": "A again", "folder": "Dev"},
]


def test_group_by_folder_account_tag():
    g, skipped = L.make_groups(ITEMS, Options(window="group"), "folder")
    assert [(x.name, x.urls) for x in g] == [("Dev", ["https://a.com", "https://c.com"]),
                                            ("News", ["https://b.com"])]
    assert len(skipped) == 1
    g, _ = L.make_groups(ITEMS, Options(window="group"), "account")
    assert [x.name for x in g] == ["x", "y", "(未指定帳號)"]
    g, _ = L.make_groups(ITEMS, Options(window="group"), "tag:topic")
    assert [(x.name, len(x.urls)) for x in g] == [("程式", 2), ("(未標記)", 2)]


def test_same_and_separate_dedupe():
    g, _ = L.make_groups(ITEMS, Options(window="same"))
    assert len(g) == 1 and g[0].urls == ["https://a.com", "https://b.com", "https://c.com"]
    g, _ = L.make_groups(ITEMS, Options(window="separate"))
    assert [x.name for x in g] == ["A", "B", "C"]


def test_options_validation():
    with pytest.raises(L.LaunchError):
        Options.from_json({"window": "tabs"})
    with pytest.raises(L.LaunchError):
        Options.from_json({"focus": "hidden"})
    assert Options.from_json(None) == Options()


# ----------------------------------------------------------------- execute (fake Popen)
def test_execute_uses_argv_list_never_shell():
    calls = []

    def popen(argv, **kw):
        calls.append((argv, kw))

    cmds = [Command(argv=[CHROME, "--", "https://a.com"], urls=["https://a.com"]),
            Command(argv=[CHROME, "--", "https://b.com"], urls=["https://b.com"])]
    res = L.execute(cmds, Options(focus="background"), popen=popen, sleep=lambda s: None)
    assert res.launched == 2 and not res.errors
    assert all(isinstance(a, list) and kw["shell"] is False for a, kw in calls)


def test_execute_webbrowser_first_url_new_window_rest_tabs():
    opened = []
    cmds = [Command(argv=[], urls=["https://a.com", "https://b.com"], kind="webbrowser")]
    L.execute(cmds, Options(), open_url=lambda u, new: opened.append((u, new)), sleep=lambda s: None)
    assert opened == [("https://a.com", 1), ("https://b.com", 2)]


def test_execute_reports_oserror():
    def popen(argv, **kw):
        raise FileNotFoundError("nope")
    res = L.execute([Command(argv=["x"], urls=["https://a.com"], group="g")], Options(),
                    popen=popen, sleep=lambda s: None)
    assert res.launched == 0 and "nope" in res.errors[0]


# ----------------------------------------------------------------- API
@pytest.fixture
def launch_app(app, monkeypatch, tmp_path):
    calls, opened, follow = [], [], []
    app.config.update(LAUNCH_POPEN=lambda argv, **kw: calls.append(argv),
                      LAUNCH_OPEN_URL=lambda u, new=0: opened.append(u),
                      LAUNCH_FOLLOW_UP=lambda *a, **k: follow.append((a, k)))
    sysenv = fake_sysenv(tmp_path, files=[CHROME])
    from app.blueprints import launcher as bp
    monkeypatch.setattr(bp, "_sysenv", lambda extra: sysenv)
    monkeypatch.setattr(L, "_discover", lambda sid, env: ([chrome_profile()], None)
                        if sid == "chrome" else ([], None))
    monkeypatch.setattr(LB.time, "sleep", lambda s: None)
    with app.app_context():
        from app.db import get_db
        db = get_db()
        for i, (u, f) in enumerate([("https://a.com", "Dev"), ("https://b.com", "News"),
                                    ("javascript:alert(1)", "Dev")], 1):
            db.execute("INSERT INTO bookmarks (id, url, title, folder, account, created_at) "
                       "VALUES (?, ?, ?, ?, '', '2024-01-01')", (i, u, f"t{i}", f))
        db.commit()
    app.calls, app.opened, app.follow = calls, opened, follow
    return app


def post(client, body):
    return client.post("/api/launch", data=json.dumps(body), content_type="application/json")


def test_api_targets_lists_capabilities(launch_app):
    r = launch_app.test_client().get("/api/launch/targets")
    assert r.status_code == 200
    t = {x["id"]: x for x in r.get_json()["targets"]}
    assert t["chrome"]["available"] and t["chrome"]["profiles"][1]["key"] == "chrome:Profile 5"
    assert not t["edge"]["available"]
    assert t["default"]["available"]
    assert t["duckduckgo"]["capabilities"]["private"] is False


def test_api_dry_run_returns_commands_without_running(launch_app):
    c = launch_app.test_client()
    r = post(c, {"bookmark_ids": [1, 2, 3, 999], "target": "chrome:Profile 5",
                 "options": {"window": "group"}, "group_by": "folder", "dry_run": True})
    d = r.get_json()
    assert r.status_code == 200 and d["dry_run"]
    assert [g["name"] for g in d["groups"]] == ["Dev", "News"]
    assert d["commands"][0]["argv"][-1] == "https://a.com"
    assert "--profile-directory=Profile 5" in d["commands"][0]["display"]
    assert len(d["skipped"]) == 1
    assert launch_app.calls == []


def test_api_launch_runs_fake_popen(launch_app):
    r = post(launch_app.test_client(), {"bookmark_ids": [1, 2], "target": "chrome:",
                                         "options": {"focus": "background"}})
    assert r.status_code == 200, r.get_json()
    assert r.get_json()["launched"] == 1
    assert launch_app.calls == [[CHROME, "--new-window", "--", "https://a.com", "https://b.com"]]
    assert launch_app.follow and launch_app.follow[0][1]["background"] is True


def test_api_rejects_unknown_profile_and_browser(launch_app):
    c = launch_app.test_client()
    r = post(c, {"bookmark_ids": [1], "target": "chrome:Profile 99"})
    assert r.status_code == 400 and "找不到設定檔" in r.get_json()["error"]
    assert post(c, {"bookmark_ids": [1], "target": "netscape:"}).status_code == 400
    assert post(c, {"bookmark_ids": [1], "target": "edge:"}).status_code == 400   # not installed
    assert post(c, {"bookmark_ids": [1], "target": "duckduckgo:x"}).status_code == 400
    assert post(c, {"bookmark_ids": [1], "target": "chrome"}).status_code == 400
    assert launch_app.calls == []


def test_api_requires_json_and_local(launch_app):
    c = launch_app.test_client()
    assert c.post("/api/launch", data={"target": "chrome:"}).status_code == 415
    r = c.post("/api/launch", data=json.dumps({"urls": ["https://a.com"], "target": "chrome:"}),
               content_type="application/json", environ_base={"REMOTE_ADDR": "10.0.0.5"})
    assert r.status_code == 403
    assert c.get("/api/launch/targets", environ_base={"REMOTE_ADDR": "10.0.0.5"}).status_code == 403


def test_api_only_unsafe_urls_is_rejected(launch_app):
    r = post(launch_app.test_client(), {"bookmark_ids": [3], "target": "chrome:"})
    assert r.status_code == 400 and launch_app.calls == []


def test_api_confirm_over_limit(launch_app):
    c = launch_app.test_client()
    urls = [f"https://e.com/{i}" for i in range(L.CONFIRM_OVER + 1)]
    r = post(c, {"urls": urls, "target": "chrome:"})
    assert r.status_code == 409 and r.get_json()["need_confirm"]
    assert launch_app.calls == []
    r = post(c, {"urls": urls, "target": "chrome:", "confirm": True})
    assert r.status_code == 200 and len(launch_app.calls) == 1
    r = post(c, {"urls": [f"https://e.com/{i}" for i in range(L.MAX_URLS + 1)],
                 "target": "chrome:", "confirm": True})
    assert r.status_code == 400


def test_api_groups_payload_from_clusters(launch_app):
    r = post(launch_app.test_client(), {
        "groups": [{"name": "群組 1", "bookmark_ids": [2]}, {"name": "群組 2", "bookmark_ids": [1]}],
        "target": "default:", "options": {"window": "group"}})
    assert r.status_code == 200
    assert [g["name"] for g in r.get_json()["groups"]] == ["群組 1", "群組 2"]
    assert launch_app.opened == ["https://b.com", "https://a.com"]


def test_api_testing_mode_never_spawns_without_injection(app):
    app.config.pop("LAUNCH_POPEN", None)
    r = post(app.test_client(), {"urls": ["https://a.com"], "target": "default:"})
    assert r.status_code in (400, 500)


def test_table_page_has_open_button(launch_app):
    html = launch_app.test_client().get("/").get_data(as_text=True)
    assert 'data-launch-from="table"' in html and 'id="open-dialog"' in html
    assert "launcher.js" in html
