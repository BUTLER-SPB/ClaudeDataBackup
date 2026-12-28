"""Снимок для восстановления и само восстановление (fork BUTLER-SPB, v0.8.0).

Обычный бэкап (`desktop-conversations/`, `claude-code/`) — для чтения. Снимок —
для работы дальше: в `<папка бэкапа>/restore/<компьютер>_<пользователь>/` лежат
файлы в том виде, в каком их ждёт Claude:

  code/          из ~/.claude: сессии с подагентами, вывод инструментов, память,
                 скиллы, агенты, настройки, история запросов
  code.json      MCP-серверы и проекты из ~/.claude.json
  desktop/       из профиля Claude Desktop: список сессий вкладки Code (название,
                 папка, архив), группы боковой панели, задачи Cowork, рабочие папки
  manifest.json  размеры, время и SHA-256 файлов, исходные пути

Правила снимка:
- входы не копируются: ни .credentials.json, ни Cookies, ни config.json; токены
  MCP и ключи в настройках заменяются меткой SECRET_MARK;
- удалённое в Claude остаётся в снимке (Claude Code сам стирает сессии старше
  30 дней), файл сессии не заменяется более коротким без копии `.prev`.

Правила восстановления:
- ничего не удаляется; имеющийся файл заменяется, только если это та же сессия,
  но короче, чем в снимке. Настройки дополняются недостающим;
- прежние версии изменённых файлов — в ~/.claude-data-backup/pre-restore/<время>/;
- пути переводятся на новый компьютер (другой пользователь, другая ОС, --map).

Обычные чаты claude.ai хранятся на серверах Anthropic и появляются сами после
входа в тот же аккаунт; загрузить их в другой аккаунт нельзя — их копия для
чтения есть в просмотрщике.

Команда: claude-backup-restore [ПАПКА] [--apply] [--map ОТКУДА=КУДА] [--code-only]
"""
from __future__ import annotations

import argparse
import errno
import getpass
import hashlib
import json
import os
import platform
import re
import shutil
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

from . import __version__, paths
from . import config as cfg
from .log import get_logger

log = get_logger(__name__)

SNAP_DIR = "restore"
FORMAT = 1
SECRET_MARK = "<введите заново>"
KEEP_DAYS = 3650                       # cleanupPeriodDays после восстановления
_CHUNK = 1 << 20

# ~/.claude — что нужно, чтобы продолжить работу. Кэши, журналы и входы — нет.
CODE_DIRS = ("projects", "agents", "agent-memory", "commands", "skills", "rules", "hooks",
             "output-styles", "themes", "workflows", "plans", "tasks", "todos",
              "file-history", "scheduled-tasks")
CODE_FILES = ("CLAUDE.md", "keybindings.json", "history.jsonl")
CODE_JSON = ("settings.json", "settings.local.json")
# Профиль Claude Desktop
DESKTOP_DIRS = ("claude-code-sessions", "local-agent-mode-sessions", "scratch-workspaces",
                "typed-artifacts", "side-session-notes")
DESKTOP_JSON = ("claude_desktop_config.json",)

_SKIP_DIRS = {"node_modules", "__pycache__", ".venv", "venv", "plugin-mcp-auth", "plugin-mcp",
              "ccd-session-secrets", "waiting-input"}
_SKIP_FILES = re.compile(r"^(\.credentials\.json|\.env(\..+)?|host-creds-.*\.json|link-key|"
                         r"reset-app-data|cowork-enabled-cli-ops\.json|ccd-environment-config\.json|"
                         r"account-plugins-sent\.json|\.claude\.json|.*\.(pem|key|pfx|p12)|id_(rsa|ed25519|ecdsa)|"
                         r".*\.cdb-tmp|\.DS_Store|Thumbs\.db)$", re.I)
_SECRET_NAME = re.compile(r"token|secret|passw|passwd|api[-_]?key|apikey|auth|credential|"
                          r"private[-_]?key|session[-_]?key|cookie|^key$|_key$|-key$", re.I)

Log = Callable[[str], None]


# ────────────────────────── файлы ──────────────────────────

def _lp(p: Path | str) -> str:
    """Windows: путь длиннее 260 символов открывается только с префиксом \\\\?\\."""
    s = str(p)
    if sys.platform != "win32" or s.startswith("\\\\?\\"):
        return s
    s = os.path.abspath(s)
    return "\\\\?\\UNC\\" + s[2:] if s.startswith("\\\\") else "\\\\?\\" + s


def _exists(p: Path) -> bool:
    return os.path.lexists(_lp(p))


