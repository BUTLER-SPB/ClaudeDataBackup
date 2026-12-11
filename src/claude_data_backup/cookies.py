"""Cookie 解密 —— 从 Claude Desktop Cookies SQLite 库里拿到 sessionKey。

Mac 和 Win 走不同路径取 AES key（Keychain vs DPAPI + Local State）。
两个平台都用 Chromium 的标准加密格式解密 cookie value（v10/v11）。

Fork changes (BUTLER-SPB):
- Переопределение через переменную окружения CLAUDE_SESSION_KEY (fallback, если
  Desktop не установлен / расшифровка не работает / нужен другой аккаунт).
- 32-байтовый префикс — это не App-Bound Encryption, а SHA256(host_key), который
  Chromium добавляет к значению начиная с версии схемы Cookies DB 24. Теперь префикс
  снимается только при meta.version >= 24 и с проверкой хэша (Mac и Win одинаково).
- v20 (App-Bound Encryption) распознаётся явно с понятной ошибкой.
- Ошибки копирования заблокированного файла БД не роняют процесс.
- Linux (v0.7.0): Claude Desktop для Linux шифрует куки как Chromium на Linux:
  v10 — ключ из пароля "peanuts", v11 — из пароля «Claude Safe Storage» в
  KWallet (KDE) или Secret Service (GNOME Keyring); PBKDF2-SHA1, 1 итерация,
  AES-128-CBC. Прочитанный ключ сохраняется в ~/.claude-data-backup/session.key
  (права 0600): у ночного запуска из cron нет доступа к KWallet/D-Bus.

设计原则：任何异常都捕获并返回 None，不打断主流程。
"""
from __future__ import annotations
import base64
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
from pathlib import Path

from Crypto.Cipher import AES
from Crypto.Protocol.KDF import PBKDF2
from Crypto.Hash import SHA1  # Chromium: PBKDF2-HMAC-SHA1

from .i18n import t as _
from .paths import (
    claude_desktop_cookies_path,
    claude_desktop_local_state_path,
    detect_platform,
)
from .log import get_logger

log = get_logger(__name__)

CLAUDE_HOSTS = ("claude.ai", ".claude.ai", ".claude.com")
SESSION_KEY_NAME = "sessionKey"
SESSION_KEY_ENV = "CLAUDE_SESSION_KEY"
# Начиная с этой версии схемы Chromium добавляет SHA256(host_key) перед значением
HOST_HASH_DB_VERSION = 24

# macOS Keychain 服务名候选（Chromium-family 应用都叫 "<Name> Safe Storage"）
MAC_KEYCHAIN_SVCES = [
    "Claude Safe Storage",
    "Claude for Desktop Safe Storage",
    "Claude.ai Safe Storage",
    "Anthropic Claude Safe Storage",
]

_SQL = ("SELECT host_key, name, encrypted_value FROM cookies "
        "WHERE host_key LIKE '%claude.ai' OR host_key LIKE '%claude.com'")


# ---------- 低层 ----------

def _query_db(conn: sqlite3.Connection) -> tuple[list[tuple[str, str, bytes]], int]:
    rows = [(h, n, v) for h, n, v in conn.execute(_SQL).fetchall()]
    version = 0
    try:
        row = conn.execute("SELECT value FROM meta WHERE key='version'").fetchone()
        if row:
            version = int(row[0])
    except (sqlite3.Error, ValueError, TypeError):
        pass
    return rows, version


def _read_cookie_db() -> tuple[list[tuple[str, str, bytes]], int]:
    """Прочитать cookie claude.ai и версию схемы БД.

    Всегда читаем копию во временном файле: на Windows запущенный Claude держит
    файл открытым (а если монопольно — PermissionError → «заблокирован»), на macOS
    копия не мешает работающему Claude и не ловит «database is locked».
    """
    db_path = claude_desktop_cookies_path()
    fd, tmp_name = tempfile.mkstemp(suffix=".sqlite")
    os.close(fd)
    tmp_path = Path(tmp_name)
    # Служебные файлы SQLite (WAL / журнал) копируем рядом под тем же именем:
    # без них копия может не содержать последних записей (свежего sessionKey)
    sidecars = [(Path(f"{db_path}{s}"), Path(f"{tmp_path}{s}")) for s in ("-wal", "-journal")]
    try:
        try:
            shutil.copy2(db_path, tmp_path)
            for src, dst in sidecars:
                if src.is_file():
                    try:
                        shutil.copy2(src, dst)
                    except OSError:
                        pass
        except PermissionError as e:
            raise sqlite3.OperationalError(
                f"Cookies DB заблокирован ({e}). Закройте Claude Desktop "
                f"или задайте {SESSION_KEY_ENV}"
            ) from e
        conn = sqlite3.connect(str(tmp_path))
        try:
            return _query_db(conn)
        finally:
            conn.close()
    finally:
        tmp_path.unlink(missing_ok=True)
        for _src, dst in sidecars:
            dst.unlink(missing_ok=True)


