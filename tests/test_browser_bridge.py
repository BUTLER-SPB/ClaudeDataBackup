"""Запросы к claude.ai через окно браузера и локальный мост (fork BUTLER-SPB, v0.6.3)."""
from __future__ import annotations

import json
import re

import pytest

from claude_data_backup import api_fetcher, browser_bridge
from claude_data_backup.api_fetcher import ApiFetcher
from claude_data_backup.browser_bridge import BridgeServer, BrowserSession

ORGS = json.dumps([{"uuid": "o1", "name": "Personal"}])
CHALLENGE = {"status": 403, "content_type": "text/html; charset=UTF-8",
             "cf_mitigated": "challenge", "body": "<html>Just a moment...</html>"}


class FakeWindow:
    """Окно pywebview: страница claude.ai, по желанию — проверка Cloudflare.

    challenge_polls: сколько опросов состояния страница остаётся проверкой
    (пользователь «проходит» её). api: функция path -> ответ fetch.
    """

    def __init__(self, api, challenge_polls=0):
        self.api = api
        self.challenge_polls = challenge_polls
        self.cookie = ""
        self.shown = False
        self.loads = []
        self.destroyed = False
        self.on_top = False
        self.results = {}

    def evaluate_js(self, script):
        if "_cf_chl_opt" in script:                       # _STATE_JS
            ch = self.challenge_polls > 0
            if ch:
                self.challenge_polls -= 1
            return json.dumps({"host": "claude.ai", "ready": "complete", "challenge": ch})
        if "max-age=0" in script:
            self.cookie = ""
            return 1
        if script.startswith("document.cookie="):
            self.cookie = json.loads(script[len("document.cookie="):-2])
            return 1
        m = re.search(r"var id=(\d+),bin=(true|false);.*?fetch\((\".*?\")", script, re.S)
        if m:                                             # _FETCH_JS
            rid, binary, path = int(m.group(1)), m.group(2) == "true", json.loads(m.group(3))
            res = self.api(path, self)
            if binary and res.get("status") == 200:
                import base64
                res = dict(res, body=base64.b64encode(res["body"].encode("latin-1")).decode(),
                           base64=True)
            self.results[rid] = res
            return 1
        m = re.search(r"window.__cdb\[(\d+)\]", script)
        if m:                                             # _POLL_JS
            v = self.results.pop(int(m.group(1)), None)
            return json.dumps(v) if v is not None else None
        raise AssertionError(script[:80])

    def load_url(self, url):
        self.loads.append(url)

    def show(self):
        self.shown = True

    def restore(self):
        pass

    def hide(self):
        self.shown = False

    def destroy(self):
        self.destroyed = True


def ok_api(path, win):
    assert "sessionKey=sk-test" in win.cookie
    return {"status": 200, "content_type": "application/json", "cf_mitigated": "",
            "body": ORGS if path == "/api/organizations" else json.dumps({"path": path})}


def _session(win, statuses=None):
    return BrowserSession(win, "sk-test", on_status=(statuses.append if statuses is not None
                                                     else None), sleep=lambda s: None)


def test_fetch_without_challenge_stays_hidden():
    win = FakeWindow(ok_api)
    s = _session(win)
    r = s.fetch("/api/organizations/o1/chat_conversations")
    assert r["status"] == 200 and json.loads(r["body"]) == {
        "path": "/api/organizations/o1/chat_conversations"}
    assert not win.shown and win.loads == []


def test_challenge_shows_window_until_user_passes(monkeypatch):
    monkeypatch.setattr(browser_bridge, "SHOW_AFTER_S", 0)
    statuses: list[str] = []
    win = FakeWindow(ok_api, challenge_polls=3)
    s = _session(win, statuses)
    assert s.ensure_ready() is None
    assert not win.shown                     # после проверки окно снова скрыто
    assert any("не робот" in m for m in statuses)
    assert any("пройдена" in m for m in statuses)


def test_api_challenge_opens_challenge_page():
    calls = {"n": 0}

    def api(path, win):
        calls["n"] += 1
        return CHALLENGE if calls["n"] == 1 else ok_api(path, win)
    win = FakeWindow(api)
    s = _session(win)
    assert s.ensure_ready() is None
    assert win.loads == [browser_bridge.PROBE_URL]


def test_rejected_key_is_returned_not_waited():
    def api(path, win):
        return {"status": 403, "content_type": "application/json", "cf_mitigated": "",
                "body": '{"error":{"type":"permission_error"}}'}
    s = _session(FakeWindow(api))
    r = s.ensure_ready()
    assert r["status"] == 403 and not browser_bridge.is_challenge(r)


def test_challenge_not_passed_times_out():
    t = {"now": 0.0}

    def sleep(sec):
        t["now"] += sec
    win = FakeWindow(ok_api, challenge_polls=10_000)
    s = BrowserSession(win, "sk-test", sleep=sleep, clock=lambda: t["now"])
    r = s.ensure_ready(timeout=30)
    assert r["status"] == 0 and "не пройдена" in r["body"]
    assert win.shown


def test_close_removes_key():
    win = FakeWindow(ok_api)
    s = _session(win)
    s.ensure_ready()
    s.close()
    assert win.cookie == "" and win.destroyed


# ---------- мост + ApiFetcher ----------

