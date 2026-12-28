"""Снимок для восстановления и восстановление: только временные папки."""
import json
import os
from pathlib import Path

import pytest

from claude_data_backup import paths, snapshot

ACC, ORG = "acc-old", "org-old"
SID = "11111111-1111-1111-1111-111111111111"


def w(p: Path, text: str, mtime: int | None = None) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8", newline="\n")
    if mtime:
        os.utime(p, (mtime, mtime))
    return p


def line(cwd: str, text: str = "привет") -> str:
    return json.dumps({"type": "user", "cwd": cwd, "message": text},
                      ensure_ascii=False, separators=(",", ":")) + "\n"


class PC:
    """Компьютер: свои home, ~/.claude и профиль Desktop."""
    def __init__(self, root: Path):
        self.home = root
        self.code = root / ".claude"
        self.code_json = root / ".claude.json"
        self.desktop = root / "Claude"
        for d in (self.code, self.desktop):
            d.mkdir(parents=True)

    @property
    def dirs(self) -> dict:
        return {"code": self.code, "code_json": self.code_json, "desktop": self.desktop}


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(snapshot.cfg, "CONFIG_DIR", tmp_path / "cfg")
    monkeypatch.setattr(paths, "list_desktop_processes", lambda: [])


@pytest.fixture
def old(tmp_path, monkeypatch) -> PC:
    pc = PC(tmp_path / "old")
    monkeypatch.setattr(snapshot.Path, "home", classmethod(lambda c: pc.home))
    proj = str(pc.home / "work")
    folder = pc.code / "projects" / snapshot.encode_project(proj)
    w(folder / f"{SID}.jsonl", line(proj) + line(proj + "/sub", f"путь {proj} в тексте"), 1_700_000_000)
    w(folder / SID / "subagents" / "agent-a.jsonl", line(proj))
    w(folder / SID / "tool-results" / "x.txt", "вывод")
    w(folder / "memory" / "MEMORY.md", "# память")
    w(pc.code / "skills" / "s" / "SKILL.md", "скилл")
    w(pc.code / "history.jsonl", '{"display":"a"}\n')
    w(pc.code / ".credentials.json", "СЕКРЕТ-ВХОД")
    w(pc.code / "settings.json", json.dumps({"theme": "dark", "env": {"MY_API_KEY": "СЕКРЕТ-ENV"}}))
    w(pc.code_json, json.dumps({
        "oauthAccount": {"emailAddress": "СЕКРЕТ-АККАУНТ"},
        "mcpServers": {"m": {"command": "x", "args": ["--token", "СЕКРЕТ-ARG", "--api-key=СЕКРЕТ-ARG2", proj],
                             "env": {"PASSWORD": "СЕКРЕТ-PW", "HOST": "h"}},
                       "h": {"url": "https://u:СЕКРЕТ-URL@h/x?token=СЕКРЕТ-Q&a=1",
                             "headers": {"X-Any": "СЕКРЕТ-HDR"}}}}))
    w(pc.desktop / "Cookies", "СЕКРЕТ-КУКИ")
    w(pc.desktop / "config.json", json.dumps({"oauth:tokenCache": "СЕКРЕТ-ТОКЕН"}))
    w(pc.desktop / "Cache" / "data", "кэш")
    w(pc.desktop / "claude-code-sessions" / ACC / ORG / "local_1.json",
      json.dumps({"cwd": proj, "cliSessionId": SID, "title": proj}))
    w(pc.desktop / "claude_desktop_config.json",
      json.dumps({"preferences": {"groups": {f"{ACC}/{ORG}": ["g"]}}}))
    return pc


def snap(pc: PC, tmp_path: Path) -> Path:
    st = snapshot.create(tmp_path / "bk", machine="pc", **pc.dirs)
    assert st["status"] == "ok", st
    return tmp_path / "bk" / "restore" / "pc"


def tree(root: Path) -> dict:
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_no_secrets_or_caches_in_snapshot(old, tmp_path):
    s = snap(old, tmp_path)
    for name, data in tree(s).items():
        assert "СЕКРЕТ".encode() not in data, name
        assert "Cookies" not in name and "Cache" not in name and "credentials" not in name
    mcp = json.loads((s / "code.json").read_text(encoding="utf-8"))["mcpServers"]
    assert mcp["m"]["env"]["HOST"] == "h" and mcp["m"]["args"][-1] == str(old.home / "work")
    secrets = json.loads((s / "manifest.json").read_text(encoding="utf-8"))["secrets"]
    assert "mcpServers.m.env.PASSWORD" in secrets and "env.MY_API_KEY" in secrets


def test_secret_label():
    assert snapshot._secret_label("mcpServers.duplicati.headers.Authorization") == "MCP duplicati: Authorization"
    assert snapshot._secret_label("mcpServers.x.args") == "MCP x"
    assert snapshot._secret_label("env.MY_KEY") == "env.MY_KEY"