def _read_encrypted_cookies() -> list[tuple[str, str, bytes]]:
    """Совместимость: list of (host_key, name, encrypted_value)."""
    return _read_cookie_db()[0]


def _strip_host_hash(plaintext: bytes, host_key: str, db_version: int) -> bytes:
    """Снять 32-байтовый SHA256(host_key) префикс (Chromium DB version >= 24)."""
    if len(plaintext) < 32:
        return plaintext
    # Совпадение хэша — надёжный признак независимо от версии (meta мог не прочитаться)
    if host_key and plaintext[:32] == hashlib.sha256(host_key.encode("utf-8")).digest():
        return plaintext[32:]
    if db_version < HOST_HASH_DB_VERSION:
        return plaintext
    # Версия говорит, что префикс должен быть, но хэш не совпал — всё равно режем,
    # это поведение upstream, которое было проверено на Windows.
    log.debug("host hash mismatch для %s, режу 32 байта по версии БД %d",
              host_key, db_version)
    return plaintext[32:]


def _plain_or_none(enc_value: bytes) -> str | None:
    try:
        return enc_value.decode("utf-8")
    except UnicodeDecodeError:
        return None


# ---------- macOS ----------

class KeychainAccessError(RuntimeError):
    """macOS: запись «Claude Safe Storage» есть, но доступ не дан (отказ/таймаут)."""


# macOS показывает диалог доступа к Связке ключей — даём человеку время ответить
KEYCHAIN_TIMEOUT_S = 120
KEYCHAIN_NOT_FOUND = 44   # код выхода `security`, если записи нет


def _mac_find_safe_storage_key() -> bytes | None:
    """依次试几个可能的 Keychain 服务名，返回 16 字节的 AES key。

    Нет записи ни под одним именем → None. Запись есть, но пользователь отказал
    в доступе или не ответил → KeychainAccessError.
    """
    denied: str | None = None
    for svce in MAC_KEYCHAIN_SVCES:
        try:
            r = subprocess.run(
                ["security", "find-generic-password", "-w", "-s", svce],
                capture_output=True, timeout=KEYCHAIN_TIMEOUT_S,
            )
        except subprocess.TimeoutExpired:
            # Запись есть, запрос показан, ответа нет — остальные имена не пробуем
            # (иначе каждое добавило бы ещё KEYCHAIN_TIMEOUT_S ожидания)
            raise KeychainAccessError(f"нет ответа на запрос доступа к «{svce}»")
        except FileNotFoundError:
            return None
        out = r.stdout.decode("utf-8", "replace").strip()
        if r.returncode == 0 and out:
            log.debug("Keychain 服务名 '%s' 匹配成功", svce)
            # PBKDF2 派生：saltysalt, 1003 迭代, 16 字节
            return PBKDF2(out, b"saltysalt", dkLen=16, count=1003, hmac_hash_module=SHA1)
        # 44 = errSecItemNotFound (код не зависит от языка системы, в отличие от текста)
        if r.returncode != KEYCHAIN_NOT_FOUND:
            denied = f"доступ к «{svce}» не разрешён (код {r.returncode})"
    if denied:
        raise KeychainAccessError(denied)
    log.warning("所有 Keychain 服务名均未匹配: %s", MAC_KEYCHAIN_SVCES)
    return None


def _mac_decrypt(enc_value: bytes, key: bytes, host_key: str = "",
                 db_version: int = 0) -> str | None:
    """Mac Chromium cookie 解密：v10/v11 = AES-128-CBC, IV = 16 пробелов."""
    if not enc_value:
        return None
    if enc_value[:3] not in (b"v10", b"v11"):
        return _plain_or_none(enc_value)
    try:
        cipher = AES.new(key, AES.MODE_CBC, b" " * 16)
        decrypted = cipher.decrypt(enc_value[3:])
        pad_len = decrypted[-1]
        if 1 <= pad_len <= 16:
            decrypted = decrypted[:-pad_len]
        decrypted = _strip_host_hash(decrypted, host_key, db_version)
        return decrypted.decode("utf-8")
    except (ValueError, IndexError, UnicodeDecodeError):
        return None


