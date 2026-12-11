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
        m = re.search(r"var id=(\d+);.*?fetch\((\".*?\")", script, re.S)
        if m:                                             # _FETCH_JS
            rid, path = int(m.group(1)), json.loads(m.group(2))
            self.results[rid] = self.api(path, self)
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
    srv = bridge_env(lambda p: {"status": 200, "body": "[]"})
    base = srv.url.rsplit("/", 1)[0]
    assert requests.get(f"{base}/wrong/fetch", params={"path": "/api/x"}).status_code == 403
    assert requests.get(f"{srv.url}/fetch", params={"path": "/logout"}).status_code == 403


def test_fetcher_through_bridge(bridge_env):
    seen = []

    def fetch(path):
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
    bridge_env(lambda p: CHALLENGE)
    f = ApiFetcher("sk")
    assert f.probe() is False and f.probe_error.kind == "blocked"


def test_fetcher_bridge_timeout_is_network(bridge_env, monkeypatch):
    monkeypatch.setattr(api_fetcher.time, "sleep", lambda s: None)
    bridge_env(lambda p: {"status": 0, "body": "проверка claude.ai не пройдена за 600 с"})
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