def _write_atomic(dst: Path, chunks: Iterable[bytes], mtime_ns: int | None = None,
                  mode: int | None = None) -> tuple[int, str]:
    """Записать через временный файл; вернуть (размер, sha256)."""
    os.makedirs(_lp(dst.parent), exist_ok=True)
    tmp = dst.with_name(dst.name + ".cdb-tmp")
    h, size = hashlib.sha256(), 0
    try:
        with open(_lp(tmp), "wb") as f:
            if mode is not None and os.name == "posix":
                os.fchmod(f.fileno(), mode)
            for c in chunks:
                f.write(c)
                h.update(c)
                size += len(c)
        if mtime_ns is not None:
            os.utime(_lp(tmp), ns=(mtime_ns, mtime_ns))
        os.replace(_lp(tmp), _lp(dst))
    except BaseException:
        try:
            os.unlink(_lp(tmp))
        except OSError:
            pass
        raise
    return size, h.hexdigest()


def _read_chunks(p: Path) -> Iterator[bytes]:
    with open(_lp(p), "rb") as f:
        while c := f.read(_CHUNK):
            yield c


def _sha(p: Path, first: int | None = None) -> str:
    """SHA-256 файла (или его первых first байт)."""
    h, left = hashlib.sha256(), first
    for c in _read_chunks(p):
        if left is not None:
            c = c[:left]
            left -= len(c)
        h.update(c)
        if left == 0:
            break
    return h.hexdigest()


def _load_json(p: Path) -> Any:
    try:
        with open(_lp(p), encoding="utf-8-sig") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _dump(o: Any) -> bytes:
    return json.dumps(o, ensure_ascii=False, indent=2).encode("utf-8")


def _walk(root: Path) -> Iterator[tuple[Path, str]]:
    """(файл, путь относительно root через «/»). Ссылки раскрываются, без петель."""
    seen: set[str] = set()
    for d, dirs, files in os.walk(_lp(root), followlinks=True):
        real = os.path.realpath(d)
        if real in seen:
            dirs[:] = []
            continue
        seen.add(real)
        dirs[:] = sorted(x for x in dirs if x not in _SKIP_DIRS)
        for n in sorted(files):
            if _SKIP_FILES.match(n):
                continue
            full = os.path.join(d, n)
            if os.path.isfile(full):
                rel = os.path.relpath(full, _lp(root)).replace(os.sep, "/")
                yield root / rel, rel


# ────────────────────────── секреты ──────────────────────────

def redact(o: Any, found: list[str], where: str = "") -> Any:
    """Копия настроек без ключей и токенов; в found — что придётся ввести заново."""
    def hide(name: str) -> str:
        found.append(name)
        return SECRET_MARK

    def args(items: list, at: str) -> list:
        out, secret_next = [], False
        for x in items:
            if not isinstance(x, str):
                out.append(redact(x, found, at))
                continue
            flag, eq, val = x.partition("=")
            if secret_next:
                out.append(hide(at))
                secret_next = False
            elif eq and val and _SECRET_NAME.search(flag):
                out.append(f"{flag}={hide(at)}")
            elif re.search(r"\bBearer\s+\S|^[\w-]*(auth|token|key)[\w-]*\s*:\s*\S", x, re.I):
                out.append(x.split(":", 1)[0] + ": " + hide(at) if ":" in x else hide(at))
            else:
                secret_next = x.startswith("-") and bool(_SECRET_NAME.search(x))
                out.append(url(x, at))
        return out

    def url(s: str, at: str) -> str:
        if not re.match(r"^[a-z][a-z0-9+.-]*://", s, re.I):
            return s
        s2 = re.sub(r"(://)[^/@\s]+@", lambda m: m.group(1) + SECRET_MARK + "@", s)
        s2 = re.sub(r"([?&]([^=&#]+)=)([^&#]+)",
                    lambda m: m.group(1) + SECRET_MARK if _SECRET_NAME.search(m.group(2))
                    else m.group(0), s2)
        if s2 != s:
            found.append(at)
        return s2

    if isinstance(o, dict):
        out = {}
        for k, v in o.items():
            at = f"{where}.{k}" if where else str(k)
            low = str(k).lower()
            if low in ("headers", "http_headers") and isinstance(v, dict):
                out[k] = {n: (hide(f"{at}.{n}") if x else x) for n, x in v.items()}
            elif low == "args" and isinstance(v, list):
                out[k] = args(v, at)
            elif isinstance(v, str) and v and _SECRET_NAME.search(str(k)) \
                    and low != "apikeyhelper" and (len(v) >= 12 or re.search(
                        r"(^|\.)env\.|passw|secret", at, re.I)):
                out[k] = hide(at)
            else:
                out[k] = redact(v, found, at)
        return out
    if isinstance(o, list):
        return [redact(x, found, where) for x in o]
    if isinstance(o, str):
        return url(o, where)
    return o


def _pick_claude_json(d: dict) -> dict:
    """Из ~/.claude.json — MCP-серверы. Аккаунт, доверие к папкам и кэши — нет."""
    out: dict = {}
    if d.get("mcpServers"):
        out["mcpServers"] = d["mcpServers"]
    projects = {}
    for path, p in (d.get("projects") or {}).items():
        if isinstance(p, dict):
            keep = {k: p[k] for k in ("mcpServers", "enabledMcpjsonServers",
                                      "disabledMcpjsonServers") if p.get(k)}
            if keep:
                projects[path] = keep
    if projects:
        out["projects"] = projects
    return out


