"""Linux: куки Claude Desktop, расписание cron, веб-интерфейс (fork BUTLER-SPB, v0.7.0)."""
from __future__ import annotations

import hashlib
import json
import os
import threading

import pytest
import requests
from Crypto.Cipher import AES

from claude_data_backup import app_server, cookies, linux_task
from claude_data_backup import config as cfg


# ---------- куки ----------

def _enc(sk: str, password: bytes, host: str, prefix: bytes = b"v11") -> bytes:
    key = cookies._linux_derive_key(password)
    plain = hashlib.sha256(host.encode()).digest() + sk.encode()
    pad = 16 - len(plain) % 16
    plain += bytes([pad]) * pad
    return prefix + AES.new(key, AES.MODE_CBC, b" " * 16).encrypt(plain)


SK = "sk-ant-sid01-" + "x" * 60


def test_linux_v11_with_keyring(monkeypatch):
    monkeypatch.setattr(cookies, "_linux_keyring_password", lambda: b"wallet-secret")
    rows = [(".claude.ai", "sessionKey", _enc(SK, b"wallet-secret", ".claude.ai"))]
    assert cookies._linux_decrypt_rows(rows, 24) == SK


def test_linux_v10_peanuts_without_keyring(monkeypatch):
    def boom():
        raise AssertionError("v10 не должен трогать кошелёк")
    monkeypatch.setattr(cookies, "_linux_keyring_password", boom)
    rows = [(".claude.ai", "sessionKey", _enc(SK, b"peanuts", ".claude.ai", b"v10"))]
    assert cookies._linux_decrypt_rows(rows, 24) == SK


def test_linux_wrong_keyring_password(monkeypatch):
    monkeypatch.setattr(cookies, "_linux_keyring_password", lambda: b"other")
    rows = [(".claude.ai", "sessionKey", _enc(SK, b"wallet-secret", ".claude.ai"))]
    assert cookies._linux_decrypt_rows(rows, 24) is None


def test_linux_stored_key_0600(tmp_path, monkeypatch):
    monkeypatch.setattr(cookies, "detect_platform", lambda: "linux")
    monkeypatch.setattr(cfg, "CONFIG_DIR", tmp_path)
    assert cookies.store_session_key(SK)
    p = tmp_path / "session.key"
    assert os.name == "nt" or p.stat().st_mode & 0o777 == 0o600
    assert cookies.load_stored_session_key() == SK


# ---------- cron ----------

def test_cron_line_roundtrip():
    args = ["/home/u/.local/share/ClaudeDataBackup/venv/bin/python3", "-m",
            "claude_data_backup.scheduled_run"]
    line = linux_task.build_line("03:30", args)
    assert line.startswith("30 3 * * * ") and linux_task.MARK in line
    info = linux_task.parse_line(line)
    assert info == {"at": "03:30", "execute": args[0], "arguments": " ".join(args[1:])}
    assert linux_task.parse_line("# " + line) is None
    assert linux_task.parse_line("0 1 * * * other job") is None


def test_cron_install_keeps_foreign_lines(monkeypatch):
    store = {"lines": ["0 1 * * * /usr/bin/other", linux_task.build_line("01:00", ["/old/py"])]}
    monkeypatch.setattr(linux_task, "available", lambda: True)
    monkeypatch.setattr(linux_task, "_read", lambda: list(store["lines"]))
    monkeypatch.setattr(linux_task, "_write",
                        lambda lines: (store.__setitem__("lines", lines), (True, ""))[1])
    assert linux_task.install("04:15") == (True, "")
    assert store["lines"][0] == "0 1 * * * /usr/bin/other"
    assert len([ln for ln in store["lines"] if linux_task.MARK in ln]) == 1
    q = linux_task.query()
    assert q["at"] == "04:15" and linux_task.is_ours(q)
    assert linux_task.remove() == (True, "")
    assert store["lines"] == ["0 1 * * * /usr/bin/other"]


