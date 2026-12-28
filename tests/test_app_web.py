"""Тесты Python-части окна app_web (без запуска WebView)."""
from __future__ import annotations

import sys

import json
import subprocess
from pathlib import Path

import pytest

from claude_data_backup import app_web, config as cfg, history


@pytest.fixture
def tmp_config(tmp_path, monkeypatch):
    monkeypatch.setattr(cfg, "CONFIG_DIR", tmp_path / "cfg")
    monkeypatch.setattr(cfg, "CONFIG_FILE", tmp_path / "cfg" / "config.json")
    bdir = tmp_path / "backup"
    cfg.set_backup_dir(bdir)
    return bdir


def test_get_state_empty(tmp_config):
    s = app_web.Api().get_state()
    assert s["first_run"] is True
    assert s["has_backup"] is False and s["history"] == []
    assert s["backup_dir"] == str(tmp_config)
    json.dumps(s)  # всё должно сериализоваться для JS


def test_get_state_with_history(tmp_config):
    from datetime import datetime
    tmp_config.mkdir(parents=True)
    history.append(tmp_config, history.make_record(
        {"mode_c": {"status": "ok", "new": 2, "real": 2}}, 0, datetime.now()))
    s = app_web.Api().get_state()
    assert len(s["history"]) == 1 and s["history"][0]["exit_code"] == 0


def test_compact_prep_has_no_secrets():
    r = {"time": "t", "desktop": {"found": True, "profile": "p", "candidates": [1, 2]},
         "key": {"found": True, "source": "desktop", "stored": {"saved_at": "x"}},
         "claude_code": {"found": True, "projects_dir": "d", "sessions": {"real": 5}}}
    c = app_web._compact_prep(r)
    assert c["code"]["sessions"] == 5 and "candidates" not in c["desktop"]
    assert c["key"]["saved_at"] == "x"


@pytest.mark.skipif(sys.platform != "win32", reason="только Windows")
def test_read_key_timeout_relaunches_and_releases(monkeypatch, tmp_config):
    from claude_data_backup import desktop_control, paths
    launched = []
    monkeypatch.setattr(desktop_control, "current_relaunch_command", lambda: ["claude.exe"])
    monkeypatch.setattr(desktop_control, "launch", lambda cmd: launched.append(cmd) or True)
    monkeypatch.setattr(paths, "list_desktop_processes", lambda: [])   # Claude закрыт

    def hang(*a, **k):
        raise subprocess.TimeoutExpired(cmd="x", timeout=90)
    monkeypatch.setattr(app_web.subprocess, "run", hang)
    api = app_web.Api()
    res = api.read_key()
    assert res["ok"] is False and "остановлено" in res["error"]
    assert launched == [["claude.exe"]] and res["relaunched"] is True
    assert not api._busy.locked()            # окно не остаётся «занятым»


@pytest.mark.skipif(sys.platform != "win32", reason="только Windows")
def test_read_key_parses_helper_json(monkeypatch, tmp_config):
    from claude_data_backup import desktop_control, paths
    monkeypatch.setattr(desktop_control, "current_relaunch_command", lambda: None)
    monkeypatch.setattr(paths, "list_desktop_processes", lambda: [])

    class R:
        stdout = 'noise\n{"ok": true, "error": null, "relaunched": true}\n'
        stderr = ""
    monkeypatch.setattr(app_web.subprocess, "run", lambda *a, **k: R())
    assert app_web.Api().read_key()["ok"] is True


def test_quiet_prepare_keeps_previous_key_state(tmp_config, monkeypatch):
    from claude_data_backup import prepare
    conf = cfg.load_config()
    conf["last_prep"] = {"key": {"found": False, "error": "keychain"}, "online": {"checked": False}}
    cfg.save_config(conf)
    monkeypatch.setattr(prepare, "run_prepare", lambda **k: {
        "time": "t", "desktop": {"found": True}, "key": {"found": False, "error": "skipped"},
        "claude_code": {}})
    r = app_web.Api().prepare(False)
    assert r["key"]["error"] == "keychain"       # баннер «Разрешить доступ» не пропадает


def test_key_error_text_is_russian():
    assert "Разрешить всегда" in app_web.key_error_text("keychain")
    assert "журнал" in app_web.key_error_text("没找到 Cookies")   # сырой текст не показываем


def test_busy_blocks_parallel_operations(tmp_config):
    api = app_web.Api()
    api._busy.acquire()
    try:
        assert api.backup()["started"] is False
        assert api.read_key()["ok"] is False
    finally:
        api._busy.release()


def test_web_assets_packaged():
    idx = app_web.WEB_DIR / "index.html"
    html = idx.read_text(encoding="utf-8")
    assert "pywebviewready" in html and "onBackend" in html
    assert "http://" not in html and "https://" not in html   # без внешних ресурсов


# ---------- бэкап через окно claude.ai (v0.6.5) ----------

def _rec(kind):
    return {"time": "2099-01-01 00:00:00", "exit_code": 4 if kind else 0,
            "mode_a": {"status": "error" if kind else "ok", "kind": kind or ""}}


def test_blocked_backup_retries_through_window_and_remembers(tmp_config, monkeypatch):
    api = app_web.Api()
    runs = []
    monkeypatch.setattr(api, "_run_cli", lambda via: runs.append(via) or
                        (4, _rec("blocked") if not via else _rec(None)))
    events = []
    monkeypatch.setattr(api, "_emit", lambda kind, **d: events.append((kind, d)))
    api._busy.acquire()
    api._run_backup()
    assert runs == [False, True]
    assert events[-1][0] == "done" and events[-1][1]["record"]["mode_a"]["status"] == "ok"
    assert cfg.load_config().get("claude_via_browser") is True
    assert not api._busy.locked()
    runs.clear()
    api._busy.acquire()
    api._run_backup()
    assert runs == [True]                 # дальше — сразу через окно


def test_not_blocked_runs_once_directly(tmp_config, monkeypatch):
    api = app_web.Api()
    runs = []
    monkeypatch.setattr(api, "_run_cli", lambda via: runs.append(via) or (0, _rec(None)))
    monkeypatch.setattr(api, "_emit", lambda kind, **d: None)
    api._busy.acquire()
    api._run_backup()
    assert runs == [False] and not cfg.load_config().get("claude_via_browser")


def test_via_browser_from_older_blocked_record(tmp_config):
    from datetime import datetime
    tmp_config.mkdir(parents=True)
    history.append(tmp_config, history.make_record(
        {"mode_a": {"status": "error", "kind": "blocked"}}, 4, datetime.now()))
    history.append(tmp_config, history.make_record(
        {"mode_a": {"status": "ok", "count": 3}}, 0, datetime.now()))
    assert app_web.Api()._claude_via_browser() is True