# ────────────────────────── источники ──────────────────────────

def claude_dir() -> Path:
    v = os.environ.get("CLAUDE_CONFIG_DIR")
    return Path(v).expanduser() if v else Path.home() / ".claude"


def claude_json_path() -> Path:
    v = os.environ.get("CLAUDE_CONFIG_DIR")
    return (Path(v).expanduser() if v else Path.home()) / ".claude.json"


def desktop_dir() -> Path:
    return paths._claude_desktop_root()


def machine_id() -> str:
    raw = f"{platform.node() or 'computer'}_{getpass.getuser()}"
    return re.sub(r'[<>:"/\\|?*\s\x00-\x1f]+', "-", raw)[:80]


def _accounts(desktop: Path) -> list[list[str]]:
    root = desktop / "claude-code-sessions"
    out = []
    if root.is_dir():
        for a in sorted(root.iterdir()):
            if a.is_dir():
                out += [[a.name, o.name] for o in sorted(a.iterdir()) if o.is_dir()]
    return out


# ────────────────────────── снимок ──────────────────────────

def create(backup_dir: Path, logger: Log = lambda _m: None, *, code: Path | None = None,
           code_json: Path | None = None, desktop: Path | None = None,
           machine: str | None = None) -> dict:
    """Обновить снимок этого компьютера. Возвращает статистику."""
    code = code or claude_dir()
    code_json = code_json or claude_json_path()
    desktop = desktop or desktop_dir()
    snap = Path(backup_dir) / SNAP_DIR / (machine or machine_id())
    os.makedirs(_lp(snap), exist_ok=True)
    if os.name == "posix":
        os.chmod(snap, 0o700)
    man = _load_json(snap / "manifest.json") or {}
    files: dict[str, dict] = man.get("files") or {}
    st = {"status": "ok", "files": 0, "copied": 0, "failed": 0, "bytes": 0, "sessions": 0}
    present: set[str] = set()

    def put(src: Path, rel: str) -> None:
        present.add(rel)
        try:
            s = os.stat(_lp(src))
            old, dst = files.get(rel), snap / rel
            if old and old["s"] == s.st_size and old["m"] == s.st_mtime_ns and _exists(dst):
                return
            if rel.endswith(".jsonl") and _exists(dst) and s.st_size < os.stat(_lp(dst)).st_size:
                os.replace(_lp(dst), _lp(dst.with_name(dst.name + ".prev")))
            size, sha = _write_atomic(dst, _read_chunks(src), s.st_mtime_ns,
                                      0o600 | (s.st_mode & 0o100))
            files[rel] = {"s": size, "m": s.st_mtime_ns, "h": sha}
            if s.st_mode & 0o100 and os.name == "posix":
                files[rel]["x"] = 1
            st["copied"] += 1
        except OSError as e:
            if e.errno in (errno.ENOSPC, getattr(errno, "EDQUOT", -1)):
                raise                       # дальше не поместится ничего
            st["failed"] += 1
            log.warning("[Снимок] не скопирован %s: %s", src, e)

    secrets: list[str] = []

    def put_json(src: Path, rel: str, pick: Callable[[dict], dict] | None = None) -> None:
        d = _load_json(src)
        if not isinstance(d, dict):
            if _exists(src):
                st["failed"] += 1
                log.warning("[Снимок] не прочитан %s", src)
            return
        present.add(rel)
        body = _dump(redact(pick(d) if pick else d, secrets))
        try:
            old = files.get(rel)
            sha = hashlib.sha256(body).hexdigest()
            if old and old["h"] == sha and _exists(snap / rel):
                return
            m = os.stat(_lp(src)).st_mtime_ns
            _write_atomic(snap / rel, [body], m, 0o600)
            files[rel] = {"s": len(body), "m": m, "h": sha}
            st["copied"] += 1
        except OSError as e:
            st["failed"] += 1
            log.warning("[Снимок] не записан %s: %s", rel, e)

    logger("[Снимок] Копия для восстановления: Claude Code и Claude Desktop…")
    try:
        for d in CODE_DIRS:
            if (code / d).is_dir():
                for p, rel in _walk(code / d):
                    put(p, f"code/{d}/{rel}")
        for n in CODE_FILES:
            if (code / n).is_file():
                put(code / n, f"code/{n}")
        for n in CODE_JSON:
            put_json(code / n, f"code/{n}")
        put_json(code_json, "code.json", _pick_claude_json)
        if desktop.is_dir():
            for d in DESKTOP_DIRS:
                if (desktop / d).is_dir():
                    for p, rel in _walk(desktop / d):
                        put(p, f"desktop/{d}/{rel}")
            for n in DESKTOP_JSON:
                put_json(desktop / n, f"desktop/{n}")
    finally:
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        st["files"] = len(files)
        st["bytes"] = sum(f["s"] for f in files.values())
        st["sessions"] = sum(1 for r in files if _is_session(r))
        st["kept_deleted"] = len(set(files) - present)
        man.update({
            "format": FORMAT, "app_version": __version__, "updated": now,
            "created": man.get("created") or now, "host": platform.node(),
            "user": getpass.getuser(), "platform": paths.detect_platform(),
            "home": str(Path.home()), "claude_dir": str(code), "desktop_dir": str(desktop),
            "accounts": _accounts(desktop), "secrets": sorted(set(secrets)),
            "stats": {k: v for k, v in st.items() if k != "status"}, "files": files,
        })
        _write_atomic(snap / "manifest.json", [json.dumps(man, ensure_ascii=False).encode("utf-8")],
                      mode=0o600)
        _write_atomic(snap.parent / "ПРОЧТИ.txt", [_README.encode("utf-8")])
    if st["failed"]:
        st["status"] = "partial"
        st["reason"] = f"не скопировано файлов: {st['failed']}"
    logger(f"[Снимок] Готово: сессий {st['sessions']}, файлов {st['files']} "
           f"({st['bytes'] / 2**20:.0f} МБ), обновлено {st['copied']}"
           + (f", не скопировано {st['failed']}" if st["failed"] else ""))
    return st