# ---------- Linux ----------

LINUX_SAFE_STORAGE = "Claude Safe Storage"
LINUX_KWALLET_FOLDER = "Claude Keys"
LINUX_V10_PASSWORD = b"peanuts"
_LINUX_LIBSECRET_SCHEMAS = ("chrome_libsecret_os_crypt_password_v2",
                            "chrome_libsecret_os_crypt_password_v1")
_LINUX_APP_NAMES = ("claude", "Claude")


def _linux_derive_key(password: bytes) -> bytes:
    return PBKDF2(password, b"saltysalt", dkLen=16, count=1, hmac_hash_module=SHA1)


def _run_quiet(args: list[str]) -> str | None:
    """stdout команды или None. Без D-Bus/кошелька команды просто не отвечают."""
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=15,
                           stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    out = (r.stdout or "").strip()
    return out if r.returncode == 0 and out else None


def _kwallet_default_wallet() -> str:
    for tool in ("kreadconfig6", "kreadconfig5"):
        if shutil.which(tool):
            v = _run_quiet([tool, "--file", "kwalletrc", "--group", "Wallet",
                            "--key", "Default Wallet"])
            if v:
                return v
    return "kdewallet"


def _linux_keyring_password() -> bytes | None:
    """Пароль «Claude Safe Storage»: KWallet, затем Secret Service. Не логируется."""
    for tool in ("kwallet-query", "kwallet-query6"):
        if shutil.which(tool):
            pw = _run_quiet([tool, "-r", LINUX_SAFE_STORAGE, "-f", LINUX_KWALLET_FOLDER,
                             _kwallet_default_wallet()])
            if pw and "\n" not in pw:
                log.info("Linux: ключ куки найден в KWallet")
                return pw.encode("utf-8")
    if shutil.which("secret-tool"):
        for schema in _LINUX_LIBSECRET_SCHEMAS:
            for app in _LINUX_APP_NAMES:
                pw = _run_quiet(["secret-tool", "lookup", "xdg:schema", schema,
                                 "application", app])
                if pw:
                    log.info("Linux: ключ куки найден в Secret Service")
                    return pw.encode("utf-8")
    log.warning("Linux: «%s» не найден ни в KWallet, ни в Secret Service", LINUX_SAFE_STORAGE)
    return None


def _linux_decrypt_rows(target: list[tuple[str, str, bytes]], db_version: int) -> str | None:
    keys: dict[bytes, bytes | None] = {b"v10": _linux_derive_key(LINUX_V10_PASSWORD)}
    for h, _n, enc in target:
        prefix = enc[:3]
        if prefix not in keys:
            if prefix != b"v11":
                continue
            pw = _linux_keyring_password()
            # Без кошелька Chromium шифрует v11 пустым паролем
            keys[prefix] = _linux_derive_key(pw if pw is not None else b"")
        key = keys[prefix]
        decrypted = _mac_decrypt(enc, key, h, db_version) if key else None
        if decrypted and _valid_looking(decrypted):
            log.info("Linux: sessionKey расшифрован (%d символов)", len(decrypted))
            return decrypted
    log.warning("Linux: sessionKey не расшифровался")
    return None


# ---------- Windows ----------

def _win_load_master_key() -> bytes | None:
    """从 Local State 读 encrypted_key，DPAPI 解密得到 AES key。"""
    try:
        import win32crypt  # type: ignore
    except ImportError:
        log.warning("pywin32 не установлен — DPAPI недоступен")
        return None
    try:
        local_state = json.loads(
            claude_desktop_local_state_path().read_text(encoding="utf-8")
        )
        os_crypt = local_state.get("os_crypt", {})
        if os_crypt.get("app_bound_encrypted_key"):
            log.info("Local State содержит app_bound_encrypted_key (v20 возможен)")
        encrypted_key = base64.b64decode(os_crypt["encrypted_key"])
        if encrypted_key[:5] != b"DPAPI":
            log.warning("encrypted_key без префикса DPAPI")
            return None
        _, key = win32crypt.CryptUnprotectData(encrypted_key[5:], None, None, None, 0)
        return bytes(key)
    except Exception as e:  # pywintypes.error не наследует OSError
        log.warning("Не удалось получить master key: %s", e)
        return None


