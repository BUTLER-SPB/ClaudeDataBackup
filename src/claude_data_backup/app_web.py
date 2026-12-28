"""Окно «Бэкап Claude» на HTML (pywebview): Edge WebView2 на Windows, WebKit на macOS.

Интерфейс — src/claude_data_backup/web/index.html, логика — класс Api ниже
(методы вызываются из JS как window.pywebview.api.<метод>(), события из Python
приходят в window.onBackend). Бэкап и чтение ключа выполняются отдельными
процессами — окно не может из-за них зависнуть.
Если защита claude.ai не пускает прямые запросы, ручной бэкап ходит в claude.ai
через отдельное окно браузера (browser_bridge); проверку Cloudflare в нём
проходит пользователь.
Если WebView недоступен, запускается запасное окно app_ru (customtkinter).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from datetime import datetime
from pathlib import Path

from . import __version__
from . import config as cfg
from . import history
from . import manifest as mf
from . import cloud
from . import snapshot
from . import task_backend
from .log import get_logger, log_path, setup_logging

log = get_logger(__name__)

WEB_DIR = Path(__file__).with_name("web")
IS_WIN = sys.platform == "win32"
_NO_WINDOW = 0x08000000 if IS_WIN else 0
READ_KEY_TIMEOUT_S = 90


def _python_console() -> str:
    """Интерпретатор для дочерних процессов (без окна консоли: CREATE_NO_WINDOW)."""
    scripts = Path(sys.prefix) / ("Scripts" if IS_WIN else "bin")
    for name in (("python.exe",) if IS_WIN else ("python3", "python")):
        if (scripts / name).is_file():
            return str(scripts / name)
    return sys.executable


def _child_env(**extra: str) -> dict:
    env = dict(os.environ, PYTHONUTF8="1", PYTHONUNBUFFERED="1")
    env.update(extra)
    return env


def _open(path: Path) -> None:
    if IS_WIN:
        os.startfile(str(path))  # noqa: S606
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


def key_error_text(err: str | None) -> str:
    """Понятный текст ошибки чтения ключа (сырые детали — в журнале)."""
    return {
        "keychain": "macOS не дала доступ к «Claude Safe Storage». Нажмите ещё раз "
                    "и выберите «Разрешить всегда».",
        "not_found": "В Claude Desktop нет входа в аккаунт claude.ai — войдите и повторите.",
        "locked": "Claude Desktop не дал прочитать файл с ключом. Повторите попытку.",
        "decrypt_failed": "Ключ найден, но не расшифровался. Подробности — в журнале.",
    }.get(err or "", "Не удалось прочитать ключ claude.ai. Подробности — в журнале.")


def _compact_prep(r: dict) -> dict:
    """То, что окно показывает сразу при открытии (без повторной проверки)."""
    d, k, c = r.get("desktop", {}), r.get("key", {}), r.get("claude_code", {})
    on = k.get("online", {})
    return {
        "time": r.get("time"),
        "desktop": {"found": d.get("found"), "profile": d.get("profile"),
                    "running": d.get("running")},
        "key": {"found": k.get("found"), "source": k.get("source"),
                "locked": k.get("locked"), "error": k.get("error"),
                "saved_at": (k.get("stored") or {}).get("saved_at")},
        "online": {"checked": on.get("checked"), "ok": on.get("ok"),
                   "orgs": on.get("orgs"), "org_names": on.get("org_names", []),
                   "error": on.get("error"), "kind": on.get("kind")},
        "code": {"found": c.get("found"), "dir": c.get("projects_dir"),
                 "sessions": (c.get("sessions") or {}).get("real", 0)},
    }


class Api:
    # Можно ли открыть окно браузера claude.ai (browser_bridge); в веб-версии — нет
    browser_possible = True

    def __init__(self) -> None:
        self._window = None
        self._busy = threading.Lock()
        self._login: cloud.Login | None = None

    # ── события в JS ────────────────────────────────────────
    def _emit(self, kind: str, **data) -> None:
        if not self._window:
            return
        payload = json.dumps({"type": kind, **data}, ensure_ascii=False)
        try:
            self._window.evaluate_js(f"window.onBackend && window.onBackend({payload})")
        except Exception:
            log.debug("evaluate_js failed", exc_info=True)

    # ── состояние ───────────────────────────────────────────
    def get_state(self) -> dict:
        bdir = cfg.get_backup_dir()
        conf = cfg.load_config()
        summary = {"conversations": 0, "sessions": 0, "last_backup": None}
        if (bdir / "manifest.json").is_file():
            man = mf.load_manifest(bdir)
            s = mf.summary(man)
            summary = {"conversations": s.get("conversation_count", 0),
                       "sessions": s.get("session_count", 0),
                       "last_backup": man.get("last_backup_time") or None}
        return {
            "version": __version__,
            "platform": sys.platform,
            "backup_dir": str(bdir),
            "has_backup": (bdir / "manifest.json").is_file(),
            "has_viewer": (bdir / "index.html").is_file(),
            "first_run": not conf.get("prepared_at"),
            "schedule_auto_done": bool(conf.get("schedule_auto_done")),
            "prep": conf.get("last_prep"),
            "summary": summary,
            "history": history.read(bdir, 60),
            "busy": self._busy.locked(),
            "schedule_supported": task_backend.get() is not None,
            "browser_window": self.browser_possible,
            "snapshots": snapshot.find_snapshots(bdir),
            "cloud": cloud.state(),
        }

    def get_task(self) -> dict:
        tb = task_backend.get()
        if tb is None:
            return {"exists": False, "supported": False}
        info = tb.query()
        info["ours"] = tb.is_ours(info)
        info["supported"] = True
        return info

    # ── подготовка и ключ ───────────────────────────────────
    def prepare(self, read_key: bool = True) -> dict:
        """read_key=False — не трогать куки (на macOS не вызывать снова запрос
        к Связке ключей, если пользователь в нём уже отказал)."""
        from .prepare import run_prepare
        try:
            r = _compact_prep(run_prepare(read_key=bool(read_key)))
        except Exception as e:
            log.error("prepare failed", exc_info=True)
            return {"error": str(e)}
        conf = cfg.load_config()
        prev = conf.get("last_prep") or {}
        if not read_key and (r.get("key") or {}).get("error") == "skipped" and prev.get("key"):
            # Ключ в этот раз не читали — оставляем прежнее состояние ключа и входа,
            # иначе после отказа в Связке ключей пропал бы баннер «Разрешить доступ»
            r["key"], r["online"] = prev.get("key"), prev.get("online", {"checked": False})
        self._adjust_prep(r)
        conf["last_prep"] = r
        if (r.get("online") or {}).get("kind") == "blocked":
            conf["claude_via_browser"] = True
        cfg.save_config(conf)
        return r

    def _adjust_prep(self, r: dict) -> None:
        """Поправить результат «Подготовки» перед сохранением (веб-версия)."""

    def read_key(self) -> dict:
        """Закрыть Claude Desktop, прочитать ключ, запустить Claude снова.
        Выполняется отдельным процессом с таймаутом; если он не уложился —
        процесс останавливается, а Claude запускается отсюда."""
        if not self._busy.acquire(blocking=False):
            return {"ok": False, "error": "Подождите, идёт другая операция"}
        if not IS_WIN:
            # macOS: Claude закрывать не нужно — куки читаются копией, а ключ
            # шифрования macOS выдаёт из Связки ключей. Делаем полную проверку
            # (один системный запрос + проверка входа онлайн) — окну не нужно
            # запускать её повторно и вызывать второй запрос.
            try:
                r = self.prepare(True)
            finally:
                self._busy.release()
            k = (r or {}).get("key") or {}
            if k.get("found"):
                return {"ok": True, "prep": r}
            log.warning("read_key(mac): %s", k.get("error") or r.get("error"))
            return {"ok": False, "prep": r, "error": key_error_text(k.get("error"))}
        from . import paths
        from .desktop_control import current_relaunch_command, launch
        res: dict = {"ok": False}
        try:
            cmd = current_relaunch_command()
            log.info("read_key: helper start, relaunch=%s", cmd)
            try:
                p = subprocess.run(
                    [_python_console(), "-m", "claude_data_backup.desktop_control"],
                    capture_output=True, text=True, encoding="utf-8", errors="replace",
                    timeout=READ_KEY_TIMEOUT_S, env=_child_env(), creationflags=_NO_WINDOW)
                lines = [ln for ln in p.stdout.splitlines() if ln.strip().startswith("{")]
                res = json.loads(lines[-1]) if lines else {
                    "ok": False, "error": (p.stderr or "нет ответа").strip()[-300:]}
            except subprocess.TimeoutExpired:
                log.error("read_key: helper timeout")
                res = {"ok": False, "error": "Чтение ключа не уложилось в "
                       f"{READ_KEY_TIMEOUT_S} с и было остановлено. Подробности — в журнале."}
            except Exception:
                log.error("read_key failed", exc_info=True)
                res = {"ok": False, "error": key_error_text(None)}
            if cmd and not paths.list_desktop_processes():
                res["relaunched"] = launch(cmd)
            log.info("read_key: result ok=%s error=%s", res.get("ok"), res.get("error"))
        finally:
            self._busy.release()
        return res

    # ── бэкап ───────────────────────────────────────────────
    def backup(self) -> dict:
        if not self._busy.acquire(blocking=False):
            return {"started": False, "error": "Подождите, идёт другая операция"}
        threading.Thread(target=self._run_backup, daemon=True).start()
        return {"started": True}

    def _claude_via_browser(self) -> bool:
        """Нужно ли окно браузера: защита claude.ai уже отказывала программе
        (в «Подготовке» или в одном из последних бэкапов)."""
        conf = cfg.load_config()
        if conf.get("claude_via_browser"):
            return True
        if ((conf.get("last_prep") or {}).get("online") or {}).get("kind") == "blocked":
            return True
        return any((r.get("mode_a") or {}).get("kind") == "blocked"
                   for r in history.read(cfg.get_backup_dir(), 20))

    @staticmethod
    def _remember_via_browser() -> None:
        conf = cfg.load_config()
        if not conf.get("claude_via_browser"):
            conf["claude_via_browser"] = True
            cfg.save_config(conf)

    def _open_browser_session(self, sk: str):
        """Скрытое окно pywebview на claude.ai (веб-версия открывает Chrome)."""
        import webview
        from .browser_bridge import BrowserSession
        return BrowserSession.open(webview, sk, on_status=lambda m: self._emit("log", line=m))

    def _start_browser_bridge(self):
        """Окно claude.ai + локальный мост для процесса бэкапа. None — не вышло."""
        try:
            from . import cookies
            from .browser_bridge import BridgeServer
            sk = cookies.get_session_key()
            if not sk:
                return None
            sess = self._open_browser_session(sk)
            srv = BridgeServer(sess.fetch).start()
            log.info("backup: claude.ai через окно браузера")
            self._emit("log", line="claude.ai: запросы идут через окно браузера "
                                   "(защита claude.ai не пускает программу напрямую)")
            return sess, srv
        except Exception as e:
            log.error("browser bridge failed", exc_info=True)
            self._emit("log", line=f"Окно claude.ai открыть не удалось ({e}) — пробую напрямую")
            return None

    def _run_cli(self, via_browser: bool) -> tuple[int, dict | None]:
        """Один прогон бэкапа отдельным процессом: (код, запись истории)."""
        started = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        code = 1
        bridge = None
        try:
            env = _child_env(CDB_TRIGGER="manual")
            if via_browser:
                bridge = self._start_browser_bridge()
                if bridge:
                    from .api_fetcher import BRIDGE_ENV
                    env[BRIDGE_ENV] = bridge[1].url
            p = subprocess.Popen(
                [_python_console(), "-m", "claude_data_backup.main", "--incremental"],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                encoding="utf-8", errors="replace",
                env=env, creationflags=_NO_WINDOW)
            assert p.stdout is not None
            for line in p.stdout:
                if line.strip():
                    self._emit("log", line=line.rstrip())
            code = p.wait()
        except Exception as e:
            log.error("backup failed", exc_info=True)
            self._emit("log", line=f"Не удалось запустить бэкап: {e}")
        finally:
            if bridge:
                for closer in (bridge[1].close, bridge[0].close):
                    try:
                        closer()
                    except Exception:
                        log.debug("bridge close failed", exc_info=True)
        last = history.read(cfg.get_backup_dir(), 1)
        rec = last[0] if last and last[0].get("time", "") >= started else None
        return code, rec

    def _run_backup(self) -> None:
        code, rec = 1, None
        try:
            via = self._claude_via_browser()
            code, rec = self._run_cli(via)
            if (not via and self.browser_possible and rec
                    and (rec.get("mode_a") or {}).get("kind") == "blocked"):
                # Защита claude.ai не пустила программу — сразу повторяем через окно
                # браузера, чтобы пользователю не нажимать «Сделать бэкап» ещё раз
                log.info("backup: отказ защиты claude.ai — повтор через окно браузера")
                self._emit("log", line="claude.ai не пустил программу напрямую — "
                                       "повторяю через окно claude.ai")
                via = True
                code, rec = self._run_cli(True)
            if via:
                self._remember_via_browser()
        finally:
            self._busy.release()
        self._emit("done", exit_code=(rec or {}).get("exit_code", code), record=rec)

    # ── восстановление ──────────────────────────────────────
    def restore_list(self, folder: str | None = None) -> dict:
        """Снимки в папке бэкапа (или в другой — например, с прежнего компьютера)."""
        d = Path(folder.strip()).expanduser() if folder else cfg.get_backup_dir()
        return {"folder": str(d), "snapshots": snapshot.find_snapshots(d)}

    def restore_pick(self) -> dict:
        p = self._pick_folder()
        return self.restore_list(str(p)) if p else {}

    @staticmethod
    def _pairs(mapping) -> list[tuple[str, str]]:
        return [(str(a), str(b).strip()) for a, b in (mapping or []) if a and str(b or "").strip()]

    def restore_plan(self, path: str, mapping=None) -> dict:
        """Что будет сделано. Ничего не меняет."""
        if not self._busy.acquire(blocking=False):
            return {"error": "Подождите, идёт другая операция"}
        try:
            return snapshot.restore(Path(path), mapping=self._pairs(mapping)).to_dict()
        except Exception as e:
            log.error("restore plan failed", exc_info=True)
            return {"error": f"Не удалось прочитать снимок: {e}"}
        finally:
            self._busy.release()

    def restore_apply(self, path: str, mapping=None, code_only: bool = False) -> dict:
        if not self._busy.acquire(blocking=False):
            return {"started": False, "error": "Подождите, идёт другая операция"}

        def work() -> None:
            try:
                rep = snapshot.restore(
                    Path(path), apply=True, mapping=self._pairs(mapping), code_only=bool(code_only),
                    logger=lambda m: self._emit("log", line=m)).to_dict()
            except Exception as e:
                log.error("restore failed", exc_info=True)
                rep = {"error": f"Восстановление прервано: {e}"}
            finally:
                self._busy.release()
            self._emit("restored", report=rep)
        threading.Thread(target=work, daemon=True).start()
        return {"started": True}

    # ── Яндекс.Диск ─────────────────────────────────────────
    def cloud_connect(self, password: str | None = None) -> dict:
        """Начать вход: вернуть ссылку. Итог придёт событием cloud_connected."""
        self.cloud_cancel()
        try:
            login = cloud.Login()
            self._login = login
            url = login.wait_url()
        except cloud.CloudError as e:
            return {"error": str(e)}
        except Exception as e:
            log.error("cloud connect failed", exc_info=True)
            return {"error": f"Не удалось начать вход: {type(e).__name__}"}

        def work() -> None:
            res: dict = {"ok": True}
            try:
                cloud.finish_connect(login.wait_token(), password or None)
            except cloud.CloudError as e:
                res = {"ok": False, "error": str(e), "kind": e.kind}
            except Exception as e:
                log.error("cloud connect failed: %s", type(e).__name__)
                res = {"ok": False, "error": f"Не удалось подключить: {type(e).__name__}"}
            if self._login is not login:
                return                     # вход отменён или начат заново
            self._login = None
            self._emit("cloud_connected", **res)
        threading.Thread(target=work, daemon=True).start()
        return {"url": url}

    def cloud_open_login(self, _url: str | None = None) -> dict:
        """Открыть страницу входа в браузере (в веб-версии её открывает сама страница)."""
        if self._login and self._login.url:
            import webbrowser
            webbrowser.open(self._login.url)
        return {}

    def cloud_cancel(self) -> dict:
        login, self._login = self._login, None
        if login:
            login.cancel()
        return {}

    def cloud_disconnect(self) -> dict:
        cloud.disconnect()
        return {"ok": True}

    def cloud_upload(self) -> dict:
        def job() -> dict:
            return cloud.upload(cfg.get_backup_dir(), lambda m: self._emit("log", line=m))
        return self._cloud_job(job, "cloud_uploaded")

    def cloud_list(self) -> dict:
        try:
            return {"machines": cloud.list_machines(), "this": snapshot.machine_id()}
        except cloud.CloudError as e:
            return {"error": str(e)}

    def cloud_download(self, machine: str) -> dict:
        def job() -> dict:
            d = cloud.download(str(machine), lambda m: self._emit("log", line=m))
            return {"status": "ok", **self.restore_list(str(d))}
        return self._cloud_job(job, "cloud_downloaded")

    def _cloud_job(self, job, event: str) -> dict:
        if not self._busy.acquire(blocking=False):
            return {"started": False, "error": "Подождите, идёт другая операция"}

        def work() -> None:
            try:
                res = job()
            except cloud.CloudError as e:
                res = {"status": "error", "reason": str(e)}
            except Exception as e:
                log.error("%s failed", event, exc_info=True)
                res = {"status": "error", "reason": f"{type(e).__name__}: {e}"[:300]}
            finally:
                self._busy.release()
            self._emit(event, result=res)
        threading.Thread(target=work, daemon=True).start()
        return {"started": True}

    # ── папка ───────────────────────────────────────────────
    def _pick_folder(self) -> Path | None:
        import webview
        cur = cfg.get_backup_dir()
        kind = getattr(getattr(webview, "FileDialog", None), "FOLDER", None) \
            or getattr(webview, "FOLDER_DIALOG", 20)
        picked = self._window.create_file_dialog(
            kind, directory=str(cur if cur.exists() else Path.home()))
        if not picked:
            return None
        return Path(picked[0] if isinstance(picked, (list, tuple)) else picked)

    def choose_dir(self) -> dict:
        cur = cfg.get_backup_dir()
        p = self._pick_folder()
        if not p:
            return {"changed": False}
        try:
            p.mkdir(parents=True, exist_ok=True)
            probe = p / ".write-test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
        except OSError as e:
            return {"changed": False, "error": f"Нет записи в {p}: {e}"}
        cfg.set_backup_dir(p)
        return {"changed": True, "path": str(p), "old": str(cur)}

    def open_dir(self) -> None:
        d = cfg.get_backup_dir()
        d.mkdir(parents=True, exist_ok=True)
        _open(d)

    def open_viewer(self) -> dict:
        idx = cfg.get_backup_dir() / "index.html"
        if not idx.is_file():
            return {"ok": False}
        _open(idx)
        return {"ok": True}

    def open_log(self) -> None:
        _open(log_path())

    # ── расписание (Планировщик Windows / launchd) ─────────
    def set_schedule(self, enabled: bool, at: str = "03:30") -> dict:
        tb = task_backend.get()
        if tb is None:
            return {"ok": False, "error": "Расписание на этой системе не поддерживается"}
        if enabled and not tb.valid_time(at):
            return {"ok": False, "error": "Время в формате ЧЧ:ММ, например 03:30"}
        ok, err = tb.install(at) if enabled else tb.remove()
        conf = cfg.load_config()
        conf["schedule_auto_done"] = True
        cfg.save_config(conf)
        return {"ok": ok, "error": err, "task": self.get_task()}

    def ensure_default_schedule(self) -> dict:
        """Первый запуск: создать ежедневную задачу, если её ещё нет."""
        conf = cfg.load_config()
        tb = task_backend.get()
        if conf.get("schedule_auto_done") or tb is None:
            return {"created": False, "task": self.get_task()}
        info = self.get_task()
        created = False
        if not info.get("ours"):
            created, _err = tb.install(tb.DEFAULT_TIME)
        conf["schedule_auto_done"] = True
        cfg.save_config(conf)
        return {"created": created, "task": self.get_task()}


APP_ID = "BUTLER.ClaudeBackup"


def _win_set_app_id() -> None:
    """Своя группа на панели задач (иначе окно считается «Python»)."""
    if IS_WIN:
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
        except Exception:
            pass


def _win_set_icon(title: str) -> None:
    """Иконка окна и панели задач (WinForms-окно pywebview берёт иконку python)."""
    if not IS_WIN:
        return
    ico = Path(__file__).with_name("app-icon.ico")
    if not ico.is_file():
        return
    try:
        import ctypes
        u32 = ctypes.windll.user32
        u32.FindWindowW.restype = ctypes.c_void_p
        u32.LoadImageW.restype = ctypes.c_void_p
        u32.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]
        hwnd = u32.FindWindowW(None, title)
        if not hwnd:
            return
        IMAGE_ICON, LR_LOADFROMFILE, WM_SETICON = 1, 0x10, 0x80
        for kind, size in ((1, 256), (0, 32)):  # ICON_BIG, ICON_SMALL
            h = u32.LoadImageW(None, str(ico), IMAGE_ICON, size, size, LR_LOADFROMFILE)
            if h:
                u32.SendMessageW(hwnd, WM_SETICON, kind, h)
    except Exception:
        log.debug("set icon failed", exc_info=True)


def _mac_set_identity(name: str) -> None:
    """macOS: имя в строке меню и иконка в Dock. Окно запускается интерпретатором
    из venv (не из .app), поэтому без этого показывались бы «Python» и его иконка."""
    if sys.platform != "darwin":
        return
    # Имя: известный приём — правка infoDictionary до создания меню. Если словарь
    # окажется неизменяемым, имя останется «Python», но иконка всё равно ставится.
    try:
        from Foundation import NSBundle  # type: ignore
        info = NSBundle.mainBundle().infoDictionary()
        if info is not None:
            info["CFBundleName"] = name
            info["CFBundleDisplayName"] = name
    except Exception:
        log.warning("macOS: не удалось задать имя приложения", exc_info=True)
    try:
        from AppKit import NSApplication, NSImage  # type: ignore
        icns = Path(__file__).with_name("app-icon.icns")
        if icns.is_file():
            img = NSImage.alloc().initWithContentsOfFile_(str(icns))
            if img is not None:
                NSApplication.sharedApplication().setApplicationIconImage_(img)
    except Exception:
        log.warning("macOS: не удалось задать иконку", exc_info=True)


def _background() -> str:
    try:
        import darkdetect
        return "#111214" if darkdetect.isDark() else "#F4F5F7"
    except Exception:
        return "#F4F5F7"


def main() -> None:
    setup_logging()
    log.info("=== ClaudeDataBackup app_web v%s ===", __version__)
    try:
        import webview
    except Exception:
        log.warning("pywebview недоступен — запасное окно", exc_info=True)
        from .app_ru import main as fallback
        fallback()
        return
    api = Api()
    title = "Бэкап Claude"
    _win_set_app_id()
    _mac_set_identity(title)
    try:
        win = webview.create_window(
            title, url=(WEB_DIR / "index.html").as_uri(), js_api=api,
            width=1080, height=800, min_size=(760, 620),
            background_color=_background(), text_select=False)
        api._window = win
        win.events.shown += lambda: (_win_set_icon(title), _mac_set_identity(title))
        webview.start(debug=bool(os.environ.get("CDB_WEB_DEBUG")),
                      storage_path=str(cfg.CONFIG_DIR / "webview"))
    except Exception:
        log.error("WebView не запустился — запасное окно", exc_info=True)
        from .app_ru import main as fallback
        fallback()


if __name__ == "__main__":
    main()