def _is_session(rel: str) -> bool:
    """code/projects/<проект>/<uuid>.jsonl — сессия (не подагент)."""
    return rel.startswith("code/projects/") and rel.endswith(".jsonl") and rel.count("/") == 3


_README = """Снимок для восстановления Claude (программа «Бэкап Claude»)

Папка внутри — один компьютер. Восстановить на этом или другом компьютере:
  1. Установите Claude Desktop, войдите в аккаунт и полностью закройте его.
  2. Установите «Бэкап Claude», откройте «Восстановить…» и выберите эту папку.
Из терминала: claude-backup-restore "<эта папка>"  (без --apply только показывает план).

Паролей, входов и токенов здесь нет — в аккаунт и в MCP-серверы нужно войти заново.
Внутри переписка целиком: храните папку так же бережно, как сам компьютер.
"""


# ────────────────────────── выбор снимка ──────────────────────────

def find_snapshots(root: Path) -> list[dict]:
    """Снимки в папке бэкапа, в restore/ или в папке одного компьютера."""
    root = Path(root).expanduser()
    cand = [root]
    for base in (root, root / SNAP_DIR):
        if base.is_dir():
            try:
                cand += [d for d in sorted(base.iterdir()) if d.is_dir()]
            except OSError:
                pass
    out, seen = [], set()
    for d in cand:
        if d in seen or not (d / "manifest.json").is_file():
            continue
        seen.add(d)
        m = _load_json(d / "manifest.json")
        if not isinstance(m, dict) or "files" not in m or "claude_dir" not in m:
            continue                       # manifest.json самого бэкапа — другой
        s = m.get("stats") or {}
        out.append({"path": str(d), "name": d.name, "host": m.get("host"), "user": m.get("user"),
                    "platform": m.get("platform"), "updated": m.get("updated"),
                    "sessions": s.get("sessions", 0), "files": s.get("files", 0),
                    "bytes": s.get("bytes", 0), "this": d.name == machine_id()})
    out.sort(key=lambda x: x["updated"] or "", reverse=True)
    return out


# ────────────────────────── пути ──────────────────────────

def encode_project(p: str) -> str:
    """Имя папки проекта в ~/.claude/projects."""
    return re.sub(r"[^A-Za-z0-9]", "-", p)


class PathMap:
    """Замена начала пути: [(откуда, куда)]. Откуда — путь Windows или POSIX."""

    def __init__(self, pairs: Iterable[tuple[str, str]]) -> None:
        clean = []
        for a, b in pairs:
            a, b = self._norm(a), b.rstrip("/\\") or b
            if a and b and (a, b) not in clean:
                clean.append((a, b))
        # Более длинный (точный) путь важнее
        self.pairs = sorted(clean, key=lambda x: -len(x[0]))

    @staticmethod
    def _norm(p: str) -> str:
        p = p.replace("\\", "/")
        return p.rstrip("/") or p

    @property
    def identity(self) -> bool:
        return all(a == self._norm(b) for a, b in self.pairs)

    def path(self, p: str) -> str:
        q = self._norm(p)
        win = bool(re.match(r"^[A-Za-z]:(/|$)", q))
        for a, b in self.pairs:
            x, y = (q.lower(), a.lower()) if win else (q, a)
            if x == y or x.startswith(y + "/"):
                rest = q[len(a):]
                sep = "\\" if re.match(r"^[A-Za-z]:|^\\\\", b) else "/"
                return b + rest.replace("/", sep)
        return p

    def folder(self, name: str) -> str:
        """Имя папки проекта, когда исходный путь неизвестен (в ней только память)."""
        for a, b in self.pairs:
            e = encode_project(a)
            if name.lower() == e.lower() or name.lower().startswith(e.lower() + "-"):
                return encode_project(b) + name[len(e):]
        return name

    def deep(self, o: Any, skip: tuple[str, ...] = ("title",)) -> Any:
        if isinstance(o, dict):
            return {(self.path(k) if isinstance(k, str) and _is_abs(k) else k):
                    (v if k in skip else self.deep(v, skip)) for k, v in o.items()}
        if isinstance(o, list):
            return [self.deep(x, skip) for x in o]
        return self.path(o) if isinstance(o, str) and _is_abs(o) else o