def test_second_run_copies_nothing_and_keeps_deleted(old, tmp_path):
    s = snap(old, tmp_path)
    assert snapshot.create(tmp_path / "bk", machine="pc", **old.dirs)["copied"] == 0
    src = next((old.code / "projects").glob(f"*/{SID}.jsonl"))
    src.unlink()
    st = snapshot.create(tmp_path / "bk", machine="pc", **old.dirs)
    assert st["kept_deleted"] == 1 and st["sessions"] == 1
    assert list(s.glob(f"code/projects/*/{SID}.jsonl"))


def test_shorter_source_keeps_previous(old, tmp_path):
    s = snap(old, tmp_path)
    src = next((old.code / "projects").glob(f"*/{SID}.jsonl"))
    src.write_text("{}\n", encoding="utf-8", newline="\n")
    snapshot.create(tmp_path / "bk", machine="pc", **old.dirs)
    assert "привет" in next(s.glob(f"code/projects/*/{SID}.jsonl.prev")).read_text(encoding="utf-8")


def test_plan_changes_nothing(old, tmp_path):
    s = snap(old, tmp_path)
    new = PC(tmp_path / "new")
    r = snapshot.restore(s, home=new.home, **new.dirs)
    assert (r.new_sessions, r.error) == (1, None)
    assert tree(new.home) == {} and not (tmp_path / "cfg").exists()


