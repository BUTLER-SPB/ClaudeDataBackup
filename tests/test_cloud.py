"""Копия на Яндекс.Диске: настоящий rclone, вместо Диска — локальная папка."""
import os
import shutil
from pathlib import Path

import pytest

from claude_data_backup import app_web, cloud, config as cfg, snapshot

REAL_RCLONE = cloud._bin_path()
needs_rclone = pytest.mark.skipif(not REAL_RCLONE.is_file(), reason="rclone ещё не скачан")


@pytest.fixture
def disk(tmp_path, monkeypatch):
    """Пустой «Диск» и настройки во временной папке."""
    monkeypatch.setattr(cfg, "CONFIG_DIR", tmp_path / "cfg")
    monkeypatch.setattr(cfg, "CONFIG_FILE", tmp_path / "cfg" / "config.json")
    if REAL_RCLONE.is_file():
        cloud._bin_path().parent.mkdir(parents=True)
        shutil.copy2(REAL_RCLONE, cloud._bin_path())
    d = tmp_path / "disk"
    d.mkdir()
    cfg.set_backup_dir(tmp_path / "bk")
    return d


def connect(disk: Path, password=None):
    cloud._apply_conf({cloud.REMOTE: {"type": "alias", "remote": str(disk)}}, password)


def backup(tmp_path: Path) -> Path:
    b, m = tmp_path / "bk", snapshot.machine_id()
    for rel in (f"restore/{m}/manifest.json", f"restore/{m}/code/a.jsonl", "restore/other/manifest.json",
                "claude-code/x.jsonl", "index.html", "manifest.json", "desktop-conversations/u/c.json",
                "files/a.pdf", "from-yandex/z/manifest.json", ".backup.lock"):
        (b / rel).parent.mkdir(parents=True, exist_ok=True)
        (b / rel).write_text("секретный текст " + rel, encoding="utf-8")
    (b / f"restore/{m}/manifest.json").write_text(
        '{"files": {}, "claude_dir": "/x", "updated": "2026-01-01 00:00:00"}', encoding="utf-8")
    return b


def names(root: Path) -> set[str]:
    return {str(p.relative_to(root)).replace(os.sep, "/") for p in root.rglob("*") if p.is_file()}


@needs_rclone
@pytest.mark.parametrize("password", [None, "длинный пароль 1"])
def test_upload_and_download(disk, tmp_path, password):
    connect(disk, password)
    b, m = backup(tmp_path), snapshot.machine_id()
    assert cloud.upload(b)["status"] == "ok"
    ext = ".bin" if password else ""
    root = disk / cloud.ROOT
    assert names(root) == {x + ext for x in (
        "check.txt", f"{m}/manifest.json", f"{m}/restore/{m}/manifest.json", f"{m}/restore/{m}/code/a.jsonl",
        f"{m}/desktop-conversations/u/c.json", f"{m}/files/a.pdf")}
    leak = any("секретный".encode() in p.read_bytes() for p in root.rglob("*") if p.is_file())
    assert leak is (password is None)
    # Удалённое здесь на Диске остаётся
    (b / "files/a.pdf").unlink()
    assert cloud.upload(b)["status"] == "ok" and (root / m / f"files/a.pdf{ext}").is_file()
    assert cloud.state()["last"]["ok_time"] and cloud.list_machines() == [m]
    got = cloud.download(m)
    assert (got / m / "code/a.jsonl").read_text(encoding="utf-8").startswith("секретный")
    assert [s["name"] for s in snapshot.find_snapshots(got)] == [m]


@needs_rclone
def test_second_computer_needs_same_password(disk):
    connect(disk, "правильный пароль")
    if os.name == "posix":
        assert cloud.conf_path().stat().st_mode & 0o777 == 0o600
    assert "правильный" not in cloud.conf_path().read_text(encoding="utf-8")
    cloud.disconnect()
    for bad in ("другой пароль", None):
        with pytest.raises(cloud.CloudError) as e:
            connect(disk, bad)
        assert e.value.kind == "password" and not cloud.connected()
    connect(disk, "правильный пароль")
    assert cloud.encrypted()


@needs_rclone
def test_failed_reconnect_keeps_previous(disk):
    connect(disk)
    before = cloud.conf_path().read_bytes()
    with pytest.raises(cloud.CloudError):
        connect(disk, "пароль к открытой копии")
    assert cloud.conf_path().read_bytes() == before


@needs_rclone
def test_upload_error_is_reported_not_raised(disk, tmp_path):
    connect(disk)
    b = backup(tmp_path)
    cloud._write_conf({cloud.REMOTE: {"type": "alias", "remote": "nosuchremote:"}})
    st = cloud.upload(b)
    assert st["status"] == "error" and st["reason"] and cloud.state()["last"]["ok_time"] is None


@pytest.mark.parametrize("text,kind", [
    ("Failed: 401 Unauthorized", "auth"), ("oauth2: \"invalid_grant\"", "auth"),
    ("[507 - DiskFull] Insufficient storage", "space"), ("dial tcp: lookup x: no such host", "network"),
    ("something odd", "other")])
def test_explain(text, kind):
    assert cloud.explain(text).kind == kind


def test_tokens_are_masked():
    s = cloud._mask('{"access_token":"y0_AgAAAABsecretsecret","refresh_token":"1:abcDEF:zzz"} OAuth y0_AgAAAABsecretsecret')
    assert "secret" not in s and "abcDEF" not in s


def test_download_rejects_paths(disk):
    for bad in ("", "..", "a/b", "a\\b"):
        with pytest.raises(cloud.CloudError):
            cloud.download(bad)


def test_connect_flow_emits_result(disk, monkeypatch):
    class FakeLogin:
        url = "http://127.0.0.1:53682/auth?state=x"
        def wait_url(self): return self.url
        def wait_token(self): return "{}"
        def cancel(self): pass
    got = []
    monkeypatch.setattr(cloud, "Login", FakeLogin)
    monkeypatch.setattr(cloud, "finish_connect", lambda t, p: got.append(p))
    api = app_web.Api()
    monkeypatch.setattr(api, "_emit", lambda k, **d: got.append((k, d)))
    assert api.cloud_connect("пароль") == {"url": FakeLogin.url}
    for _ in range(100):
        if len(got) == 2:
            break
        __import__("time").sleep(0.01)
    assert got == ["пароль", ("cloud_connected", {"ok": True})]


def test_not_connected_state(disk):
    assert cloud.state()["connected"] is False