def _win_decrypt(enc_value: bytes, key: bytes, host_key: str = "",
                 db_version: int = HOST_HASH_DB_VERSION) -> str | None:
    """Win Chromium v10/v11 AES-256-GCM cookie 解密."""
    if not enc_value:
        return None
    if enc_value[:3] == b"v20":
        log.warning(_("cookies.v20_unsupported", env=SESSION_KEY_ENV))
        return None
    if enc_value[:3] not in (b"v10", b"v11"):
        return _plain_or_none(enc_value)
    try:
        nonce = enc_value[3:15]
        ciphertext = enc_value[15:-16]
        tag = enc_value[-16:]
        cipher = AES.new(key, AES.MODE_GCM, nonce=nonce)
        plaintext = cipher.decrypt_and_verify(ciphertext, tag)
        plaintext = _strip_host_hash(plaintext, host_key, db_version)
        return plaintext.decode("utf-8")
    except (ValueError, IndexError, UnicodeDecodeError):
        return None


# ---------- 高层 API ----------

def _valid_looking(sk: str) -> bool:
    return bool(sk) and sk.isascii() and sk.isprintable() and " " not in sk


def session_key_from_env() -> str | None:
    sk = (os.environ.get(SESSION_KEY_ENV) or "").strip()
    return sk or None


# ---------- Сохранённый ключ (fork BUTLER-SPB) ----------
# Запущенный Claude Desktop держит Cookies с монопольной блокировкой, поэтому
# ночной бэкап не может прочитать куки. Ключ, прочитанный когда файл был доступен
# (Claude закрыт или «Подготовка» перезапустила его), хранится зашифрованным:
# Windows — DPAPI CurrentUser (расшифровать может только этот пользователь на этом ПК).

def _stored_key_path() -> Path:
    from .config import CONFIG_DIR
    return CONFIG_DIR / ("session.key" if detect_platform() == "linux" else "session.dpapi")


def store_session_key(sk: str) -> bool:
    """Сохранить ключ. Windows — DPAPI; Linux — файл с правами 0600 (как ~/.ssh);
    macOS — no-op (ключ каждый раз читается из Связки ключей)."""
    if not sk:
        return False
    if detect_platform() == "linux":
        try:
            p = _stored_key_path()
            p.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(sk)
            os.chmod(p, 0o600)
            return True
        except OSError as e:
            log.warning("Не удалось сохранить sessionKey: %s", e)
            return False
    if detect_platform() != "win":
        return False
    try:
        import win32crypt  # type: ignore
        blob = win32crypt.CryptProtectData(
            sk.encode("utf-8"), "ClaudeDataBackup", None, None, None, 0)
        p = _stored_key_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(bytes(blob))
        return True
    except Exception as e:
        log.warning("Не удалось сохранить sessionKey: %s", e)
        return False


def load_stored_session_key() -> str | None:
    p = _stored_key_path()
    if not p.is_file():
        return None
    if detect_platform() == "linux":
        try:
            sk = p.read_text(encoding="utf-8").strip()
        except OSError as e:
            log.warning("Сохранённый sessionKey не читается: %s", e)
            return None
        return sk if _valid_looking(sk) else None
    if detect_platform() != "win":
        return None
    try:
        import win32crypt  # type: ignore
        _desc, data = win32crypt.CryptUnprotectData(p.read_bytes(), None, None, None, 0)
        sk = bytes(data).decode("utf-8")
        return sk if _valid_looking(sk) else None
    except Exception as e:
        log.warning("Сохранённый sessionKey не читается: %s", e)
        return None