def _is_abs(s: str) -> bool:
    return bool(re.match(r"^(/[^/\s]|[A-Za-z]:[\\/])", s)) and "\n" not in s


_CWD = re.compile(rb'"cwd":"((?:[^"\\]|\\.)*)"')


def _rewrite_jsonl(src: Path, pm: PathMap) -> Iterator[bytes]:
    """Строки сессии с заменённым полем cwd. Текст переписки не меняется."""
    def sub(m: re.Match) -> bytes:
        try:
            v = json.loads(b'"' + m.group(1) + b'"')
        except ValueError:
            return m.group(0)
        n = pm.path(v)
        return m.group(0) if n == v else b'"cwd":' + json.dumps(n, ensure_ascii=False).encode("utf-8")
    with open(_lp(src), "rb") as f:
        for line in f:
            yield _CWD.sub(sub, line)


def _session_cwds(p: Path, limit: int = 60) -> list[str]:
    out: list[str] = []
    try:
        with open(_lp(p), "rb") as f:
            for i, line in enumerate(f):
                if i >= limit:
                    break
                for m in _CWD.finditer(line):
                    try:
                        v = json.loads(b'"' + m.group(1) + b'"')
                    except ValueError:
                        continue
                    if v not in out:
                        out.append(v)
    except OSError:
        pass
    return out


# ────────────────────────── восстановление ──────────────────────────

@dataclass
class Report:
    apply: bool
    new_sessions: int = 0
    updated_sessions: int = 0
    same_sessions: int = 0
    kept_sessions: int = 0             # здесь другая версия — оставлена
    new_files: int = 0
    merged: list[str] = field(default_factory=list)
    kept_files: int = 0
    damaged: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    missing: list[dict] = field(default_factory=list)
    secrets: list[str] = field(default_factory=list)
    account_changed: bool = False
    desktop: bool = False              # будет ли восстановлена часть Claude Desktop
    desktop_running: bool = False
    keep_days_set: bool = False
    saved_to: str | None = None
    error: str | None = None

    def to_dict(self) -> dict:
        d = dict(self.__dict__)
        for k in ("damaged", "failed"):
            d[k + "_count"], d[k] = len(d[k]), d[k][:20]
        return d


def _merge_missing(cur: Any, add: Any) -> Any:
    """Дополнить cur недостающими ключами из add; имеющиеся значения не меняются."""
    if isinstance(cur, dict) and isinstance(add, dict):
        out = dict(cur)
        for k, v in add.items():
            out[k] = _merge_missing(cur[k], v) if k in cur else v
        return out
    return cur


def _current_account(desktop: Path) -> tuple[str, str] | None:
    d = _load_json(desktop / "config.json")
    if isinstance(d, dict):
        a, o = d.get("lastKnownAccountUuid"), d.get("lastActiveOrgUuid")
        if a and o:
            return a, o
    acc = _accounts(desktop)
    return (acc[0][0], acc[0][1]) if len(acc) == 1 else None


def _is_prefix(short: Path, chunks: Iterable[bytes]) -> bool:
    """Содержимое short — начало потока chunks (сессия продолжилась)."""
    with open(_lp(short), "rb") as f:
        for c in chunks:
            have = f.read(len(c))
            if have != c[:len(have)]:
                return False
            if len(have) < len(c):
                return True
        return not f.read(1)


