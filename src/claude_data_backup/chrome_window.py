"""Окно Google Chrome / Chromium для запросов к claude.ai на Linux (v0.7.1).

Веб-версии (app_server) нечем открыть своё окно браузера, а защита claude.ai
(Cloudflare) не пускает прямые запросы программы. Поэтому при ручном бэкапе
запускается отдельный Chrome с собственным профилем
(~/.claude-data-backup/chrome-profile) — окно-приложение на claude.ai. Если
Cloudflare показывает проверку, окно разворачивается, и её проходит
пользователь. Запросы к API выполняет страница (browser_bridge.BrowserSession).

Управление — DevTools Protocol через --remote-debugging-pipe (fd 3 — команды,
fd 4 — ответы, сообщения JSON с нулевым байтом в конце): без открытого порта
и без сторонних библиотек. ChromeWindow повторяет методы окна pywebview,
которые нужны BrowserSession: evaluate_js, load_url, show, restore, hide, destroy.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
from pathlib import Path

from .log import get_logger

log = get_logger(__name__)

CHROME_NAMES = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser")
CALL_TIMEOUT_S = 30
_DISPLAY_VARS = ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "XDG_RUNTIME_DIR",
                 "DBUS_SESSION_BUS_ADDRESS")
# Процессы рабочего стола, у которых можно взять DISPLAY (служба systemd его не знает)
_SESSION_PROCS = ("plasmashell", "kwin_x11", "kwin_wayland", "gnome-shell", "xfce4-session",
                  "xfwm4", "cinnamon", "mate-session", "lxsession", "startplasma-x11",
                  "Xorg", "xrdp-chansrv")


class ChromeError(RuntimeError):
    pass


def find_chrome() -> str | None:
    custom = os.environ.get("CDB_CHROME")
    if custom and Path(custom).is_file():
        return custom
    for name in CHROME_NAMES:
        p = shutil.which(name)
        if p:
            return p
    return None


def _proc_env(pid: str) -> dict[str, str]:
    try:
        raw = Path(f"/proc/{pid}/environ").read_bytes()
    except OSError:
        return {}
    out = {}
    for item in raw.split(b"\0"):
        k, _, v = item.partition(b"=")
        if k:
            out[k.decode(errors="replace")] = v.decode(errors="replace")
    return out


def display_env() -> dict[str, str]:
    """Переменные экрана: свои, а если их нет (служба systemd) — у процесса
    рабочего стола этого пользователя. Пусто — экрана нет (сервер без RDP)."""
    if os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
        return {k: os.environ[k] for k in _DISPLAY_VARS if os.environ.get(k)}
    if not hasattr(os, "getuid"):  # Windows
        return {}
    uid = os.getuid()
    try:
        pids = [p for p in os.listdir("/proc") if p.isdigit()]
    except OSError:
        return {}
    for pid in pids:
        try:
            if os.stat(f"/proc/{pid}").st_uid != uid:
                continue
            name = Path(f"/proc/{pid}/comm").read_text().strip()
        except OSError:
            continue
        if name not in _SESSION_PROCS:
            continue
        env = _proc_env(pid)
        if env.get("DISPLAY") or env.get("WAYLAND_DISPLAY"):
            log.info("chrome: экран взят у процесса %s (%s)", name, env.get("DISPLAY")
                     or env.get("WAYLAND_DISPLAY"))
            return {k: env[k] for k in _DISPLAY_VARS if env.get(k)}
    return {}


def available() -> bool:
    return bool(find_chrome() and display_env())


class ChromeWindow:
    """Окно Chrome на url, управляемое через --remote-debugging-pipe."""

    def __init__(self, url: str, profile_dir: Path, title: str = "",
                 width: int = 520, height: int = 700, headless: bool = False):
        exe = find_chrome()
        if not exe:
            raise ChromeError("Google Chrome / Chromium не найден")
        env = dict(os.environ)
        disp = display_env()
        if not disp and not headless:
            raise ChromeError("Нет экрана (DISPLAY) для окна Chrome")
        env.update(disp)
        profile_dir.mkdir(parents=True, exist_ok=True)
        args = [exe, f"--user-data-dir={profile_dir}", "--remote-debugging-pipe",
                "--no-first-run", "--no-default-browser-check", "--disable-sync",
                "--password-store=basic", f"--window-size={width},{height}",
                f"--app={url}"]
        if headless:                         # только для тестов
            args[1:1] = ["--headless=new"]
        cmd_r, self._cmd_w = os.pipe()       # мы пишем → Chrome читает fd 3
        self._res_r, res_w = os.pipe()       # Chrome пишет fd 4 → мы читаем

        def child_fds():
            # сначала копии на свободные номера: cmd_r/res_w сами могут быть 3 или 4
            a, b = os.dup(cmd_r), os.dup(res_w)
            os.dup2(a, 3)
            os.dup2(b, 4)

        self._proc = subprocess.Popen(args, env=env, pass_fds=(3, 4), preexec_fn=child_fds,
                                      stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                      stderr=subprocess.DEVNULL, start_new_session=True)
        os.close(cmd_r)
        os.close(res_w)
        self._lock = threading.Lock()
        self._seq = 0
        self._waiting: dict[int, dict] = {}
        self._cond = threading.Condition()
        self._closed = False
        threading.Thread(target=self._reader, daemon=True).start()
        self.title = title
        self._target, self._session = self._attach(url)
        self._window_id = None
        log.info("chrome: окно открыто (%s)", exe)

    # ── протокол ────────────────────────────────────────────
    def _reader(self) -> None:
        buf = b""
        while True:
            try:
                chunk = os.read(self._res_r, 1 << 16)
            except OSError:
                chunk = b""
            if not chunk:
                break
            buf += chunk
            while b"\0" in buf:
                raw, buf = buf.split(b"\0", 1)
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                if "id" in msg:
                    with self._cond:
                        self._waiting[msg["id"]] = msg
                        self._cond.notify_all()
        with self._cond:
            self._closed = True
            self._cond.notify_all()

    def call(self, method: str, params: dict | None = None, session: bool = True,
             timeout: float = CALL_TIMEOUT_S) -> dict:
        with self._lock:
            self._seq += 1
            mid = self._seq
            msg = {"id": mid, "method": method, "params": params or {}}
            if session and getattr(self, "_session", None):
                msg["sessionId"] = self._session
            try:
                os.write(self._cmd_w, json.dumps(msg).encode("utf-8") + b"\0")
            except OSError as e:
                raise ChromeError(f"Chrome закрыт: {e}") from e
        with self._cond:
            ok = self._cond.wait_for(lambda: mid in self._waiting or self._closed, timeout)
            resp = self._waiting.pop(mid, None)
        if resp is None:
            raise ChromeError("Chrome закрыт" if self._closed or not ok else "нет ответа")
        if "error" in resp:
            raise ChromeError(str(resp["error"].get("message") or resp["error"]))
        return resp.get("result") or {}

    def _attach(self, url: str) -> tuple[str, str]:
        import time
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            targets = self.call("Target.getTargets", session=False).get("targetInfos", [])
            pages = [t for t in targets if t.get("type") == "page"]
            if pages:
                t = pages[0]
                sid = self.call("Target.attachToTarget",
                                {"targetId": t["targetId"], "flatten": True},
                                session=False)["sessionId"]
                return t["targetId"], sid
            time.sleep(0.3)
        raise ChromeError("окно Chrome не открылось")

    # ── методы окна (как у pywebview) ───────────────────────
    @property
    def closed(self) -> bool:
        return self._closed or self._proc.poll() is not None

    def evaluate_js(self, script: str):
        r = self.call("Runtime.evaluate", {"expression": script, "returnByValue": True})
        if r.get("exceptionDetails"):
            return None
        return (r.get("result") or {}).get("value")

    def load_url(self, url: str) -> None:
        self.call("Page.navigate", {"url": url})

    def _set_state(self, state: str) -> None:
        try:
            if self._window_id is None:
                self._window_id = self.call("Browser.getWindowForTarget",
                                            {"targetId": self._target},
                                            session=False)["windowId"]
            self.call("Browser.setWindowBounds",
                      {"windowId": self._window_id, "bounds": {"windowState": state}},
                      session=False)
        except ChromeError:
            log.debug("chrome: windowState %s не применён", state, exc_info=True)

    def show(self) -> None:
        self._set_state("normal")
        try:
            self.call("Page.bringToFront")
        except ChromeError:
            pass

    def restore(self) -> None:
        self._set_state("normal")

    def hide(self) -> None:
        self._set_state("minimized")

    def destroy(self) -> None:
        try:
            self.call("Browser.close", session=False, timeout=5)
        except ChromeError:
            pass
        try:
            self._proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self._proc.kill()
        for fd in (self._cmd_w, self._res_r):
            try:
                os.close(fd)
            except OSError:
                pass