# ---------- веб-интерфейс ----------

@pytest.fixture
def web(tmp_path, monkeypatch):
    monkeypatch.setattr(cfg, "CONFIG_DIR", tmp_path / "cfg")
    monkeypatch.setattr(cfg, "CONFIG_FILE", tmp_path / "cfg" / "config.json")
    bdir = tmp_path / "backup"
    cfg.set_backup_dir(bdir)
    api = app_server.WebApi()
    token = app_server.load_token()
    srv = app_server.make_server(api, "127.0.0.1", 0, token)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    s = requests.Session()
    s.trust_env = False
    yield {"api": api, "base": base, "s": s, "token": token, "bdir": bdir}
    srv.shutdown()
    srv.server_close()


def test_token_required_then_cookie(web):
    s, base = web["s"], web["base"]
    assert s.get(base + "/").status_code == 403
    assert s.post(base + "/api/get_state", json={"args": []}).status_code == 403
    r = s.get(base + "/?token=" + web["token"])
    assert r.status_code == 200 and "window.pywebview" in r.text and "pywebviewready" in r.text
    st = s.post(base + "/api/get_state", json={"args": []}).json()
    assert st["backup_dir"] == str(web["bdir"])
    assert s.get(base + "/?token=wrong", cookies={}).status_code in (200, 403)


def test_token_file_private(web):
    p = cfg.CONFIG_DIR / "web_token"
    assert os.name == "nt" or p.stat().st_mode & 0o777 == 0o600
    assert app_server.load_token() == web["token"]


def test_unknown_method_rejected(web):
    s, base = web["s"], web["base"]
    s.get(base + "/?token=" + web["token"])
    assert s.post(base + "/api/_run_backup", json={"args": []}).status_code == 404
    assert s.post(base + "/api/__init__", json={"args": []}).status_code == 404


def test_events_long_poll(web):
    s, base, api = web["s"], web["base"], web["api"]
    s.get(base + "/?token=" + web["token"])
    threading.Timer(0.2, lambda: api._emit("log", line="привет")).start()
    r = s.get(base + "/api/events?after=0").json()
    assert r["events"][0]["type"] == "log" and r["events"][0]["line"] == "привет"
    api._emit("done", exit_code=0)
    r2 = s.get(base + f"/api/events?after={r['last']}").json()
    assert [e["type"] for e in r2["events"]] == ["done"]


def test_choose_dir_by_path(web, tmp_path):
    s, base = web["s"], web["base"]
    s.get(base + "/?token=" + web["token"])
    assert s.post(base + "/api/choose_dir", json={"args": []}).json()["ask_path"] is True
    assert "error" in s.post(base + "/api/choose_dir", json={"args": ["rel/dir"]}).json()
    new = tmp_path / "new-backup"
    r = s.post(base + "/api/choose_dir", json={"args": [str(new)]}).json()
    assert r["changed"] and cfg.get_backup_dir() == new


def test_viewer_and_files_no_traversal(web):
    s, base, bdir = web["s"], web["base"], web["bdir"]
    s.get(base + "/?token=" + web["token"])
    assert s.get(base + "/viewer").status_code == 404
    (bdir / "files").mkdir(parents=True)
    (bdir / "index.html").write_text("<h1>viewer</h1>", encoding="utf-8")
    (bdir / "files" / "a.pdf").write_bytes(b"%PDF-1.4")
    (bdir / "secret.txt").write_text("no", encoding="utf-8")
    assert s.get(base + "/viewer").text == "<h1>viewer</h1>"
    r = s.get(base + "/files/a.pdf")
    assert r.content == b"%PDF-1.4" and r.headers["content-type"] == "application/pdf"
    for bad in ("/files/..%2Fsecret.txt", "/files/%2E%2E%2Fsecret.txt", "/files/../secret.txt"):
        assert s.get(base + bad).status_code == 404


