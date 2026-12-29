"""Bookmark Tagger starter (the program the installed shortcut runs): starts the local web app and opens the browser.

    pythonw.exe starter.pyw [--no-browser] [--port N]   small control window (the installed shortcut runs this)
    python.exe  starter.pyw --console [--no-browser]     no window: the console is the server log (start.bat)
    python.exe  starter.pyw --stop                       stop a running copy (used by the installer/uninstaller)

* Binds 127.0.0.1 only, on the port used last time when it is free, else the first free one from 5000.
* Runs only once: when a copy is already running it just opens the browser on that copy's address.
* Closing the control window (or "結束") stops the server.
* Data location
  - installed copy (this file is in <install dir>\\app next to <install dir>\\python) or BOOKMARK_TAGGER_HOME set:
    <home>\\data\\app.db, schema.json, llm_settings.json, uploads\\ ; <home>\\logs\\ ; <home>\\run\\starter.json
    where <home> = BOOKMARK_TAGGER_HOME or %LOCALAPPDATA%\\BookmarkTagger. The tag-definition default
    data\\schema.example.json ships with the program and seeds <home>\\data\\schema.json on first start.
  - source checkout: exactly like `python run.py` (repo data\\ folder, .env); only run\\ and logs\\ files go to data\\.
  The paths are passed to the app through its normal environment variables (DATABASE, SCHEMA_PATH,
  SCHEMA_EXAMPLE_PATH, LLM_SETTINGS_PATH, SECRET_KEY) - variables already set in the environment win.
Standard library + tkinter only for the launcher itself; the app is imported from run.py.
"""
from __future__ import annotations

import argparse
import hmac
import json
import os
import secrets
import socket
import sys
import threading
import time
import traceback
import urllib.request
import webbrowser
from pathlib import Path

APP_ID = "bookmark-tagger"
APP_NAME = "Bookmark Tagger"
APP = Path(__file__).resolve().parent
FIRST_PORT = 5000
CONTROL = "/__starter__"  # ping / stop endpoints handled here, never reach the Flask app


def read_version() -> str:
    try:
        return (APP / "VERSION").read_text(encoding="utf-8").strip() or "0.0.0"
    except OSError:
        return "0.0.0"


VERSION = read_version()


def is_installed() -> bool:
    if os.environ.get("BOOKMARK_TAGGER_MODE") == "installed":
        return True
    return APP.name.lower() == "app" and (APP.parent / "python" / "python.exe").exists()


def home_dir() -> Path | None:
    """Per-user folder of the installed copy (None = source checkout, use the repo's data\\)."""
    env = os.environ.get("BOOKMARK_TAGGER_HOME", "").strip()
    if env:
        return Path(env).expanduser().resolve()
    if is_installed():
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "BookmarkTagger"
    return None


HOME = home_dir()
DATA = (HOME / "data") if HOME else (APP / "data")
LOGS = (HOME / "logs") if HOME else (APP / "data" / "logs")
RUN_FILE = (HOME / "run" / "starter.json") if HOME else (APP / "data" / "starter.json")


# ---------------------------------------------------------------- environment for the app
def prepare_environment() -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    if HOME:
        os.environ.setdefault("DATABASE", str(DATA / "app.db"))
        os.environ.setdefault("SCHEMA_PATH", str(DATA / "schema.json"))
        os.environ.setdefault("SCHEMA_EXAMPLE_PATH", str(APP / "data" / "schema.example.json"))
        os.environ.setdefault("LLM_SETTINGS_PATH", str(DATA / "llm_settings.json"))
    if not os.environ.get("SECRET_KEY") and HOME:
        # flash messages need a real session key; keep one per user so sessions survive restarts
        key_file = DATA / "secret_key"
        try:
            key = key_file.read_text(encoding="ascii").strip()
        except OSError:
            key = ""
        if len(key) < 32:
            key = secrets.token_hex(32)
            key_file.write_text(key, encoding="ascii")
        os.environ["SECRET_KEY"] = key


def capture_output() -> None:
    """pythonw.exe has no console: send prints, request logs and tracebacks to logs\\starter.log."""
    LOGS.mkdir(parents=True, exist_ok=True)
    log = LOGS / "starter.log"
    try:
        if log.exists() and log.stat().st_size > 2 * 1024 * 1024:
            log.replace(LOGS / "starter.prev.log")
    except OSError:
        pass
    f = open(log, "a", encoding="utf-8", buffering=1, errors="replace")
    sys.stdout = sys.stderr = f
    print(f"\n==== {time.strftime('%Y-%m-%d %H:%M:%S')}  {APP_NAME} {VERSION}  ({APP})")