def restore(snap: Path, *, apply: bool = False, mapping: Iterable[tuple[str, str]] = (),
            code_only: bool = False, code: Path | None = None, code_json: Path | None = None,
            desktop: Path | None = None, home: Path | None = None,
            logger: Log = lambda _m: None) -> Report:
    """План (apply=False) или само восстановление снимка snap на этот компьютер."""
    snap = Path(snap)
    r = Report(apply=apply)
    man = _load_json(snap / "manifest.json")
    if not isinstance(man, dict) or "files" not in man:
        r.error = "В этой папке нет снимка для восстановления"
        return r
    if man.get("format", 0) > FORMAT:
        r.error = "Снимок сделан более новой версией программы — обновите «Бэкап Claude»"
        return r
    code, home = code or claude_dir(), home or Path.home()
    code_json, desktop = code_json or claude_json_path(), desktop or desktop_dir()
    files: dict[str, dict] = man["files"]

    r.desktop = not code_only and any(f.startswith("desktop/") for f in files)
    r.desktop_running = any(p.is_main for p in paths.list_desktop_processes())
    if apply and r.desktop and r.desktop_running:
        r.error = "Полностью закройте Claude Desktop и повторите: открытый Claude перезапишет список сессий"
        return r

    user_map = [(a, b) for a, b in mapping if a and b]
    pm = PathMap([*user_map,
                  *[(a, b) for a, b in ((man.get("desktop_dir", ""), str(desktop)),
                                        (man.get("claude_dir", ""), str(code)),
                                        (man.get("home", ""), str(home)))
                    if PathMap._norm(a) not in {PathMap._norm(x) for x, _y in user_map}]])

    # Сессии другого аккаунта Claude Desktop не показывает — переносим в текущий
    src_acc = [tuple(a) for a in man.get("accounts") or []]
    cur = _current_account(desktop)
    acc_map: dict[tuple[str, str], tuple[str, str]] = {}
    if cur:
        acc_map = {a: cur for a in src_acc if a[0] != cur[0]}
    r.account_changed = bool(acc_map) and r.desktop

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    safe_root = cfg.CONFIG_DIR / "pre-restore" / stamp
    created: list[str] = []

    def save_old(p: Path) -> None:
        """Копия файла перед заменой."""
        rel = re.sub(r'[:<>"|?*]', "", str(p)).lstrip("/\\")
        _write_atomic(safe_root / rel, _read_chunks(p), os.stat(_lp(p)).st_mtime_ns, 0o600)
        r.saved_to = str(safe_root)

    # Имя папки проекта → новое имя (по cwd из сессий, иначе по началу имени)
    folders: dict[str, str] = {}
    cwds: dict[str, int] = {}
    for rel in files:
        if not _is_session(rel):
            continue
        name = rel.split("/")[2]
        got = _session_cwds(snap / rel)
        own = next((c for c in got if encode_project(c).lower() == name.lower()), None)
        if own or got:
            main_cwd = own or got[0]
            cwds[main_cwd] = cwds.get(main_cwd, 0) + 1
        if own and name not in folders:
            folders[name] = encode_project(pm.path(own))

    def target(rel: str) -> Path | None:
        top, _, rest = rel.partition("/")
        if top == "code":
            if rest.startswith("projects/"):
                _p, name, tail = (rest.split("/", 2) + [""])[:3]
                if not tail:
                    return code / "projects" / name
                return code / "projects" / folders.get(name, pm.folder(name)) / tail
            return code / rest
        if top == "desktop":
            parts = rest.split("/")
            if parts[0] == "claude-code-sessions" and len(parts) > 3:
                acc = acc_map.get((parts[1], parts[2]))
                if acc:
                    parts[1:3] = acc
            return desktop.joinpath(*parts)
        return None

    def body(rel: str) -> Callable[[], Iterable[bytes]]:
        src = snap / rel
        if not pm.identity:
            if rel.startswith("code/projects/") and rel.endswith(".jsonl"):
                return lambda: _rewrite_jsonl(src, pm)
            if rel.startswith("desktop/claude-code-sessions/") and rel.endswith(".json"):
                d = _load_json(src)
                if d is not None:
                    return lambda: [json.dumps(pm.deep(d), ensure_ascii=False).encode("utf-8")]
        return lambda: _read_chunks(src)

    def intact(rel: str) -> bool:
        """Файл снимка цел (в плане — только размер, при восстановлении — SHA-256).
        Дописанная сессия, чей манифест не успел обновиться, тоже цела."""
        e, p = files[rel], snap / rel
        size = os.stat(_lp(p)).st_size
        if size == e["s"]:
            return not apply or _sha(p) == e["h"]
        return rel.endswith(".jsonl") and size > e["s"] and _sha(p, e["s"]) == e["h"]

    def merge_json(rel: str, dst: Path) -> None:
        add = _load_json(snap / rel)
        if not isinstance(add, dict):
            r.damaged.append(rel)
            return
        if not pm.identity:
            add = pm.deep(add)
        if acc_map and rel.startswith("desktop/"):
            t = json.dumps(add, ensure_ascii=False)
            for (a, o), (a2, o2) in acc_map.items():
                t = t.replace(f"{a}/{o}", f"{a2}/{o2}").replace(a, a2)
            add = json.loads(t)
        have = _load_json(dst)
        if have is None and _exists(dst):
            r.failed.append(f"{dst}: не читается, оставлен как есть")
            return
        new = _merge_missing(have, add) if isinstance(have, dict) else add
        if new == have:
            return
        r.merged.append(str(dst))
        if apply:
            if have is not None:
                save_old(dst)
            _write_atomic(dst, [_dump(new)], mode=0o600)

    def merge_history(rel: str, dst: Path) -> None:
        with open(_lp(snap / rel), "rb") as f:
            old = [x if x.endswith(b"\n") else x + b"\n" for x in f]
        with open(_lp(dst), "rb") as f:
            have = [x if x.endswith(b"\n") else x + b"\n" for x in f]
        known = set(have)
        extra = [x for x in old if x not in known]
        if extra:
            r.merged.append(str(dst))
            if apply:
                save_old(dst)
                _write_atomic(dst, extra + have, mode=0o600)

    def one(rel: str) -> None:
        if rel == "code.json" or rel.rsplit("/", 1)[-1].startswith("deleted_"):
            return
        if ".." in rel.split("/") or rel.startswith("/") or "\\" in rel or ":" in rel.split("/")[0]:
            r.damaged.append(rel)          # манифест не должен вести за пределы папок Claude
            return
        dst = target(rel)
        if dst is None or (rel.startswith("desktop/") and code_only):
            return
        if not _exists(snap / rel):
            r.damaged.append(rel)
            return
        if rel in {f"code/{n}" for n in CODE_JSON} | {f"desktop/{n}" for n in DESKTOP_JSON}:
            return merge_json(rel, dst)
        session = _is_session(rel)
        if not intact(rel):
            r.damaged.append(rel)
            return
        if rel.startswith("desktop/claude-code-sessions/") and dst.name.startswith("local_"):
            gone = "deleted_" + dst.stem[len("local_"):]
            if gone in deleted or _exists(dst.with_name(gone)):
                return                     # сессию удалил сам пользователь
        e, get = files[rel], body(rel)
        mode = 0o600 | (0o100 if e.get("x") else 0)
        if not _exists(dst):
            if session:
                r.new_sessions += 1
            else:
                r.new_files += 1
            if apply:
                _write_atomic(dst, get(), e["m"], mode)
                created.append(str(dst))
            return
        if rel == "code/history.jsonl":
            return merge_history(rel, dst)
        if rel.startswith("code/projects/") and rel.endswith(".jsonl"):
            have = os.stat(_lp(dst)).st_size
            size = e["s"] if pm.identity else sum(len(c) for c in get())
            grown = size > have and _is_prefix(dst, get())
            same = size == have and _is_prefix(dst, get())
            if grown:
                r.updated_sessions += session
                r.new_files += not session
                if apply:
                    save_old(dst)
                    _write_atomic(dst, get(), e["m"], mode)
            elif session:
                # Короче и является началом здешней — здесь просто новее
                if same:
                    r.same_sessions += 1
                else:
                    r.kept_sessions += 1
            return
        r.kept_files += 1

    deleted = {n for n in (f.rsplit("/", 1)[-1] for f in files) if n.startswith("deleted_")}
    logger("Восстанавливаю…" if apply else "Сравниваю снимок с этим компьютером…")
    n = 0
    for rel in sorted(files):
        try:
            one(rel)
        except OSError as e:
            r.failed.append(f"{rel}: {e}")
            log.warning("[Восстановление] %s: %s", rel, e)
        n += 1
        if apply and n % 500 == 0:
            logger(f"Файлов обработано: {n} из {len(files)}")
    try:
        if "code.json" in files and _exists(snap / "code.json"):
            merge_json("code.json", code_json)
        # Claude Code стирает сессии старше 30 дней при запуске — восстановленные тоже
        if r.new_sessions:
            sp = code / "settings.json"
            s = _load_json(sp)
            if (s is not None or not _exists(sp)) and "cleanupPeriodDays" not in (s or {}):
                r.keep_days_set = True
                if apply:
                    if s is not None and str(sp) not in r.merged:
                        save_old(sp)
                    _write_atomic(sp, [_dump({**(s or {}), "cleanupPeriodDays": KEEP_DAYS})],
                                  mode=0o600)
    except OSError as e:
        r.failed.append(str(e))

    # Папки проектов, которых на этом компьютере нет
    lost: dict[str, int] = {}
    for c, cnt in cwds.items():
        t = pm.path(c)
        if not os.path.isdir(t):
            lost[c] = lost.get(c, 0) + cnt
    r.missing = [{"path": p, "now": pm.path(p), "sessions": k}
                 for p, k in sorted(_group_roots(lost).items(), key=lambda x: -x[1])]
    r.secrets = [_secret_label(x) for x in man.get("secrets") or []]
    if apply:
        try:
            _write_atomic(safe_root / "report.json",
                          [_dump({"snapshot": str(snap), **r.to_dict(), "created": created})],
                          mode=0o600)
        except OSError as e:
            log.warning("[Восстановление] отчёт не записан: %s", e)
        log.info("[Восстановление] %s", {k: v for k, v in r.to_dict().items() if k != "missing"})
    return r