@pytest.fixture
def bridge_env(monkeypatch):
    servers = []

    def start(fetch):
        srv = BridgeServer(fetch).start()
        servers.append(srv)
        monkeypatch.setenv(api_fetcher.BRIDGE_ENV, srv.url)
        return srv
    yield start
    for srv in servers:
        srv.close()


def test_bridge_rejects_wrong_token_and_non_api(bridge_env):
    import requests
    srv = bridge_env(lambda p, binary=False: {"status": 200, "body": "[]"})
    base = srv.url.rsplit("/", 1)[0]
    assert requests.get(f"{base}/wrong/fetch", params={"path": "/api/x"}).status_code == 403
    assert requests.get(f"{srv.url}/fetch", params={"path": "/logout"}).status_code == 403


def test_fetcher_through_bridge(bridge_env):
    seen = []

    def fetch(path, binary=False):
        seen.append(path)
        return {"status": 200, "content_type": "application/json", "cf_mitigated": "",
                "body": ORGS}
    bridge_env(fetch)
    f = ApiFetcher("sk")
    assert f.probe() is True
    assert f.list_organizations()[0]["uuid"] == "o1"
    assert seen == ["/api/organizations"]


def test_fetcher_bridge_challenge_is_blocked(bridge_env, monkeypatch):
    monkeypatch.setattr(api_fetcher.time, "sleep", lambda s: None)
    bridge_env(lambda p, binary=False: CHALLENGE)
    f = ApiFetcher("sk")
    assert f.probe() is False and f.probe_error.kind == "blocked"


def test_fetcher_bridge_timeout_is_network(bridge_env, monkeypatch):
    monkeypatch.setattr(api_fetcher.time, "sleep", lambda s: None)
    bridge_env(lambda p, binary=False: {"status": 0,
                                        "body": "проверка claude.ai не пройдена за 600 с"})
    f = ApiFetcher("sk")
    assert f.probe() is False and f.probe_error.kind == "network"
    assert "не пройдена" in str(f.probe_error)


def test_fetcher_end_to_end_with_browser_session(bridge_env):
    """ApiFetcher → мост → BrowserSession → окно с проверкой → ответ."""
    win = FakeWindow(ok_api, challenge_polls=2)
    s = _session(win)
    bridge_env(s.fetch)
    f = ApiFetcher("sk")
    assert f.probe() is True


# ---------- файлы (PDF, картинки) ----------

PDF = "%PDF-1.4 \x00\x01\xff binary"


def _api_files():
    return [{"uuid": "f-doc", "name": "plan", "kind": "document", "preview_url": None,
             "document_url": "/api/org/files/f-doc/document_pdf"},
            {"uuid": "f-img", "name": "photo.png", "kind": "image",
             "preview_url": "/api/org/files/f-img/preview", "document_url": None}]


def test_files_downloaded_through_browser_window(bridge_env, tmp_path):
    from claude_data_backup import file_extractor

    def api(path, win):
        return {"status": 200, "content_type": "application/pdf" if "pdf" in path else "image/png",
                "cf_mitigated": "", "body": PDF}
    win = FakeWindow(api, challenge_polls=1)
    bridge_env(_session(win).fetch)
    index: dict = {}
    n = file_extractor._download_api_files(_api_files(), tmp_path, index, "sk")
    assert n == 2
    assert (tmp_path / "f-doc.pdf").read_bytes() == PDF.encode("latin-1")
    assert (tmp_path / "f-img_preview.png").read_bytes() == PDF.encode("latin-1")


def test_direct_download_stops_after_protection_refusals(monkeypatch, tmp_path):
    from claude_data_backup import file_extractor
    monkeypatch.delenv(api_fetcher.BRIDGE_ENV, raising=False)
    calls = []

    class R:
        status_code = 403
        headers = {"content-type": "text/html", "cf-mitigated": "challenge"}
        text = "<html>Just a moment...</html>"

    monkeypatch.setattr(file_extractor.requests.Session, "get",
                        lambda self, url, timeout=None: calls.append(url) or R())
    files = [dict(_api_files()[0], uuid=f"f{i}") for i in range(10)]
    msgs: list[str] = []
    index: dict = {}
    assert file_extractor._download_api_files(files, tmp_path, index, "sk", msgs.append) == 0
    assert len(calls) == file_extractor.BLOCKED_STOP_AFTER
    assert index == {}                       # не помечены — скачаются в следующий раз


def test_closed_window_is_noticed_at_once():
    """Окно закрыли посреди запроса — ошибка сразу, без ожидания таймаута."""
    slept = []

    class W(FakeWindow):
        closed = False

        def evaluate_js(self, script):
            if "window.__cdb[" in script and "fetch(" not in script:
                self.closed = True             # закрыли, пока ждали ответа
                return None
            return super().evaluate_js(script)
    w = W(lambda path, win: {"status": 200, "content_type": "application/json", "cf_mitigated": "", "body": "[]"})
    s = browser_bridge.BrowserSession(w, "sk", sleep=slept.append)
    s._ready = True
    assert "закрыли" in s.fetch("/api/x")["body"] and not slept
    assert "закрыли" in s.fetch("/api/y")["body"]
    s._ready = False
    assert "закрыли" in s.fetch("/api/z")["body"] and not slept
