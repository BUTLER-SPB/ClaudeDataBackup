"""Запросы к claude.ai через окно браузера (fork BUTLER-SPB, v0.6.3).

Защита claude.ai (Cloudflare) отвечает прямым запросам программы страницей
проверки «Just a moment...» (HTTP 403, cf-mitigated: challenge): Python не
похож на браузер. Поэтому при ручном бэкапе из окна запросы к API выполняет
отдельное окно браузера (WebView2 / WebKit, pywebview) — fetch() в странице
claude.ai. Если Cloudflare показывает проверку, окно всплывает и её проходит
сам пользователь; программа проверку не решает и не обходит.

Процесс бэкапа (main.py) получает ответы через локальный HTTP-мост:
127.0.0.1, случайный порт и токен в пути. ApiFetcher ходит в мост, если
задана переменная окружения CDB_BROWSER_BRIDGE (см. api_fetcher._send).

sessionKey кладётся в куки окна (document.cookie, сессионная) и удаляется при
закрытии. В журнал ключ не пишется.
"""
from __future__ import annotations

import json
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable
from urllib.parse import parse_qs, urlparse

from .log import get_logger

log = get_logger(__name__)

ORIGIN = "https://claude.ai"
# Страница, которую окно открывает: API отдаёт JSON, а при проверке Cloudflare
# показывает её прямо здесь; после прохождения адрес остаётся на claude.ai
PROBE_URL = ORIGIN + "/api/organizations"
WINDOW_TITLE = "claude.ai — проверка"
READY_TIMEOUT_S = 600        # сколько ждать, пока пользователь пройдёт проверку
FETCH_TIMEOUT_S = 180        # один запрос API из окна
SHOW_AFTER_S = 3.0           # проверка без участия человека часто проходит сама

# Состояние страницы: адрес, загружена ли, страница ли это проверки Cloudflare
_STATE_JS = """(function(){try{
var h=document.documentElement?document.documentElement.innerHTML.slice(0,20000):'';
var ch=(typeof window._cf_chl_opt!=='undefined')||h.indexOf('/cdn-cgi/challenge-platform/')>=0
 ||location.pathname.indexOf('/cdn-cgi/')===0;
return JSON.stringify({host:location.host,ready:document.readyState,challenge:ch});
}catch(e){return null;}})()"""

# Файлы (PDF, картинки) — binary: тело приходит в base64 (поле base64: true)
_FETCH_JS = """(function(){window.__cdb=window.__cdb||{};var id=%d,bin=%s;window.__cdb[id]=null;
function b64(buf){var b=new Uint8Array(buf),s='',c=0x8000;
 for(var i=0;i<b.length;i+=c){s+=String.fromCharCode.apply(null,b.subarray(i,i+c));}return btoa(s);}
fetch(%s,{credentials:'include',headers:{'Accept':bin?'*/*':'application/json'}})
.then(function(r){var ct=r.headers.get('content-type')||'',cf=r.headers.get('cf-mitigated')||'';
 var ok=bin&&r.status===200;
 return (ok?r.arrayBuffer().then(b64):r.text()).then(function(t){window.__cdb[id]={status:r.status,
 content_type:ct,cf_mitigated:cf,body:t,base64:ok};});})
.catch(function(e){window.__cdb[id]={status:0,content_type:'',cf_mitigated:'',body:String(e)};});
return 1;})()"""

_POLL_JS = """(function(){var v=window.__cdb&&window.__cdb[%d];
if(v){delete window.__cdb[%d];return JSON.stringify(v);}return null;})()"""


# Сама страница — JSON API; до подстановки ключа это «Invalid authorization», и окно
# выглядело сломанным. Вместо неё — пояснение.
_NOTICE_JS = """(function(){if(window.__cdbNotice||!document.body)return 1;window.__cdbNotice=1;
document.title='Бэкап Claude: не закрывайте';var b=document.body;b.textContent='';
b.style.cssText='margin:0;padding:48px 32px;font:16px/1.5 system-ui,sans-serif;background:#F4F5F7;color:#14161A';
[['h2','Скачиваю чаты claude.ai'],['p','Это окно нужно программе «Бэкап Claude». Не закрывайте его, можно свернуть: '
+'оно закроется само, когда чаты будут сохранены.']].forEach(function(x){
var e=document.createElement(x[0]);e.textContent=x[1];b.appendChild(e);});return 1;})()"""
CLOSED_TEXT = "окно claude.ai закрыли до конца бэкапа — сделайте бэкап ещё раз и не закрывайте его"


