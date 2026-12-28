"""Копия бэкапа на Яндекс.Диске через rclone (fork BUTLER-SPB, v0.9.0).

После каждого бэкапа на Диск, в `BACKUP/claude/<компьютер>_<пользователь>/`, уходят
снимок для восстановления (`restore/`), чаты claude.ai и вложения. Просмотрщик
index.html и `claude-code/` не отправляются: это производные от снимка.

- Доступ — официальный API Яндекса (backend `yandex` rclone). WebDAV не подходит:
  на файлах от 8 МБ он виснет. Вход — один раз в браузере; пароль Яндекса
  программа не видит.
- С паролем содержимое файлов шифруется до отправки (rclone crypt); имена папок и
  файлов остаются видны. Без пароля файлы на Диске не восстановить.
- На Диске ничего не удаляется: `rclone copy`, а не `sync`.
- rclone — свой, проверенной версии, скачивается с rclone.org со сверкой SHA-256;
  настройки — ~/.claude-data-backup/rclone.conf (0600), общий rclone.conf
  пользователя не трогается.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import platform
import re
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path
from typing import Callable, Iterable

from . import config as cfg
from . import snapshot
from .log import get_logger

log = get_logger(__name__)

RCLONE_VERSION = "v1.74.3"
RCLONE_SHA256 = {
    "linux-amd64": "dbee7ccd7a5d617e4ed4cd4555c16669b511abfe8d31164f61be35ac9e999bd2",
    "linux-arm64": "8f8d47446e061f80c3256659fe8e21f56d72d96aaefe1275d088ea5eb6b42aa7",
    "osx-amd64": "417cabd402d57806d597bd0ba8fb33a434ca8c2a1a5aa98de5a0bd4b52b39202",
    "osx-arm64": "33a435ab17023b686918ce9a3975aceb75fe1796c694f38f1993024be1f063f5",
    "windows-amd64": "ecb0ed9006e0d1a693757007716a11dab6c2cde6dac3f2fd87da962eaa73d11d",
    "windows-arm64": "5b6dcef9272f81caa44da9f9c216c385309b78cf53ebe1bd83a45bced50fc991",
}
REMOTE = "yadisk"
CRYPT = "yacrypt"
ROOT = "BACKUP/claude"
CHECK_FILE = "check.txt"
CHECK_TEXT = "claude-backup"
# Что отправлять из папки бэкапа (порядок фильтров rclone важен)
FILTERS = ("- *.cdb-tmp", "- .write-test", "+ /restore/{machine}/**", "+ /desktop-conversations/**",
           "+ /files/**", "+ /manifest.json", "+ /history.jsonl", "- **")
AUTH_WAIT_S = 600
UPLOAD_TIMEOUT_S = 6 * 3600
_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

Log = Callable[[str], None]


class CloudError(Exception):
    """kind: auth | password | space | network | tool | other."""
    def __init__(self, text: str, kind: str = "other") -> None:
        super().__init__(text)
        self.kind = kind


# ────────────────────────── rclone ──────────────────────────

def conf_path() -> Path:
    return cfg.CONFIG_DIR / "rclone.conf"


def _bin_path() -> Path:
    return cfg.CONFIG_DIR / "bin" / f"rclone-{RCLONE_VERSION}{'.exe' if sys.platform == 'win32' else ''}"


def _platform_key() -> str:
    osn = {"win32": "windows", "darwin": "osx"}.get(sys.platform, "linux")
    arch = "arm64" if platform.machine().lower() in ("arm64", "aarch64") else "amd64"
    return f"{osn}-{arch}"


def ensure_rclone(logger: Log = lambda _m: None) -> Path:
    """Путь к rclone; при первом обращении скачивает его (около 30 МБ)."""
    dst = _bin_path()
    if dst.is_file():
        return dst
    key = _platform_key()
    name = f"rclone-{RCLONE_VERSION}-{key}"
    logger("[Яндекс.Диск] Скачиваю rclone (один раз, около 30 МБ)…")
    import requests
    # Второй адрес — для сетей, где первый не отвечает; сумма у файла одна и та же
    data, err = None, None
    for base in ("https://downloads.rclone.org", "https://github.com/rclone/rclone/releases/download"):
        try:
            r = requests.get(f"{base}/{RCLONE_VERSION}/{name}.zip", timeout=(15, 30))
            r.raise_for_status()
            data = r.content
            break
        except requests.RequestException as e:
            err = e
    if data is None:
        raise CloudError(f"Не удалось скачать rclone: {type(err).__name__}", "network") from err
    if hashlib.sha256(data).hexdigest() != RCLONE_SHA256[key]:
        raise CloudError("Скачанный rclone не прошёл проверку контрольной суммы", "tool")
    member = f"{name}/rclone{'.exe' if sys.platform == 'win32' else ''}"
    body = zipfile.ZipFile(io.BytesIO(data)).read(member)
    snapshot._write_atomic(dst, [body], mode=0o700)
    return dst


def _args(*a: str) -> list[str]:
    return [str(ensure_rclone()), "--config", str(conf_path()), "--ask-password=false", *a]


def _env() -> dict:
    # Чужие RCLONE_* из окружения не должны менять поведение
    return {k: v for k, v in os.environ.items() if not k.upper().startswith("RCLONE_")}


def _run(*a: str, timeout: float = 120, stdin: str | None = None) -> str:
    try:
        p = subprocess.run(_args(*a), capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout, env=_env(), input=stdin,
                           creationflags=_NO_WINDOW)
    except subprocess.TimeoutExpired as e:
        raise CloudError("Яндекс.Диск не ответил вовремя", "network") from e
    if p.returncode:
        raise explain(p.stderr)
    return p.stdout


def explain(stderr: str) -> CloudError:
    """Понятная причина по выводу rclone (токены в журнал не попадают)."""
    t = _mask(stderr)
    log.warning("rclone: %s", t.strip()[-1500:])
    low = t.lower()
    if re.search(r"\b401\b|unauthorized|invalid_grant|token expired|couldn't fetch token|empty token", low):
        return CloudError("Вход в Яндекс больше не действует — подключите Яндекс.Диск снова", "auth")
    if re.search(r"\b507\b|insufficient|not enough space|quota", low):
        return CloudError("На Яндекс.Диске не хватает места", "space")
    if "bad password" in low or "failed to authenticate decrypted block" in low or "not an encrypted file" in low:
        return CloudError("Пароль не подходит к копии на Диске", "password")
    if re.search(r"no such host|dial tcp|i/o timeout|connection re|timeout|\b50[0-4]\b", low):
        return CloudError("Нет связи с Яндекс.Диском", "network")
    last = [x for x in t.strip().splitlines() if x.strip()]
    return CloudError("Яндекс.Диск: " + (last[-1][-200:] if last else "неизвестная ошибка"))


def _mask(s: str) -> str:
    s = re.sub(r'("?(?:access|refresh)_token"?\s*[:=]\s*"?)[^",\s]+', r"\1***", s)
    return re.sub(r"\b[yY][0-3]_[\w-]{10,}|\b1\.\d+\.\w[\w.:-]{20,}|OAuth \S+", "***", s)


# ────────────────────────── подключение ──────────────────────────

def _read_conf() -> dict[str, dict[str, str]]:
    import configparser
    c = configparser.RawConfigParser()
    c.optionxform = str  # type: ignore[assignment]
    try:
        c.read(conf_path(), encoding="utf-8")
    except configparser.Error:
        return {}
    return {s: dict(c[s]) for s in c.sections()}


def _write_conf(conf: dict[str, dict[str, str]]) -> None:
    text = "".join(f"[{s}]\n" + "".join(f"{k} = {v}\n" for k, v in o.items()) + "\n"
                   for s, o in conf.items())
    snapshot._write_atomic(conf_path(), [text.encode("utf-8")], mode=0o600)


def connected() -> bool:
    return REMOTE in _read_conf()


def encrypted() -> bool:
    return CRYPT in _read_conf()


def _base() -> str:
    """Корень копий: зашифрованный или обычный."""
    return f"{CRYPT}:" if encrypted() else f"{REMOTE}:{ROOT}"


def _join(*parts: str) -> str:
    b = _base()
    return b + ("" if b.endswith(":") else "/") + "/".join(parts)


def state() -> dict:
    conf = cfg.load_config()
    return {"connected": connected(), "encrypted": encrypted(),
            "folder": f"{ROOT}/{snapshot.machine_id()}", "last": conf.get("cloud_last")}


class Login:
    """Вход в Яндекс: rclone ждёт ответа браузера на 127.0.0.1:53682."""

    def __init__(self) -> None:
        self.proc = subprocess.Popen(
            [str(ensure_rclone()), "authorize", "yandex", "--auth-no-open-browser",
             "--config", os.devnull if sys.platform != "win32" else "NUL"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, text=True,
            encoding="utf-8", errors="replace", env=_env(), creationflags=_NO_WINDOW)
        self.url: str | None = None
        self._err: list[str] = []
        self._ready = threading.Event()
        threading.Thread(target=self._read_err, daemon=True).start()
        self._timer = threading.Timer(AUTH_WAIT_S, self.cancel)
        self._timer.daemon = True
        self._timer.start()

    def _read_err(self) -> None:
        assert self.proc.stderr is not None
        for line in self.proc.stderr:
            self._err.append(line)
            m = re.search(r"http://127\.0\.0\.1:\d+/auth\?state=\S+", line)
            if m:
                self.url = m.group(0)
                self._ready.set()
        self._ready.set()

    def wait_url(self, timeout: float = 20) -> str:
        self._ready.wait(timeout)
        if not self.url:
            self.cancel()
            text = "".join(self._err)
            if "address already in use" in text.lower() or "only one usage" in text.lower():
                raise CloudError("Вход уже открыт в другом окне: закройте его и повторите")
            raise explain(text)
        return self.url

    def wait_token(self) -> str:
        """Токен (JSON). Наружу и в журнал не выводится."""
        assert self.proc.stdout is not None
        out = self.proc.stdout.read()
        self.proc.wait()
        self._timer.cancel()
        m = re.search(r"\{.*\"access_token\".*\}", out)
        if not m:
            raise CloudError("Вход в Яндекс не завершён", "auth")
        json.loads(m.group(0))
        return m.group(0)

    def cancel(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()


def finish_connect(token: str, password: str | None) -> None:
    """Сохранить вход и проверить доступ. При ошибке прежние настройки возвращаются."""
    _apply_conf({REMOTE: {"type": "yandex", "token": token}}, password)


def _apply_conf(conf: dict[str, dict[str, str]], password: str | None) -> None:
    before = conf_path().read_bytes() if conf_path().is_file() else None
    try:
        if password:
            obscured = _run("obscure", "-", stdin=password).strip()
            conf[CRYPT] = {"type": "crypt", "remote": f"{REMOTE}:{ROOT}", "password": obscured,
                           "filename_encryption": "off", "directory_name_encryption": "false"}
        _write_conf(conf)
        _run("mkdir", f"{REMOTE}:{ROOT}")
        names = _run("lsf", f"{REMOTE}:{ROOT}").splitlines()
        enc, plain = CHECK_FILE + ".bin" in names, CHECK_FILE in names
        if enc and not password:
            raise CloudError("Копия на этом Диске зашифрована — введите её пароль", "password")
        if plain and password:
            raise CloudError("На этом Диске уже есть копия без шифрования. Подключите без пароля "
                             f"или переименуйте на Диске папку {ROOT}", "password")
        if enc or plain:
            try:
                ok = _run("cat", _join(CHECK_FILE)).strip() == CHECK_TEXT
            except CloudError as e:
                if e.kind in ("network", "auth"):
                    raise
                ok = False
            if not ok:
                raise CloudError("Пароль не подходит к копии на Диске", "password")
        else:
            _run("rcat", _join(CHECK_FILE), stdin=CHECK_TEXT)
    except BaseException:
        if before is None:
            conf_path().unlink(missing_ok=True)
        else:
            snapshot._write_atomic(conf_path(), [before], mode=0o600)
        raise


def disconnect() -> None:
    """Забыть вход на этом компьютере. Файлы на Диске остаются."""
    conf_path().unlink(missing_ok=True)
    c = cfg.load_config()
    c.pop("cloud_last", None)
    cfg.save_config(c)


# ────────────────────────── отправка и скачивание ──────────────────────────

def _transfer(args: Iterable[str], logger: Log, what: str) -> None:
    """rclone copy с ходом выполнения раз в 10 секунд."""
    p = subprocess.Popen(
        _args(*args, "--transfers", "4", "--checkers", "8", "--retries", "3", "--timeout", "15m",
              "--stats", "10s", "--stats-one-line", "--stats-log-level", "NOTICE",
              "--use-json-log"),
        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, text=True,
        encoding="utf-8", errors="replace", env=_env(), creationflags=_NO_WINDOW)
    errors: list[str] = []
    killer = threading.Timer(UPLOAD_TIMEOUT_S, p.kill)
    killer.daemon = True
    killer.start()
    try:
        assert p.stderr is not None
        for line in p.stderr:
            try:
                d = json.loads(line)
            except ValueError:
                errors.append(line)
                continue
            s = d.get("stats")
            if s:
                done, total = s.get("bytes", 0), s.get("totalBytes", 0)
                if total:
                    logger(f"[Яндекс.Диск] {what}: {done / 2**20:.0f} из {total / 2**20:.0f} МБ, "
                           f"файлов {s.get('transfers', 0)}")
            elif d.get("level") in ("error", "critical", "fatal"):
                errors.append(f"{d.get('object', '')} {d.get('msg', '')}\n")
        code = p.wait()
    finally:
        killer.cancel()
        if p.poll() is None:
            p.kill()
    if code:
        raise explain("".join(errors[-40:]))


def upload(backup_dir: Path, logger: Log = lambda _m: None) -> dict:
    """Отправить бэкап на Диск. Возвращает запись для истории; исключений не бросает."""
    started = time.monotonic()
    machine = snapshot.machine_id()
    st: dict = {"status": "ok"}
    try:
        logger("[Яндекс.Диск] Отправляю новое и изменённое…")
        filters = [x for f in FILTERS for x in ("--filter", f.replace("{machine}", _glob(machine)))]
        _transfer(["copy", str(backup_dir), _join(machine), *filters], logger, "отправлено")
        logger(f"[Яндекс.Диск] Готово за {time.monotonic() - started:.0f} с")
    except CloudError as e:
        st = {"status": "error", "kind": e.kind, "reason": str(e)}
    except Exception as e:
        log.error("cloud upload failed", exc_info=True)
        st = {"status": "error", "kind": "other", "reason": f"{type(e).__name__}: {e}"[:300]}
    if st["status"] != "ok":
        logger(f"[Яндекс.Диск] Не отправлено: {st['reason']}")
    st["duration_s"] = round(time.monotonic() - started, 1)
    c = cfg.load_config()
    prev = c.get("cloud_last") or {}
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    c["cloud_last"] = {**st, "time": now, "ok_time": now if st["status"] == "ok" else prev.get("ok_time")}
    cfg.save_config(c)
    return st


def _glob(s: str) -> str:
    return re.sub(r"([*?\[\]{}\\])", r"\\\1", s)


def list_machines() -> list[str]:
    """Компьютеры, чьи снимки есть на Диске."""
    return sorted(x.rstrip("/") for x in _run("lsf", "--dirs-only", _base()).splitlines() if x.strip())


def download(machine: str, logger: Log = lambda _m: None) -> Path:
    """Скачать снимок компьютера с Диска; вернуть папку для «Восстановить»."""
    if not machine or re.search(r"[/\\]|^\.+$", machine):
        raise CloudError("Неверное имя компьютера")
    dst = cfg.get_backup_dir() / "from-yandex" / machine
    dst.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        os.chmod(dst.parent, 0o700)
    logger(f"[Яндекс.Диск] Скачиваю снимок {machine}…")
    _transfer(["copy", _join(machine, "restore"), str(dst)], logger, "скачано")
    if not snapshot.find_snapshots(dst):
        raise CloudError(f"На Диске нет снимка компьютера {machine}")
    return dst