def test_restore_on_other_computer_and_account(old, tmp_path):
    s = snap(old, tmp_path)
    new = PC(tmp_path / "new")
    w(new.desktop / "config.json", json.dumps({"lastKnownAccountUuid": "acc-new", "lastActiveOrgUuid": "org-new"}))
    r = snapshot.restore(s, apply=True, home=new.home, **new.dirs)
    assert not r.error and not r.failed and not r.damaged and r.new_sessions == 1 and r.account_changed
    proj = str(new.home / "work")
    f = new.code / "projects" / snapshot.encode_project(proj)
    rows = [json.loads(x) for x in (f / f"{SID}.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [x["cwd"] for x in rows] == [proj, str(new.home / "work" / "sub")]
    assert str(old.home / "work") in rows[1]["message"]          # текст переписки не тронут
    assert int((f / f"{SID}.jsonl").stat().st_mtime) == 1_700_000_000
    assert (f / SID / "subagents" / "agent-a.jsonl").is_file()
    assert (f / "memory" / "MEMORY.md").is_file()
    rec = json.loads((new.desktop / "claude-code-sessions/acc-new/org-new/local_1.json").read_text(encoding="utf-8"))
    assert rec["cwd"] == proj and rec["cliSessionId"] == SID
    groups = json.loads((new.desktop / "claude_desktop_config.json").read_text(encoding="utf-8"))
    assert groups["preferences"]["groups"] == {"acc-new/org-new": ["g"]}
    assert json.loads((new.code / "settings.json").read_text(encoding="utf-8"))["cleanupPeriodDays"] == snapshot.KEEP_DAYS
    assert r.missing[0]["now"] == proj
    # Повтор ничего не меняет
    before = tree(new.home)
    r2 = snapshot.restore(s, apply=True, home=new.home, **new.dirs)
    assert (r2.new_sessions, r2.same_sessions, r2.new_files, r2.merged) == (0, 1, 0, [])
    assert tree(new.home) == before


def test_restore_never_overwrites_newer(old, tmp_path):
    s = snap(old, tmp_path)
    src = next((old.code / "projects").glob(f"*/{SID}.jsonl"))
    longer = src.read_text(encoding="utf-8") + line("x", "новее")
    src.write_text(longer, encoding="utf-8", newline="\n")
    w(old.code / "skills/s/SKILL.md", "мой новый")
    w(old.code / "settings.json", json.dumps({"theme": "light"}))
    r = snapshot.restore(s, apply=True, home=old.home, **old.dirs)
    assert r.kept_sessions == 1 and src.read_text(encoding="utf-8") == longer
    assert (old.code / "skills/s/SKILL.md").read_text(encoding="utf-8") == "мой новый"
    assert json.loads((old.code / "settings.json").read_text(encoding="utf-8"))["theme"] == "light"
    assert json.loads(old.code_json.read_text(encoding="utf-8"))["mcpServers"]["m"]["env"]["PASSWORD"] == "СЕКРЕТ-PW"


def test_truncated_session_is_completed_with_copy(old, tmp_path):
    s = snap(old, tmp_path)
    src = next((old.code / "projects").glob(f"*/{SID}.jsonl"))
    full = src.read_text(encoding="utf-8")
    src.write_text(full.splitlines(True)[0], encoding="utf-8", newline="\n")
    r = snapshot.restore(s, apply=True, home=old.home, **old.dirs)
    assert r.updated_sessions == 1 and src.read_text(encoding="utf-8") == full
    assert any(p.name == src.name for p in Path(r.saved_to).rglob("*.jsonl"))


def test_damaged_file_and_bad_manifest_path_are_skipped(old, tmp_path):
    s = snap(old, tmp_path)
    f = next(s.glob("code/skills/s/SKILL.md"))
    f.write_text("СКИЛЛ", encoding="utf-8", newline="\n")
    m = json.loads((s / "manifest.json").read_text(encoding="utf-8"))
    m["files"]["code/../../evil"] = {"s": 1, "m": 1, "h": ""}
    (s / "manifest.json").write_text(json.dumps(m), encoding="utf-8", newline="\n")
    new = PC(tmp_path / "new")
    r = snapshot.restore(s, apply=True, home=new.home, **new.dirs)
    assert set(r.damaged) == {"code/skills/s/SKILL.md", "code/../../evil"}
    assert not (new.code / "skills/s/SKILL.md").exists()


def test_deleted_by_user_not_returned(old, tmp_path):
    s = snap(old, tmp_path)
    d = old.desktop / "claude-code-sessions" / ACC / ORG
    (d / "local_1.json").unlink()
    w(d / "deleted_1", "1")
    snapshot.restore(s, apply=True, home=old.home, **old.dirs)
    assert not (d / "local_1.json").exists()


def test_running_desktop_blocks_apply_only(old, tmp_path, monkeypatch):
    s = snap(old, tmp_path)
    monkeypatch.setattr(paths, "list_desktop_processes",
                        lambda: [paths.ProcInfo(1, "/x/claude-desktop", "/x/claude-desktop")])
    new = PC(tmp_path / "new")
    assert snapshot.restore(s, home=new.home, **new.dirs).error is None
    assert "закройте" in snapshot.restore(s, apply=True, home=new.home, **new.dirs).error
    assert tree(new.home) == {}
    r = snapshot.restore(s, apply=True, code_only=True, home=new.home, **new.dirs)
    assert r.error is None and r.new_sessions == 1 and not list(new.desktop.iterdir())


@pytest.mark.parametrize("src,dst,p,want", [
    (r"C:\Users\ANNA", "/home/anna", r"C:\Users\ANNA\a\b", "/home/anna/a/b"),
    (r"C:\Users\ANNA", "/home/anna", r"c:\users\anna", "/home/anna"),
    (r"C:\Users\ANNA", "/home/anna", r"C:\Users\ANNABEL\a", r"C:\Users\ANNABEL\a"),
    (r"D:\WORKS", "/home/anna/WORKS", "D:/WORKS/x", "/home/anna/WORKS/x"),
    ("/home/anna", r"C:\Users\ANNA", "/home/anna/a/b", r"C:\Users\ANNA\a\b"),
    ("/home/anna", "/Users/anna", "/home/Anna/a", "/home/Anna/a"),
])
def test_path_map(src, dst, p, want):
    assert snapshot.PathMap([(src, dst)]).path(p) == want


def test_windows_snapshot_to_linux(tmp_path):
    """Снимок с Windows: cwd с обратными чертами, папка D--WORKS."""
    s = tmp_path / "bk" / "restore" / "win"
    body = line("D:\\WORKS\\Проект")
    rel = "code/projects/D--WORKS-------/" + SID + ".jsonl"
    w(s / rel, body)
    import hashlib
    raw = body.encode()
    w(s / "manifest.json", json.dumps({
        "format": 1, "home": "C:\\Users\\ANNA", "claude_dir": "C:\\Users\\ANNA\\.claude",
        "desktop_dir": "C:\\Users\\ANNA\\AppData\\Roaming\\Claude",
        "files": {rel: {"s": len(raw), "m": 1_700_000_000_000_000_000, "h": hashlib.sha256(raw).hexdigest()}}}))
    new = PC(tmp_path / "new")
    r = snapshot.restore(s, home=new.home, **new.dirs)
    assert r.missing == [{"path": "D:\\WORKS\\Проект", "now": "D:\\WORKS\\Проект", "sessions": 1}]
    r = snapshot.restore(s, apply=True, mapping=[("D:\\WORKS", "/srv/git")], home=new.home, **new.dirs)
    assert not r.error and not r.damaged and not r.failed
    got = list((new.code / "projects").glob("*/*.jsonl"))
    assert [g.parent.name for g in got] == [snapshot.encode_project("/srv/git/Проект")]
    assert json.loads(got[0].read_text(encoding="utf-8"))["cwd"] == "/srv/git/Проект"


def test_find_snapshots_ignores_backup_manifest(old, tmp_path):
    s = snap(old, tmp_path)
    w(tmp_path / "bk" / "manifest.json", '{"conversations": {}}')
    for root in (tmp_path / "bk", tmp_path / "bk" / "restore", s):
        assert [x["name"] for x in snapshot.find_snapshots(root)] == ["pc"]
    assert snapshot.find_snapshots(tmp_path / "none") == []


def test_forked_session_keeps_own_id(tmp_path):
    """Продолженная сессия начинается строками родителя — id из имени файла."""
    from claude_data_backup import cli_exporter, html_viewer
    own = "22222222-2222-2222-2222-222222222222"
    text = "".join(json.dumps({"type": "user", "sessionId": s, "message": {"content": "x"}}) + "\n" for s in (SID, own))
    assert cli_exporter.parse_session(w(tmp_path / f"{own}.jsonl", text), "real", "p").session_id == own
    copy = w(tmp_path / f"2026-01-01__x__{own[:8]}.jsonl", text)
    assert html_viewer._parse_jsonl_to_session(copy, "p")["uuid"] == own