def _err(text: str) -> dict:
    return {"status": 0, "content_type": "", "cf_mitigated": "", "body": text}


def is_challenge(res: dict) -> bool:
    """Ответ API — страница проверки Cloudflare (а не ответ claude.ai)."""
    if res.get("cf_mitigated"):
        return True
    return res.get("status") == 403 and "json" not in (res.get("content_type") or "").lower()


class BrowserSession:
    """Окно браузера на claude.ai, через которое идут запросы к API.

    window — окно pywebview (или подделка в тестах) с методами evaluate_js,
    load_url, show, hide, destroy.
    """

    def __init__(self, window, session_key: str,
                 on_status: Callable[[str], None] | None = None,
                 sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic,
                 window_name: str = f"«{WINDOW_TITLE}»"):
        self.window = window
        self.window_name = window_name
        self._sk = session_key
        self._on_status = on_status or (lambda m: None)
        self._sleep = sleep
        self._clock = clock
        self._lock = threading.Lock()
        self._ready = False
        self._shown = False
        self._seq = 0

    # ── окно ────────────────────────────────────────────────
    @classmethod
    def open(cls, webview_mod, session_key: str,
             on_status: Callable[[str], None] | None = None) -> "BrowserSession":
        """Открыть скрытое окно claude.ai (pywebview уже запущен)."""
        win = webview_mod.create_window(WINDOW_TITLE, url=PROBE_URL, width=520, height=700,
                                        hidden=True)
        return cls(win, session_key, on_status)

    def _closed(self) -> bool:
        """Пользователь закрыл окно (Chrome или pywebview)."""
        try:
            if getattr(self.window, "closed", False) is True:
                return True
            ev = getattr(getattr(self.window, "events", None), "closed", None)
            return bool(ev is not None and ev.is_set() is True)
        except Exception:
            return False

    def _js(self, script: str):
        if self._closed():
            return None
        try:
            return self.window.evaluate_js(script)
        except Exception:
            log.debug("browser: evaluate_js failed", exc_info=True)
            return None

    def _state(self) -> dict | None:
        raw = self._js(_STATE_JS)
        try:
            return json.loads(raw) if isinstance(raw, str) else None
        except ValueError:
            return None

    def _show(self) -> None:
        if self._shown:
            return
        self._shown = True
        self._on_status("claude.ai просит проверку, что вы не робот. Пройдите её в окне "
                        f"{self.window_name} — бэкап продолжится сам")
        log.info("browser: проверка Cloudflare — окно показано пользователю")
        for action in ("show", "restore"):
            try:
                getattr(self.window, action)()
            except Exception:
                pass
        try:
            self.window.on_top = True
        except Exception:
            pass

    def _hide(self) -> None:
        if not self._shown:
            return
        self._shown = False
        try:
            self.window.on_top = False
        except Exception:
            pass
        try:
            self.window.hide()
        except Exception:
            pass
        self._on_status("Проверка claude.ai пройдена, продолжаю бэкап")

    def _inject_key(self) -> None:
        # Сессионная куки (без max-age): в профиле окна не остаётся надолго
        self._js("document.cookie=" + json.dumps(f"sessionKey={self._sk}; path=/; secure; samesite=lax")
                 + ";1")

    def close(self) -> None:
        self._js("document.cookie='sessionKey=; path=/; max-age=0';1")
        try:
            self.window.destroy()
        except Exception:
            log.debug("browser: destroy failed", exc_info=True)

    # ── запросы ─────────────────────────────────────────────
    def _fetch_raw(self, path: str, timeout: float = FETCH_TIMEOUT_S,
                   binary: bool = False) -> dict:
        if self._closed():
            return _err(CLOSED_TEXT)
        self._seq += 1
        rid = self._seq
        if self._js(_FETCH_JS % (rid, "true" if binary else "false", json.dumps(path))) is None:
            return _err("окно claude.ai не выполнило запрос")
        deadline = self._clock() + timeout
        while self._clock() < deadline:
            raw = self._js(_POLL_JS % (rid, rid))
            if isinstance(raw, str):
                try:
                    return json.loads(raw)
                except ValueError:
                    return _err("окно claude.ai вернуло неверный ответ")
            if self._closed():
                return _err(CLOSED_TEXT)
            self._sleep(0.1)
        return _err(f"окно claude.ai не получило ответ за {int(timeout)} с")

    def ensure_ready(self, timeout: float = READY_TIMEOUT_S) -> dict | None:
        """Дождаться, пока окно на claude.ai пройдёт проверку и API ответит.

        None — готово; иначе ответ, на котором остановились (ключ не принят,
        нет связи, пользователь не прошёл проверку за timeout).
        """
        deadline = self._clock() + timeout
        challenge_since: float | None = None
        failures = 0
        while self._clock() < deadline:
            if self._closed():
                return _err(CLOSED_TEXT)
            st = self._state()
            if st and st.get("challenge"):
                challenge_since = challenge_since or self._clock()
                if self._clock() - challenge_since >= SHOW_AFTER_S:
                    self._show()
            elif st and st.get("host") == "claude.ai" and st.get("ready") == "complete":
                challenge_since = None
                self._js(_NOTICE_JS)
                self._inject_key()
                res = self._fetch_raw(PROBE_URL[len(ORIGIN):], 60)
                if res.get("status") == 200:
                    self._ready = True
                    self._hide()
                    return None
                if is_challenge(res):
                    # Проверку показывает только загрузка страницы, не fetch
                    log.info("browser: API под проверкой — открываю страницу проверки")
                    try:
                        self.window.load_url(PROBE_URL)
                    except Exception:
                        log.debug("browser: load_url failed", exc_info=True)
                    self._sleep(2)
                    continue
                if res.get("status"):
                    return res           # ответ claude.ai (401/403 JSON и т.п.)
                failures += 1            # нет связи или страница как раз перезагружалась
                if failures >= 3:
                    return res
            self._sleep(1)
        log.warning("browser: проверка claude.ai не пройдена за %d с", int(timeout))
        return _err(f"проверка claude.ai в окне {self.window_name} не пройдена за {int(timeout)} с")

    def fetch(self, path: str, binary: bool = False) -> dict:
        """GET path (начинается с /api/) из окна claude.ai: {status, content_type,
        cf_mitigated, body[, base64]}. binary — файл (тело в base64).
        Если проверка Cloudflare появилась снова — ждёт её."""
        with self._lock:
            if not self._ready:
                err = self.ensure_ready()
                if err is not None:
                    return err
            res = self._fetch_raw(path, binary=binary)
            if is_challenge(res):
                self._ready = False
                err = self.ensure_ready()
                if err is not None:
                    return err
                res = self._fetch_raw(path, binary=binary)
            return res


class BridgeServer:
    """Локальный HTTP-мост для процесса бэкапа: GET /<token>/fetch?path=/api/...[&binary=1]"""

    def __init__(self, fetch: Callable[..., dict]):
        self._fetch = fetch
        self.token = secrets.token_urlsafe(24)
        bridge = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                u = urlparse(self.path)
                q = parse_qs(u.query)
                path = (q.get("path") or [""])[0]
                binary = (q.get("binary") or [""])[0] == "1"
                if u.path != f"/{bridge.token}/fetch" or not path.startswith("/api/"):
                    self.send_error(403)
                    return
                try:
                    res = bridge._fetch(path, binary=binary)
                except Exception as e:
                    log.error("bridge: fetch failed", exc_info=True)
                    res = _err(f"{type(e).__name__}: {e}")
                data = json.dumps(res, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, fmt, *args):  # тише: без строки на каждый запрос
                log.debug("bridge: " + fmt, *args)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}/{self.token}"

    def start(self) -> "BridgeServer":
        self._thread.start()
        return self

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
