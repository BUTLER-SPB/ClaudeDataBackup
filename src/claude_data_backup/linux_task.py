"""Ежедневный бэкап на Linux через cron пользователя (fork BUTLER-SPB, v0.7.0).

Тот же интерфейс, что у win_task / mac_task: install / remove / run_now / query /
is_ours. Строка crontab помечена комментарием MARK, остальные строки не трогаются.
Если сервер был выключен во время запуска, пропущенный бэкап не выполняется
(следующий — по расписанию).

У cron нет доступа к KWallet / Secret Service, поэтому ночной бэкап берёт ключ
claude.ai из ~/.claude-data-backup/session.key (его сохраняет «Подготовка»
или ручной бэкап).
"""
from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

from .win_task import DEFAULT_TIME, valid_time  # noqa: F401  (общие для платформ)

MARK = "# ClaudeDataBackup (BUTLER-SPB)"


def available() -> bool:
    return shutil.which("crontab") is not None


def program_args() -> list[str]:
    """Интерпретатор venv (не resolve(): симлинк venv/bin/python3 указывает на venv)."""
    py = Path(sys.prefix) / "bin" / "python3"
    if not py.exists():
        py = Path(sys.executable)
    return [str(py), "-m", "claude_data_backup.scheduled_run"]


def build_line(at: str, args: list[str]) -> str:
    h, m = (int(x) for x in at.split(":"))
    cmd = " ".join(shlex.quote(a) for a in args)
    return f"{m} {h} * * * PYTHONUTF8=1 LANG=C.UTF-8 {cmd} {MARK}"


def parse_line(line: str) -> dict | None:
    """Наша строка crontab → {at, execute, arguments}; чужая — None."""
    if MARK not in line or line.lstrip().startswith("#"):
        return None
    body = line.split(MARK, 1)[0].strip()
    try:
        parts = shlex.split(body)
        m, h = int(parts[0]), int(parts[1])
    except (ValueError, IndexError):
        return None
    cmd = [p for p in parts[5:] if "=" not in p or p.startswith("/")]
    return {"at": f"{h:02d}:{m:02d}",
            "execute": cmd[0] if cmd else "",
            "arguments": " ".join(cmd[1:])}


def _read() -> list[str]:
    try:
        r = subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return []
    if r.returncode != 0:          # "no crontab for user"
        return []
    return r.stdout.splitlines()


def _write(lines: list[str]) -> tuple[bool, str]:
    text = "\n".join(lines).rstrip("\n") + "\n" if lines else ""
    try:
        r = subprocess.run(["crontab", "-"], input=text, capture_output=True, text=True,
                           timeout=30)
    except (OSError, subprocess.SubprocessError) as e:
        return False, str(e)
    return r.returncode == 0, (r.stderr or "").strip()[-500:]


def install(at: str = DEFAULT_TIME) -> tuple[bool, str]:
    if not available():
        return False, "Нет crontab: установите пакет cron"
    if not valid_time(at):
        return False, f"Неверное время: {at!r} (нужно ЧЧ:ММ)"
    lines = [ln for ln in _read() if MARK not in ln]
    lines.append(build_line(at, program_args()))
    return _write(lines)


def remove() -> tuple[bool, str]:
    if not available():
        return True, ""
    lines = _read()
    kept = [ln for ln in lines if MARK not in ln]
    if kept == lines:
        return True, ""
    return _write(kept)


def run_now() -> tuple[bool, str]:
    try:
        subprocess.Popen(program_args(), start_new_session=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         env=dict(os.environ, PYTHONUTF8="1"))
    except OSError as e:
        return False, str(e)
    return True, ""


def next_run(at: str, now: datetime | None = None) -> datetime:
    now = now or datetime.now()
    h, m = (int(x) for x in at.split(":"))
    cand = now.replace(hour=h, minute=m, second=0, microsecond=0)
    return cand if cand > now else cand + timedelta(days=1)


def query() -> dict:
    found = None
    for ln in _read():
        found = parse_line(ln) or found
    if not found:
        return {"exists": False}
    info = {"exists": True, "state": "Ready", **found,
            "next_run": next_run(found["at"]).strftime("%Y-%m-%d %H:%M")}
    try:
        from . import config as cfg, history
        for rec in history.read(cfg.get_backup_dir(), 50):
            if rec.get("trigger") == "schedule":
                info["last_run"] = rec.get("time", "")[:16]
                info["last_result"] = rec.get("exit_code", 0)
                break
    except Exception:
        pass
    return info


def is_ours(info: dict) -> bool:
    args = program_args()
    return bool(info.get("exists")) and info.get("execute") == args[0] \
        and info.get("arguments") == " ".join(args[1:])