def _secret_label(at: str) -> str:
    """mcpServers.duplicati.headers.Authorization → «MCP duplicati: Authorization»."""
    m = re.search(r"mcpServers\.(.+?)(?:\.(?:env|headers|http_headers|args|url)(?:\.(.+))?)?$", at)
    return f"MCP {m.group(1)}" + (f": {m.group(2)}" if m.group(2) else "") if m else at


def _group_roots(d: dict[str, int]) -> dict[str, int]:
    """D:\\work и D:\\work\\x → одна строка D:\\work."""
    out: dict[str, int] = {}
    for p in sorted(d, key=len):
        q = PathMap._norm(p).lower()
        for root in out:
            if q.startswith(PathMap._norm(root).lower() + "/"):
                out[root] += d[p]
                break
        else:
            out[p] = d[p]
    return out


# ────────────────────────── команда ──────────────────────────

def summary_lines(r: Report) -> list[str]:
    if r.error:
        return [r.error]
    did = r.apply
    out = [f"{'Восстановлено' if did else 'Будет восстановлено'} сессий: {r.new_sessions}"
           + (f", {'дополнено' if did else 'будет дополнено'}: {r.updated_sessions}"
              if r.updated_sessions else ""),
           f"Уже есть здесь: {r.same_sessions}"
           + (f"; здесь новее или другая версия, не трогаю: {r.kept_sessions}"
              if r.kept_sessions else ""),
           f"Других файлов (память, подагенты, скиллы, список сессий): {r.new_files}"]
    if r.merged:
        out.append(("Дополнены настройки: " if did else "Будут дополнены настройки: ") + ", ".join(Path(x).name for x in r.merged))
    if r.account_changed:
        out.append("Аккаунт Claude другой: сессии появятся в списке текущего аккаунта")
    if r.keep_days_set:
        out.append(f"Claude Code будет хранить сессии {KEEP_DAYS} дней вместо 30 (cleanupPeriodDays)")
    for m in r.missing[:8]:
        out.append(f"Папки проекта здесь нет: {m['path']} (сессий: {m['sessions']}) — "
                   f"скопируйте её или укажите новую: --map \"{m['path']}=/новый/путь\"")
    if r.secrets:
        out.append("Ввести заново (в снимок не попадает): " + ", ".join(r.secrets[:12]))
    if r.damaged:
        out.append(f"Повреждены в снимке, пропущены: {len(r.damaged)}")
    if r.failed:
        out.append(f"Не удалось: {len(r.failed)} — первое: {r.failed[0]}")
    if r.desktop_running and not did:
        out.append("Claude Desktop открыт — перед восстановлением закройте его полностью")
    if r.saved_to:
        out.append(f"Прежние версии изменённых файлов: {r.saved_to}")
    return out