# ---------------------------------------------------------------- run file / single instance
def read_run_file() -> dict:
    try:
        return json.loads(RUN_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def write_run_file(info: dict) -> None:
    RUN_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = RUN_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(RUN_FILE)


def clear_run_file(token: str) -> None:
    info = read_run_file()
    if info.get("token") == token:
        try:
            RUN_FILE.unlink()
        except OSError:
            pass


def ping(port: int, timeout: float = 1.5) -> bool:
    """True when our launcher answers on this port (not just any program)."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{CONTROL}/ping", timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8")).get("app") == APP_ID
    except Exception:
        return False


def running_port() -> int | None:
    port = read_run_file().get("port")
    if isinstance(port, int) and ping(port):
        return port
    return None


def stop_running(timeout: float = 15) -> int:
    info = read_run_file()
    port, token = info.get("port"), info.get("token", "")
    if not (isinstance(port, int) and ping(port)):
        print("Bookmark Tagger is not running.")
        return 0
    req = urllib.request.Request(f"http://127.0.0.1:{port}{CONTROL}/stop", data=b"", method="POST",
                                 headers={"X-Launcher-Token": token})
    try:
        urllib.request.urlopen(req, timeout=5).read()
    except Exception as e:
        print(f"stop request failed: {e}")
        return 1
    end = time.time() + timeout
    while time.time() < end:
        if not ping(port, timeout=0.5):
            print("stopped.")
            return 0
        time.sleep(0.3)
    print("still running after the stop request.")
    return 1


# ---------------------------------------------------------------- server
def port_is_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):  # Windows: refuse ports another socket holds
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            s.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def choose_port(requested: int | None) -> int:
    if requested:
        if not port_is_free(requested):
            raise SystemExit(f"port {requested} is in use")
        return requested
    last = read_run_file().get("last_port")
    candidates = ([last] if isinstance(last, int) else []) + list(range(FIRST_PORT, FIRST_PORT + 100))
    for p in candidates:
        if port_is_free(p):
            return p
    with socket.socket() as s:  # everything busy: let the OS pick
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Server:
    def __init__(self, port: int):
        self.port = port
        self.url = f"http://127.0.0.1:{port}/"
        self.token = secrets.token_hex(16)
        self.httpd = None
        self.on_stop_request = None  # set by the UI: called (from a request thread) when --stop arrives

    def wsgi(self, flask_app):
        token = self.token

        def app(environ, start_response):
            path = environ.get("PATH_INFO", "")
            if path.startswith(CONTROL + "/"):
                if path == CONTROL + "/ping":
                    body = json.dumps({"app": APP_ID, "version": VERSION}).encode()
                    start_response("200 OK", [("Content-Type", "application/json")])
                    return [body]
                if path == CONTROL + "/stop" and environ.get("REQUEST_METHOD") == "POST" and \
                        hmac.compare_digest(environ.get("HTTP_X_LAUNCHER_TOKEN", ""), token):
                    threading.Timer(0.2, self.request_stop).start()
                    start_response("200 OK", [("Content-Type", "text/plain")])
                    return [b"stopping"]
                start_response("403 Forbidden", [("Content-Type", "text/plain")])
                return [b"forbidden"]
            return flask_app(environ, start_response)

        return app

    def start(self):
        """Import the app (slow: scikit-learn) and serve in a background thread."""
        sys.path.insert(0, str(APP))
        import run  # noqa: E402  (loads .env, then create_app() with the environment set above)
        from werkzeug.serving import make_server

        self.httpd = make_server("127.0.0.1", self.port, self.wsgi(run.app), threaded=True)
        write_run_file({"port": self.port, "last_port": self.port, "pid": os.getpid(), "token": self.token,
                        "version": VERSION, "app_dir": str(APP)})
        t = threading.Thread(target=self.httpd.serve_forever, name="http", daemon=True)
        t.start()
        return t

    def request_stop(self):
        if self.on_stop_request:
            self.on_stop_request()
        else:
            self.shutdown()

    def shutdown(self):
        if self.httpd:
            threading.Thread(target=self.httpd.shutdown, daemon=True).start()
        info = read_run_file()
        if info.get("token") == self.token:  # keep last_port for the next start
            write_run_file({"last_port": self.port})


def open_path(p: Path) -> None:
    p.mkdir(parents=True, exist_ok=True)
    if hasattr(os, "startfile"):
        os.startfile(str(p))  # noqa: S606 - our own folder
    else:
        webbrowser.open(p.as_uri())


# ---------------------------------------------------------------- modes
def run_console(server: Server, open_browser: bool) -> int:
    print(f"{APP_NAME} {VERSION} 啟動中…（載入分類與分群模組需要幾秒）")
    thread = server.start()
    print("=" * 60)
    print(f" {APP_NAME} 執行中：{server.url}")
    print(f" 資料夾：{DATA}")
    print(" 使用期間請不要關閉這個視窗；按 Ctrl+C 結束。")
    print("=" * 60)
    if open_browser:
        webbrowser.open(server.url)
    try:
        while thread.is_alive():
            thread.join(0.5)
    except KeyboardInterrupt:
        print("結束中…")
    server.shutdown()
    return 0


def run_window(server: Server, open_browser: bool) -> int:
    import tkinter as tk
    from tkinter import messagebox

    root = tk.Tk()
    root.title(APP_NAME)
    root.resizable(False, False)
    icon = APP / "packaging" / "bookmark-tagger.ico"
    if icon.exists():
        try:
            root.iconbitmap(default=str(icon))
        except tk.TclError:
            pass
    pad = {"padx": 14}
    tk.Label(root, text=f"{APP_NAME}  {VERSION}", font=("Segoe UI", 13, "bold")).pack(anchor="w", pady=(12, 2), **pad)
    status = tk.StringVar(value="啟動中…（第一次需要幾秒）")
    tk.Label(root, textvariable=status, font=("Segoe UI", 10), fg="#4f46e5").pack(anchor="w", **pad)
    tk.Label(root, text=f"資料存在：{DATA}", font=("Segoe UI", 9), fg="#5b5e78",
             wraplength=420, justify="left").pack(anchor="w", pady=(4, 0), **pad)
    tk.Label(root, text="關閉這個視窗就會結束 Bookmark Tagger。", font=("Segoe UI", 9),
             fg="#5b5e78").pack(anchor="w", **pad)
    bar = tk.Frame(root)
    bar.pack(fill="x", pady=12, **pad)
    open_btn = tk.Button(bar, text="開啟網頁", width=10, state="disabled", command=lambda: webbrowser.open(server.url))
    open_btn.pack(side="left")
    tk.Button(bar, text="資料夾", width=8, command=lambda: open_path(DATA)).pack(side="left", padx=(6, 0))
    tk.Button(bar, text="記錄檔", width=8, command=lambda: open_path(LOGS)).pack(side="left", padx=(6, 0))
    tk.Button(bar, text="結束", width=8, command=lambda: quit_app()).pack(side="right")

    def quit_app():
        status.set("結束中…")
        server.shutdown()
        root.after(300, root.destroy)

    server.on_stop_request = lambda: root.after(0, quit_app)
    root.protocol("WM_DELETE_WINDOW", quit_app)

    def boot():
        try:
            server.start()
        except Exception as e:  # show the reason instead of silently dying
            traceback.print_exc()
            msg = f"{type(e).__name__}: {e}"
            root.after(0, lambda: (status.set("啟動失敗"),
                                   messagebox.showerror(APP_NAME, f"啟動失敗：\n{msg}\n\n詳細內容見記錄檔：\n{LOGS}")))
            return
        print(f"serving {server.url}")

        def ready():
            status.set(f"執行中：{server.url}")
            open_btn.configure(state="normal")
            if open_browser:
                webbrowser.open(server.url)
        root.after(0, ready)

    threading.Thread(target=boot, name="boot", daemon=True).start()
    root.mainloop()
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=f"{APP_NAME} starter")
    ap.add_argument("--console", action="store_true", help="no window; the console shows the server log")
    ap.add_argument("--no-browser", action="store_true", help="do not open the browser")
    ap.add_argument("--port", type=int, default=0, help="fixed port (default: last used, else first free from 5000)")
    ap.add_argument("--stop", action="store_true", help="stop a running copy and exit")
    args = ap.parse_args(argv)

    if args.stop:
        return stop_running()
    if sys.stdout is None or (HOME and not args.console):
        capture_output()

    port = running_port()
    if port:  # already running: just show it
        print(f"already running on port {port}")
        if not args.no_browser:
            webbrowser.open(f"http://127.0.0.1:{port}/")
        return 0

    prepare_environment()
    server = Server(choose_port(args.port or None))
    try:
        if args.console:
            return run_console(server, not args.no_browser)
        try:
            import tkinter  # noqa: F401
        except ImportError:
            return run_console(server, not args.no_browser)
        return run_window(server, not args.no_browser)
    finally:
        server.shutdown()
        clear_run_file(server.token)


if __name__ == "__main__":
    try:
        code = main()
    except SystemExit:
        raise
    except Exception:
        traceback.print_exc()
        code = 1
    sys.stdout.flush() if sys.stdout else None
    os._exit(code)  # the classify worker / request threads are daemons; do not wait for them
