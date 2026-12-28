"""Веб-версия окна «Бэкап Claude» для Linux (и серверов без экрана), v0.7.0.

Тот же интерфейс web/index.html и тот же класс Api, что у окна app_web, но
вместо pywebview — небольшой HTTP-сервер:
  GET  /                 страница (с прослойкой window.pywebview.api → fetch)
  POST /api/<метод>      вызов метода Api, тело {"args": [...]}
  GET  /api/events       события (журнал бэкапа, «готово») — long-poll
  GET  /viewer           просмотрщик index.html из папки бэкапа
  GET  /files/<имя>      вложения (PDF), на которые ссылается просмотрщик
  GET  /log              журнал программы (конец файла)

Доступ — только с токеном: ссылка /?token=… ставит куки и больше токен не
нужен. Токен хранится в ~/.claude-data-backup/web_token (0600). По умолчанию
сервер слушает только 127.0.0.1; другой адрес (--host) — на свой риск: в
просмотрщике все чаты.

Запуск: claude-backup-web [--host 127.0.0.1] [--port 8770] [--open]
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
import threading
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import __version__
from . import config as cfg
from .app_web import WEB_DIR, Api
from .log import get_logger, log_path, setup_logging

log = get_logger(__name__)

DEFAULT_PORT = 8770
COOKIE = "cdb_token"
EVENTS_WAIT_S = 25
LOG_TAIL_BYTES = 400_000

# Методы Api, доступные странице (остальное — внутреннее)
PUBLIC = {"get_state", "get_task", "prepare", "read_key", "backup", "choose_dir",
          "open_dir", "open_viewer", "open_log", "set_schedule", "ensure_default_schedule",
          "restore_list", "restore_plan", "restore_apply",
          "cloud_connect", "cloud_cancel", "cloud_disconnect", "cloud_upload", "cloud_list",
          "cloud_download"}

# Прослойка: тот же window.pywebview.api, но через fetch; события — long-poll.
# Окна выбора папки и «открыть в проводнике» на сервере нет — вместо них
# запрос пути и показ пути.
SHIM = """<script>
(function(){
const call=(n,a)=>fetch('/api/'+n,{method:'POST',headers:{'Content-Type':'application/json'},
  body:JSON.stringify({args:a||[]})}).then(r=>{ if(r.status===403){ location.reload(); } return r.json(); });
const web={
  choose_dir: async()=>{ const r=await call('choose_dir',[]); if(!r.ask_path) return r;
    const p=prompt('Папка для бэкапов на этом компьютере (полный путь):', r.current||'');
    if(!p) return {changed:false}; return call('choose_dir',[p]); },
  restore_pick: async()=>{ const p=prompt('Папка бэкапа на этом компьютере (полный путь):','');
    return p ? call('restore_list',[p]) : {}; },
  cloud_open_login: async(u)=>{ window.open(u,'_blank'); return {}; },
  open_viewer: async()=>{ const r=await call('open_viewer',[]); if(r.ok) window.open(r.url,'_blank'); return r; },
  open_log: async()=>{ window.open('/log','_blank'); return {}; },
  open_dir: async()=>{ const r=await call('open_dir',[]); if(r.path) prompt('Папка бэкапов на этом компьютере:', r.path); return r; },
};
window.pywebview={api:new Proxy({},{get:(_,n)=>web[n]||((...a)=>call(n,a))})};
let last=0;
async function poll(){ for(;;){ try{
  const r=await fetch('/api/events?after='+last).then(r=>r.json());
  for(const e of r.events){ last=e.seq; if(window.onBackend) await window.onBackend(e); }
  if(r.reset) last=r.last;
 }catch(e){ await new Promise(r=>setTimeout(r,3000)); } } }
window.addEventListener('DOMContentLoaded',()=>{ poll(); window.dispatchEvent(new Event('pywebviewready')); });
})();
</script>
"""


class WebApi(Api):
    """Api окна для браузера: события в очередь, без окон ОС и окна claude.ai."""

    def __init__(self) -> None:
        super().__init__()
        self._events: list[dict] = []
        self._seq = 0
        self._cond = threading.Condition()

    def _emit(self, kind: str, **data) -> None:
        with self._cond:
            self._seq += 1
            self._events.append({"seq": self._seq, "type": kind, **data})
            del self._events[:-2000]
            self._cond.notify_all()

    def events_after(self, after: int, wait: float = EVENTS_WAIT_S) -> dict:
        deadline = time.monotonic() + wait
        with self._cond:
            while self._seq <= after:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self._cond.wait(left)
            evs = [e for e in self._events if e["seq"] > after]
            # Сервер перезапускался (номера пошли заново) — начать с текущего
            reset = after > self._seq
            return {"events": [] if reset else evs, "last": self._seq, "reset": reset}

    # Окно claude.ai в веб-версии — отдельный Google Chrome / Chromium на экране
    # этого компьютера (chrome_window). Нет Chrome или экрана — окна нет.
    @property
    def browser_possible(self) -> bool:
        from . import chrome_window
        return chrome_window.available()

    def _claude_via_browser(self) -> bool:
        return self.browser_possible and super()._claude_via_browser()

    def _open_browser_session(self, sk: str):
        from .browser_bridge import PROBE_URL, WINDOW_TITLE, BrowserSession
        from .chrome_window import ChromeWindow
        win = ChromeWindow(PROBE_URL, cfg.CONFIG_DIR / "chrome-profile", WINDOW_TITLE)
        win.hide()                    # окно покажется, только если нужна проверка
        return BrowserSession(win, sk, on_status=lambda m: self._emit("log", line=m),
                              window_name="Google Chrome (claude.ai)")

    def _adjust_prep(self, r: dict) -> None:
        on = (r or {}).get("online") or {}
        if on.get("kind") == "blocked" and self.browser_possible:
            on["error"] = ("Защита claude.ai не пускает программу напрямую. Ключ в порядке: "
                           "нажмите «Сделать бэкап» — откроется окно Google Chrome с claude.ai, "
                           "и если там появится проверка, пройдите её")
        elif on.get("kind") == "blocked":
            on["error"] = ("Защита claude.ai (Cloudflare) не пускает программу с этого компьютера. "
                           "Ключ в порядке, но чаты claude.ai сейчас не сохраняются; "
                           "Claude Code сохраняется")

    def choose_dir(self, path: str | None = None) -> dict:
        cur = cfg.get_backup_dir()
        if not path:
            return {"ask_path": True, "current": str(cur)}
        p = Path(os.path.expanduser(path.strip()))
        if not p.is_absolute():
            return {"changed": False, "error": "Нужен полный путь, например /home/user/ClaudeBackup"}
        try:
            p.mkdir(parents=True, exist_ok=True)
            probe = p / ".write-test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
        except OSError as e:
            return {"changed": False, "error": f"Нет записи в {p}: {e}"}
        if p == cur:
            return {"changed": False}
        cfg.set_backup_dir(p)
        return {"changed": True, "path": str(p), "old": str(cur)}

    def open_dir(self) -> dict:
        d = cfg.get_backup_dir()
        d.mkdir(parents=True, exist_ok=True)
        return {"path": str(d)}

    def open_viewer(self) -> dict:
        idx = cfg.get_backup_dir() / "index.html"
        return {"ok": idx.is_file(), "url": "/viewer"}

    def open_log(self) -> dict:
        return {"url": "/log"}


def load_token() -> str:
    p = cfg.CONFIG_DIR / "web_token"
    try:
        t = p.read_text(encoding="utf-8").strip()
        if len(t) >= 20:
            return t
    except OSError:
        pass
    t = secrets.token_urlsafe(24)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(t)
    return t


def page_html() -> bytes:
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    i = html.find("<script")
    html = html[:i] + SHIM + html[i:] if i >= 0 else html + SHIM
    return html.encode("utf-8")


def make_server(api: WebApi, host: str, port: int, token: str) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        server_version = "ClaudeBackup/" + __version__

        # ── доступ ──
        def _authed(self, q: dict) -> bool:
            c = SimpleCookie(self.headers.get("Cookie") or "")
            got = c[COOKIE].value if COOKIE in c else (q.get("token") or [""])[0]
            return secrets.compare_digest(got, token)

        def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, code: int = 200):
            self._send(code, json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8"),
                       "application/json; charset=utf-8")

        def _deny(self):
            self._send(403, "Нет доступа: откройте ссылку с токеном, которую напечатала "
                            "команда claude-backup-web".encode("utf-8"),
                       "text/plain; charset=utf-8")

        # ── GET ──
        def do_GET(self):  # noqa: N802
            u = urlparse(self.path)
            q = parse_qs(u.query)
            if u.path == "/" and q.get("token") and self._authed(q):
                # Токен из ссылки → куки, адрес без токена
                self._send(303, b"", "text/plain", {
                    "Location": "/",
                    "Set-Cookie": f"{COOKIE}={token}; Path=/; HttpOnly; SameSite=Strict; "
                                  "Max-Age=31536000"})
                return
            if not self._authed(q):
                return self._deny()
            if u.path == "/":
                return self._send(200, page_html(), "text/html; charset=utf-8")
            if u.path == "/api/events":
                try:
                    after = int((q.get("after") or ["0"])[0])
                except ValueError:
                    after = 0
                return self._json(api.events_after(after))
            if u.path == "/viewer":
                return self._file(cfg.get_backup_dir() / "index.html", "text/html; charset=utf-8")
            if u.path == "/log":
                return self._log()
            if u.path.startswith("/files/"):
                return self._attachment(u.path[len("/files/"):])
            self._send(404, b"not found", "text/plain")

        def _attachment(self, name: str):
            from urllib.parse import unquote
            name = unquote(name)
            files = (cfg.get_backup_dir() / "files").resolve()
            p = (files / name).resolve()
            if "/" in name or "\\" in name or p.parent != files:
                return self._send(404, b"not found", "text/plain")
            import mimetypes
            ctype = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
            return self._file(p, ctype)

        def _file(self, p: Path, ctype: str):
            if not p.is_file():
                return self._send(404, "Бэкапа ещё нет".encode("utf-8"), "text/plain; charset=utf-8")
            size = p.stat().st_size
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(size))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            with open(p, "rb") as f:
                while chunk := f.read(1 << 20):
                    self.wfile.write(chunk)

        def _log(self):
            p = log_path()
            try:
                with open(p, "rb") as f:
                    f.seek(max(0, p.stat().st_size - LOG_TAIL_BYTES))
                    data = f.read()
            except OSError:
                data = b""
            self._send(200, data, "text/plain; charset=utf-8")

        # ── POST ──
        def do_POST(self):  # noqa: N802
            u = urlparse(self.path)
            if not self._authed(parse_qs(u.query)):
                return self._deny()
            name = u.path.removeprefix("/api/")
            if not u.path.startswith("/api/") or name not in PUBLIC:
                return self._send(404, b"not found", "text/plain")
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}") if n else {}
                args = body.get("args") or []
                if not isinstance(args, list):
                    raise ValueError("args")
            except (ValueError, json.JSONDecodeError):
                return self._json({"error": "bad request"}, 400)
            try:
                res = getattr(api, name)(*args)
            except TypeError as e:
                return self._json({"error": str(e)}, 400)
            except Exception as e:
                log.error("web api %s failed", name, exc_info=True)
                return self._json({"error": str(e)}, 500)
            self._json(res if res is not None else {})

        def log_message(self, fmt, *args):
            log.debug("web: " + fmt, *args)

    srv = ThreadingHTTPServer((host, port), Handler)
    srv.daemon_threads = True
    return srv


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="claude-backup-web",
                                 description="Бэкап Claude — веб-интерфейс (Linux)")
    ap.add_argument("--host", default=os.environ.get("CDB_WEB_HOST", "127.0.0.1"),
                    help="адрес (по умолчанию 127.0.0.1 — только этот компьютер)")
    ap.add_argument("--port", type=int, default=int(os.environ.get("CDB_WEB_PORT", DEFAULT_PORT)))
    ap.add_argument("--open", action="store_true", help="открыть страницу в браузере")
    ap.add_argument("--print-url", action="store_true", help="напечатать ссылку и выйти")
    a = ap.parse_args(argv)

    token = load_token()
    shown_host = "127.0.0.1" if a.host in ("0.0.0.0", "::") else a.host
    url = f"http://{shown_host}:{a.port}/?token={token}"
    if a.print_url:
        print(url)
        return 0

    setup_logging()
    log.info("=== ClaudeDataBackup app_server v%s на %s:%d ===", __version__, a.host, a.port)
    api = WebApi()
    try:
        srv = make_server(api, a.host, a.port, token)
    except OSError as e:
        print(f"Не удалось занять {a.host}:{a.port}: {e}", file=sys.stderr)
        print(f"Если сервер уже запущен, откройте: {url}", file=sys.stderr)
        return 1
    print(f"Бэкап Claude: {url}", flush=True)
    if a.host not in ("127.0.0.1", "localhost", "::1"):
        print("Внимание: сервер доступен не только с этого компьютера. "
              "Не публикуйте ссылку — в просмотрщике все чаты.", flush=True)
    if a.open:
        import webbrowser
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