def main(argv: list[str] | None = None) -> int:
    from .log import setup_logging
    ap = argparse.ArgumentParser(prog="claude-backup-restore",
                                 description="Восстановить Claude Code и Claude Desktop из снимка")
    ap.add_argument("dir", nargs="?", type=Path, help="папка бэкапа или снимка (по умолчанию — текущая папка бэкапа)")
    ap.add_argument("--apply", action="store_true", help="восстановить (без ключа — только показать план)")
    ap.add_argument("--machine", help="имя компьютера, если снимков несколько")
    ap.add_argument("--map", action="append", default=[], metavar="ОТКУДА=КУДА",
                    help="заменить путь, можно несколько раз")
    ap.add_argument("--code-only", action="store_true",
                    help="без части Claude Desktop (его можно не закрывать)")
    a = ap.parse_args(argv)
    setup_logging()
    pairs = [tuple(m.split("=", 1)) for m in a.map if "=" in m]
    if len(pairs) != len(a.map):
        print("--map: нужно ОТКУДА=КУДА", file=sys.stderr)
        return 2
    root = a.dir or cfg.get_backup_dir()
    snaps = find_snapshots(root)
    if a.machine:
        snaps = [s for s in snaps if s["name"] == a.machine]
    if not snaps:
        print(f"В {root} нет снимка для восстановления. Он появляется после бэкапа "
              "версией 0.8.0 или новее.", file=sys.stderr)
        return 1
    if len(snaps) > 1:
        print("Снимков несколько, укажите --machine:", file=sys.stderr)
        for s in snaps:
            print(f"  {s['name']}  {s['updated']}  сессий {s['sessions']}", file=sys.stderr)
        return 2
    print(f"Снимок {snaps[0]['name']} от {snaps[0]['updated']}")
    r = restore(Path(snaps[0]["path"]), apply=a.apply, mapping=pairs, code_only=a.code_only,
                logger=print)
    print("\n".join(summary_lines(r)))
    if not a.apply and not r.error:
        print("Это план, ничего не изменено. Восстановить: та же команда с --apply")
    return 1 if r.error else (4 if r.damaged or r.failed else 0)


if __name__ == "__main__":
    sys.exit(main())