def test_web_backup_without_chrome_goes_direct(web, monkeypatch):
    from claude_data_backup import chrome_window
    monkeypatch.setattr(chrome_window, "available", lambda: False)
    api = web["api"]
    runs = []
    monkeypatch.setattr(api, "_run_cli", lambda via: runs.append(via) or (
        4, {"time": "t", "exit_code": 4, "mode_a": {"status": "error", "kind": "blocked"}}))
    api._busy.acquire()
    api._run_backup()
    assert runs == [False]


def test_print_url(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(cfg, "CONFIG_DIR", tmp_path)
    assert app_server.main(["--print-url", "--port", "8799"]) == 0
    out = capsys.readouterr().out.strip()
    assert out.startswith("http://127.0.0.1:8799/?token=") and json.dumps(out)


def test_web_backup_retries_through_chrome(web, monkeypatch):
    from claude_data_backup import chrome_window
    monkeypatch.setattr(chrome_window, "available", lambda: True)
    api = web["api"]
    runs = []

    def run(via):
        runs.append(via)
        kind = None if via else "blocked"
        return 0, {"time": "t", "exit_code": 0, "mode_a": {"status": "ok" if via else "error",
                                                          "kind": kind}}
    monkeypatch.setattr(api, "_run_cli", run)
    api._busy.acquire()
    api._run_backup()
    assert runs == [False, True]
    assert cfg.load_config().get("claude_via_browser") is True
    assert api._claude_via_browser() is True
    monkeypatch.setattr(chrome_window, "available", lambda: False)
    assert api._claude_via_browser() is False


def test_blocked_hint_mentions_chrome(web, monkeypatch):
    from claude_data_backup import chrome_window
    r = {"online": {"kind": "blocked", "error": "x"}}
    monkeypatch.setattr(chrome_window, "available", lambda: True)
    web["api"]._adjust_prep(r)
    assert "Google Chrome" in r["online"]["error"]
    monkeypatch.setattr(chrome_window, "available", lambda: False)
    web["api"]._adjust_prep(r)
    assert "Chrome" not in r["online"]["error"]


def test_display_env_from_desktop_process(monkeypatch, tmp_path):
    for k in ("DISPLAY", "WAYLAND_DISPLAY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(chrome_window_mod(), "_SESSION_PROCS", ())
    assert chrome_window_mod().display_env() == {}
    monkeypatch.setenv("DISPLAY", ":7")
    assert chrome_window_mod().display_env()["DISPLAY"] == ":7"


def chrome_window_mod():
    from claude_data_backup import chrome_window
    return chrome_window


@pytest.mark.skipif(not chrome_window_mod().find_chrome(), reason="нет Chrome")
def test_real_chrome_fetch_through_window(tmp_path):
    """Настоящий Chrome без экрана: fetch() страницы, JSON и двоичный файл."""
    import http.server
    from claude_data_backup.browser_bridge import BrowserSession
    from claude_data_backup.chrome_window import ChromeWindow

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            body = (b"%PDF\x00\xff" if self.path.endswith(".bin")
                    else b'[{"uuid":"o1"}]' if self.path.startswith("/api/")
                    else b"<p>ok</p>")
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream" if
                             self.path.endswith(".bin") else "application/json"
                             if self.path.startswith("/api/") else "text/html")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass
    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    win = ChromeWindow(f"http://127.0.0.1:{srv.server_address[1]}/", tmp_path / "p",
                       headless=True)
    try:
        import time
        time.sleep(1)
        sess = BrowserSession(win, "sk")
        r = sess._fetch_raw("/api/organizations", 20)
        assert r["status"] == 200 and json.loads(r["body"]) == [{"uuid": "o1"}]
        b = sess._fetch_raw("/api/f.bin", 20, binary=True)
        import base64
        assert base64.b64decode(b["body"]) == b"%PDF\x00\xff"
    finally:
        win.destroy()
        srv.shutdown()
