"""Причина сбоя проверки ключа claude.ai (ApiError.kind) — fork BUTLER-SPB.

Раньше любой сбой (нет связи, 403 от защиты, регион) показывался как
«sessionKey invalid», а окно предлагало перечитать ключ с перезапуском Desktop.
"""
from __future__ import annotations

import requests

from claude_data_backup import api_fetcher, prepare
from claude_data_backup import main as cli
from claude_data_backup.api_fetcher import ApiError, ApiFetcher


class Resp:
    def __init__(self, status=200, body="[]", ctype="application/json", headers=None):
        self.status_code = status
        self.text = body
        self.headers = {"content-type": ctype, **(headers or {})}

    def json(self):
        import json
        return json.loads(self.text)


def _fetcher(monkeypatch, responses):
    """ApiFetcher, у которого sess.get отдаёт responses по очереди (Resp или исключение)."""
    monkeypatch.setattr(api_fetcher.time, "sleep", lambda s: None)
    f = ApiFetcher("sk")
    seq = list(responses)

    def get(url, timeout=None):
        r = seq.pop(0)
        if isinstance(r, BaseException):
            raise r
        return r
    monkeypatch.setattr(f.sess, "get", get)
    return f


def test_probe_ok(monkeypatch):
    f = _fetcher(monkeypatch, [Resp(body='[{"uuid": "o1"}]')])
    assert f.probe() is True and f.probe_error is None


def test_network_error(monkeypatch):
    err = requests.exceptions.ConnectionError("Connection reset by peer")
    f = _fetcher(monkeypatch, [err, err])
    assert f.probe() is False
    assert f.probe_error.kind == "network"
    assert "Connection reset" in str(f.probe_error)


def test_403_json_is_auth(monkeypatch):
    body = '{"type":"error","error":{"type":"permission_error","message":"Invalid authorization"}}'
    f = _fetcher(monkeypatch, [Resp(403, body)] * 2)
    assert f.probe() is False
    assert f.probe_error.kind == "auth" and f.probe_error.status == 403


def test_401_is_auth_without_retry(monkeypatch):
    f = _fetcher(monkeypatch, [Resp(401, '{"error":"x"}')])
    assert f.probe() is False and f.probe_error.kind == "auth"


def test_403_cloudflare_is_blocked(monkeypatch):
    page = Resp(403, "<html>Just a moment...</html>", "text/html; charset=UTF-8",
                {"cf-mitigated": "challenge"})
    f = _fetcher(monkeypatch, [page, page])
    assert f.probe() is False and f.probe_error.kind == "blocked"


def test_403_html_without_cf_header_is_blocked(monkeypatch):
    page = Resp(403, "<html>Forbidden</html>", "text/html")
    f = _fetcher(monkeypatch, [page, page])
    assert f.probe() is False and f.probe_error.kind == "blocked"


def test_403_region(monkeypatch):
    body = '{"error":{"type":"permission_error","details":{"error_code":"unsupported_country"}}}'
    f = _fetcher(monkeypatch, [Resp(403, body)] * 2)
    assert f.probe() is False and f.probe_error.kind == "region"


def test_403_then_ok(monkeypatch):
    f = _fetcher(monkeypatch, [Resp(403, "<html/>", "text/html"), Resp(body='[{"uuid": "o1"}]')])
    assert f.probe() is True


def test_html_200_is_bad_response(monkeypatch):
    f = _fetcher(monkeypatch, [Resp(200, "<html>login</html>", "text/html")])
    assert f.probe() is False and f.probe_error.kind == "bad_response"


def test_empty_orgs(monkeypatch):
    f = _fetcher(monkeypatch, [Resp(body="[]")])
    assert f.probe() is False and f.probe_error.kind == "no_org"


def test_5xx_exhausted_is_http(monkeypatch):
    f = _fetcher(monkeypatch, [Resp(502, "bad gateway", "text/html")] * 2)
    assert f.probe() is False
    assert f.probe_error.kind == "http" and f.probe_error.status == 502


class _ProbeFail:
    kind = "network"

    def __init__(self, sk, sleep_between=0.5):
        self.probe_error = ApiError("No connection to claude.ai", kind=self.kind)

    def probe(self):
        return False


def test_mode_a_network_is_error_not_invalid_key(monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "ApiFetcher", _ProbeFail)
    monkeypatch.setattr(cli.cookies, "get_session_key", lambda: "sk")
    _convs, stats, _n, _u = cli._run_mode_a_core(tmp_path, lambda m: None)
    assert stats["status"] == "error" and stats["kind"] == "network"
    assert "sessionKey" not in stats["reason"]
    st = {"mode_a": stats, "mode_c": {"status": "ok"}}
    assert cli._determine_exit_code(st, "ac") == cli.EXIT_PARTIAL
    assert cli._determine_exit_code({"mode_a": stats}, "a") == cli.EXIT_ERROR


def test_mode_a_auth_still_auth_failure(monkeypatch, tmp_path):
    class AuthFail(_ProbeFail):
        kind = "auth"
    monkeypatch.setattr(cli, "ApiFetcher", AuthFail)
    monkeypatch.setattr(cli.cookies, "get_session_key", lambda: "sk")
    _convs, stats, _n, _u = cli._run_mode_a_core(tmp_path, lambda m: None)
    assert stats["status"] == "skipped" and stats["kind"] == "auth"
    assert cli._determine_exit_code({"mode_a": stats}, "a") == cli.EXIT_AUTH_FAILURE


def test_prepare_verify_online_reports_kind(monkeypatch):
    monkeypatch.setattr(api_fetcher, "ApiFetcher", _ProbeFail)
    r = prepare._verify_online("sk")
    assert r["ok"] is False and r["kind"] == "network"
    assert r["error"] == prepare.ONLINE_ERRORS["network"]