def stored_key_info() -> dict:
    p = _stored_key_path()
    if not p.is_file():
        return {"present": False}
    from datetime import datetime
    return {"present": True,
            "saved_at": datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d %H:%M")}


def forget_stored_session_key() -> None:
    _stored_key_path().unlink(missing_ok=True)


def is_lock_error(err: BaseException | str) -> bool:
    s = str(err)
    return "WinError 32" in s or "заблокирован" in s or "being used by another process" in s


def read_session_key_from_desktop() -> tuple[str | None, str | None]:
    """Прочитать ключ из куки Desktop. Возвращает (ключ, ошибка).
    Ошибки: "locked" — файл занят запущенным Claude (Windows); "keychain" — macOS
    не дала доступ к «Claude Safe Storage»; "not_found" — нет входа в аккаунт."""
    try:
        sk = _session_key_from_cookie_db()
    except NoSessionCookie:
        return None, "not_found"
    except KeychainAccessError:
        return None, "keychain"
    except (sqlite3.Error, OSError, RuntimeError) as e:
        return None, ("locked" if is_lock_error(e) else str(e))
    return sk, (None if sk else "decrypt_failed")


def get_session_key() -> str | None:
    """拿到 claude.ai 的 sessionKey。拿不到返回 None，不抛异常。

    Порядок: CLAUDE_SESSION_KEY → cookie Claude Desktop (свежий ключ сразу
    сохраняется) → сохранённый ранее ключ.
    """
    env_sk = session_key_from_env()
    if env_sk:
        log.info(_("cookies.env_override", env=SESSION_KEY_ENV))
        return env_sk

    try:
        sk = _session_key_from_cookie_db()
    except NoSessionCookie:
        # Куки читаются, но входа нет: пользователь вышел из аккаунта в Desktop.
        # Старый сохранённый ключ не используем — он мог быть от другого входа.
        log.warning("В Claude Desktop нет входа в claude.ai — сохранённый ключ удалён")
        forget_stored_session_key()
        return None
    except (sqlite3.Error, OSError, RuntimeError) as e:
        log.warning(_("cookies.read_error", error=str(e)))
        sk = None
    if sk:
        store_session_key(sk)
        return sk

    stored = load_stored_session_key()
    if stored:
        log.info("sessionKey взят из сохранённого (%s)", _stored_key_path())
    return stored


class NoSessionCookie(Exception):
    """Cookies DB прочитана, но cookie sessionKey для claude.ai нет (нет входа)."""


def _session_key_from_cookie_db() -> str | None:
    """Ключ из Cookies DB. Ошибки чтения файла пробрасываются вызывающему;
    отсутствие cookie — NoSessionCookie; None — cookie есть, но не расшифровалась."""
    rows, db_version = _read_cookie_db()

    target = [
        (h, n, v) for (h, n, v) in rows
        if n == SESSION_KEY_NAME and any(host in h for host in CLAUDE_HOSTS)
    ]
    if not target:
        log.debug(_("cookies.not_found"))
        raise NoSessionCookie()
    log.debug("Cookies DB version=%d, sessionKey записей: %d", db_version, len(target))

    platform = detect_platform()

    if platform == "mac":
        key = _mac_find_safe_storage_key()
        if not key:
            return None
        for h, _n, enc in target:
            decrypted = _mac_decrypt(enc, key, h, db_version)
            if decrypted and _valid_looking(decrypted):
                log.info(_("cookies.mac_decrypt_ok", n=len(decrypted)))
                return decrypted
        log.warning(_("cookies.mac_decrypt_fail"))
        return None

    if platform == "win":
        key = _win_load_master_key()
        if not key:
            return None
        for h, _n, enc in target:
            decrypted = _win_decrypt(enc, key, h, db_version)
            if decrypted and _valid_looking(decrypted):
                log.info(_("cookies.win_decrypt_ok", n=len(decrypted)))
                return decrypted
        log.warning(_("cookies.win_decrypt_fail"))
        return None

    if platform == "linux":
        return _linux_decrypt_rows(target, db_version)

    return None


def describe_cookie_state() -> dict:
    """诊断用：告诉 UI 当前 cookie 情况。不解密 sessionKey 也不返回内容。"""
    r: dict = {"platform": detect_platform(),
               "env_override": session_key_from_env() is not None}
    try:
        rows, db_version = _read_cookie_db()
        r["cookies_readable"] = True
        r["cookies_db_version"] = db_version
        r["cookies_count"] = len(rows)
        r["has_session_key"] = any(n == SESSION_KEY_NAME for _, n, _ in rows)
        r["session_key_formats"] = sorted({
            v[:3].decode("ascii", "replace") for _, n, v in rows
            if n == SESSION_KEY_NAME and v
        })
        r["hosts_seen"] = sorted({h for h, _, _ in rows})
    except (FileNotFoundError, RuntimeError) as e:
        r["cookies_readable"] = False
        r["has_session_key"] = False
        r["error"] = str(e)
    except (sqlite3.Error, OSError) as e:
        r["cookies_readable"] = False
        r["has_session_key"] = False
        r["error"] = f"sqlite error: {e}"
    r["locked"] = bool(r.get("error")) and is_lock_error(r["error"])
    r["stored_key"] = stored_key_info()
    if r["env_override"] or r["stored_key"]["present"]:
        r["has_session_key"] = True
    return r


if __name__ == "__main__":
    import json as _json
    print("--- cookie state ---")
    print(_json.dumps(describe_cookie_state(), ensure_ascii=False, indent=2))
    sk = get_session_key()
    if sk:
        print(f"--- sessionKey: найден (len={len(sk)}) ---")
    else:
        print("--- sessionKey: None (未登录/解密失败/账号不可用) ---")
