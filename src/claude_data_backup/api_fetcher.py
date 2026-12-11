"""Mode A —— 在线 API 全量抓取。

用 sessionKey 直接调 claude.ai 的私有 API。端点和响应结构见 docs/data-formats.md。

Fork changes (BUTLER-SPB):
- list_conversations: пагинация limit/offset с дедупликацией (безопасно, даже если
  сервер игнорирует параметры и всегда отдаёт полный список).
- stream_all: копия из save_dir переиспользуется только если её updated_at совпадает
  с удалённым — иначе обновлённые чаты навсегда «замерзали» в инкрементальном режиме.
- list_organizations_for_backup: все организации с capability "chat", а не только orgs[0].
- get_project / list_project_docs: бэкап знаний проектов (инструкции + документы).
- ApiError.kind: почему claude.ai не ответил данными (ключ отклонён, нет связи,
  отказ защиты или региона, не-JSON ответ). Раньше любой сбой проверки ключа
  показывался как «sessionKey invalid», а окно предлагало перечитать ключ.
"""
from __future__ import annotations
import json
import os
import time
from pathlib import Path
from typing import Callable, Iterator

import requests

from . import paths
from .i18n import t as _
from .log import get_logger

log = get_logger(__name__)

API_BASE = "https://claude.ai/api"
CONVERSATIONS_PAGE_SIZE = 200
CONVERSATIONS_MAX_PAGES = 500  # предохранитель от бесконечного цикла (100k чатов)
# Мост к окну браузера (browser_bridge): окно бэкапа задаёт его процессу бэкапа,
# когда защита claude.ai не пускает прямые запросы. Ждём долго: пользователь
# может проходить проверку Cloudflare в этом окне.
BRIDGE_ENV = "CDB_BROWSER_BRIDGE"
BRIDGE_TIMEOUT_S = 900


class ApiError(Exception):
    """Ошибка claude.ai API.

    kind — что случилось, для окна и истории:
      auth          ключ не принят (401, или 403 с JSON-ошибкой авторизации)
      blocked       отказ защиты claude.ai (403 со страницей проверки, cf-mitigated)
      region        claude.ai не пускает из этой страны
      network       нет связи: DNS, соединение сброшено, таймаут, TLS
      bad_response  200, но вместо JSON страница (защита, прокси, портал Wi-Fi)
      no_org        ключ принят, но организаций нет
      http          прочее: 429/5xx после повторов, неожиданный код
    """

    def __init__(self, message: str, kind: str = "http", status: int | None = None):
        super().__init__(message)
        self.kind = kind
        self.status = status


_REGION_HINTS = ("unsupported_country", "unsupported country", "not available in your",
                 "unavailable in your", "your region", "your country")


def _body_snippet(resp, limit: int = 300) -> str:
    """Начало тела ответа одной строкой — для журнала (ответ-ошибка, без ключа)."""
    try:
        text = resp.text or ""
    except Exception:
        return ""
    return " ".join(text.split())[:limit]


def classify_denied(resp) -> str:
    """Тип отказа для ответа 401/403: auth, blocked или region."""
    body = _body_snippet(resp, 2000).lower()
    if any(h in body for h in _REGION_HINTS):
        return "region"
    if resp.headers.get("cf-mitigated"):
        return "blocked"
    if resp.status_code == 401:
        return "auth"
    ctype = (resp.headers.get("content-type") or "").lower()
    # Ответ API об ошибке авторизации — JSON; HTML-страница — это защита/прокси
    return "auth" if "json" in ctype else "blocked"


def _denied_message(kind: str, code: int) -> str:
    if kind == "region":
        return _("api.err_region", code=code)
    if kind == "blocked":
        return _("api.err_blocked", code=code)
    return _("api.auth_fail", code=code)


class _BridgeResponse:
    """Ответ claude.ai, полученный окном браузера через мост (как requests.Response)."""

    def __init__(self, d: dict):
        import base64
        self.status_code = int(d.get("status") or 0)
        self.headers = requests.structures.CaseInsensitiveDict(
            {k: v for k, v in (("content-type", d.get("content_type")),
                               ("cf-mitigated", d.get("cf_mitigated"))) if v})
        body = d.get("body") or ""
        if d.get("base64"):
            self.content = base64.b64decode(body)
            self.text = ""
        else:
            self.text = body
            self.content = body.encode("utf-8")

    def json(self):
        return json.loads(self.text)


def bridge_url() -> str | None:
    """Адрес моста к окну браузера, если окно бэкапа его задало."""
    return os.environ.get(BRIDGE_ENV) or None


def bridge_session() -> requests.Session:
    s = requests.Session()
    s.trust_env = False          # мост на 127.0.0.1 — без системного прокси
    return s


def bridge_get(sess: requests.Session, bridge: str, path: str,
               binary: bool = False) -> _BridgeResponse:
    """GET path (/api/...) через окно браузера. Нет ответа окна — ConnectionError."""
    params = {"path": path}
    if binary:
        params["binary"] = "1"
    r = sess.get(f"{bridge}/fetch", params=params, timeout=BRIDGE_TIMEOUT_S)
    r.raise_for_status()
    d = r.json()
    if not d.get("status"):
        raise requests.exceptions.ConnectionError(d.get("body") or "окно claude.ai не ответило")
    return _BridgeResponse(d)


def _short_exc(e: BaseException) -> str:
    return f"{type(e).__name__}: {' '.join(str(e).split())[:200]}"


class ApiFetcher:
    """单线程 claude.ai API 客户端，中断可恢复。"""

    def __init__(self, session_key: str, sleep_between: float = 0.5):
        self.session_key = session_key
        self.sleep_between = sleep_between
        self.sess = requests.Session()
        # 自动检测并应用系统代理
        proxy = paths.detect_system_proxy()
        self.proxy_desc = "нет"
        if proxy:
            self.sess.proxies.update(proxy)
            self.proxy_desc = proxy.get("https") or proxy.get("http") or str(proxy)
            log.info("Mode A: используется системный прокси %s", proxy)
        self.bridge = bridge_url()
        if self.bridge:
            self._bridge_sess = bridge_session()
            self.proxy_desc = "окно браузера claude.ai"
            log.info("Mode A: запросы идут через окно браузера claude.ai")
        self.sess.headers.update({
            "User-Agent": paths.get_user_agent(),
            "Accept": "application/json",
            "Accept-Language": "en-US,en;q=0.9",
            "Cookie": f"sessionKey={session_key}",
            "Referer": "https://claude.ai/chats",
        })

    # ---------- 内部 ----------

    def _send(self, path: str, url: str):
        """Один GET: напрямую или через окно браузера (мост)."""
        if not getattr(self, "bridge", None):
            return self.sess.get(url, timeout=30)
        return bridge_get(self._bridge_sess, self.bridge, f"/api{path}")

    def _get(self, path: str, retries: int = 3) -> dict | list:
        url = f"{API_BASE}{path}"
        backoff = 2.0
        retried_403 = False
        last_status: int | None = None
        for attempt in range(retries):
            try:
                resp = self._send(path, url)
            except requests.exceptions.RequestException as e:
                log.warning("Нет связи с claude.ai (%s, попытка %d/%d, прокси: %s): %s",
                            path, attempt + 1, retries, getattr(self, "proxy_desc", "?"), _short_exc(e))
                if attempt == retries - 1:
                    raise ApiError(_("api.err_network", error=_short_exc(e)),
                                   kind="network") from e
                time.sleep(min(backoff, 30))
                backoff *= 2
                continue
            last_status = resp.status_code
            if resp.status_code == 429:
                time.sleep(min(backoff, 30))
                backoff *= 2
                continue
            if resp.status_code in (401, 403):
                kind = classify_denied(resp)
                log.warning("HTTP %d на %s: %s (cf-mitigated=%s, content-type=%s) тело: %s",
                            resp.status_code, path, kind, resp.headers.get("cf-mitigated"),
                            resp.headers.get("content-type"), _body_snippet(resp))
                if resp.status_code == 403 and not retried_403:
                    # Бывает временный 403 от защиты claude.ai при частых запросах
                    # (видели: 200 и сразу за ним 403 на тот же URL) — одна пауза и повтор
                    retried_403 = True
                    log.warning("403 на %s — повтор через 5 с", path)
                    time.sleep(5)
                    continue
                raise ApiError(_denied_message(kind, resp.status_code),
                               kind=kind, status=resp.status_code)
            if resp.status_code >= 500:
                time.sleep(min(backoff, 30))
                backoff *= 2
                continue
            if resp.status_code >= 400:
                log.warning("HTTP %d на %s, тело: %s", resp.status_code, path, _body_snippet(resp))
                raise ApiError(_("api.request_fail", url=url, error=f"HTTP {resp.status_code}"),
                               kind="http", status=resp.status_code)
            try:
                return resp.json()
            except ValueError:
                ctype = resp.headers.get("content-type") or "?"
                log.warning("Не JSON на %s: HTTP %d, content-type=%s, тело: %s",
                            path, resp.status_code, ctype, _body_snippet(resp))
                raise ApiError(_("api.err_bad_response", code=resp.status_code, ctype=ctype),
                               kind="bad_response", status=resp.status_code)
        log.warning("claude.ai не ответил на %s после %d попыток (последний код %s)",
                    path, retries, last_status)
        raise ApiError(_("api.max_retries", url=url), kind="http", status=last_status)

    # ---------- 公共 API ----------

    def probe(self) -> bool:
        """快速判断 sessionKey 是否有效。Список организаций запоминается —
        list_organizations() не делает повторный запрос.
        Почему проверка не прошла — в self.probe_error (ApiError с kind)."""
        self.probe_error = None
        try:
            r = self._get("/organizations", retries=2)
        except ApiError as e:
            self.probe_error = e
            return False
        if isinstance(r, list) and r:
            self._orgs_cache = r
            return True
        self.probe_error = ApiError(_("api.err_no_org"), kind="no_org")
        return False

    def list_organizations(self) -> list[dict]:
        cached = getattr(self, "_orgs_cache", None)
        if cached is not None:
            return cached
        r = self._get("/organizations")
        self._orgs_cache = r if isinstance(r, list) else []
        return self._orgs_cache

    def list_organizations_for_backup(self) -> list[dict]:
        """Все организации, в которых есть чаты.

        Организации без capability "chat" (например, чисто API/Console) пропускаются.
        Если поле capabilities отсутствует — организация берётся (лучше лишний запрос,
        чем потерянные чаты).
        """
        result = []
        for org in self.list_organizations():
            if not org.get("uuid"):
                continue
            caps = org.get("capabilities")
            if isinstance(caps, list) and caps and "chat" not in caps:
                log.info("Пропуск организации %s (%s): нет capability chat",
                         org.get("uuid", "")[:8], org.get("name", ""))
                continue
            result.append(org)
        return result

    def list_conversations(self, org_uuid: str) -> list[dict]:
        """只有 metadata（uuid / name / created_at / updated_at / project_uuid / ...），不含消息内容。

        Пагинация limit/offset. Если сервер параметры игнорирует и отдаёт весь список,
        вторая страница не принесёт новых uuid — цикл остановится.
        """
        seen: set[str] = set()
        out: list[dict] = []
        offset = 0
        base = f"/organizations/{org_uuid}/chat_conversations"
        for page_no in range(CONVERSATIONS_MAX_PAGES):
            try:
                r = self._get(f"{base}?limit={CONVERSATIONS_PAGE_SIZE}&offset={offset}")
            except ApiError:
                if page_no != 0:
                    raise
                # Сервер не принял limit/offset — старое поведение: весь список разом
                log.info("Пагинация не поддержана, запрашиваю полный список")
                r = self._get(base)
                page = r if isinstance(r, list) else []
                return [i for i in page if isinstance(i, dict) and i.get("uuid")]
            page = r if isinstance(r, list) else []
            new_items = 0
            for item in page:
                uuid = item.get("uuid") if isinstance(item, dict) else None
                if not uuid or uuid in seen:
                    continue
                seen.add(uuid)
                out.append(item)
                new_items += 1
            if len(page) < CONVERSATIONS_PAGE_SIZE or new_items == 0:
                break
            offset += len(page)
        log.info("Org %s: %d чатов в списке", org_uuid[:8], len(out))
        return out

    def list_projects(self, org_uuid: str) -> list[dict]:
        # 先尝试 projects_v2；不支持的账号用 projects
        try:
            r = self._get(f"/organizations/{org_uuid}/projects_v2")
            if isinstance(r, list):
                return r
            if isinstance(r, dict) and "projects" in r:
                return r["projects"]
        except ApiError:
            pass
        try:
            r = self._get(f"/organizations/{org_uuid}/projects")
            return r if isinstance(r, list) else []
        except ApiError:
            return []

    def get_project(self, org_uuid: str, project_uuid: str) -> dict:
        """Полные метаданные проекта (включая prompt_template — инструкции проекта)."""
        r = self._get(f"/organizations/{org_uuid}/projects/{project_uuid}", retries=2)
        return r if isinstance(r, dict) else {}

    def list_project_docs(self, org_uuid: str, project_uuid: str) -> list[dict]:
        """Документы знаний проекта (file_name + content)."""
        r = self._get(f"/organizations/{org_uuid}/projects/{project_uuid}/docs", retries=2)
        if isinstance(r, list):
            return r
        if isinstance(r, dict) and isinstance(r.get("docs"), list):
            return r["docs"]
        return []

    def fetch_conversation(self, org_uuid: str, conv_uuid: str) -> dict:
        """完整对话（含消息树）。"""
        path = (
            f"/organizations/{org_uuid}/chat_conversations/{conv_uuid}"
            "?tree=True&rendering_mode=messages&render_all_tools=true&consistency=eventual"
        )
        r = self._get(path)
        if not isinstance(r, dict):
            raise ApiError(_("api.fetch_error", type=type(r)))
        return r

    # ---------- 流式抓取全量 ----------

    def stream_all(self, org_uuid: str,
                   save_dir: Path | None = None,
                   progress: Callable[[int, int, str], None] | None = None,
                   skip_map: dict[str, str] | None = None) -> Iterator[dict]:
        """一次性抓全量对话。支持中断恢复和增量跳过。

        参数：
            save_dir: 中断恢复目录。已存在的 uuid 只有在磁盘副本的 updated_at
                      与远端一致时才从磁盘读取，否则重新抓取。
            skip_map: 增量备份用，{uuid: updated_at}。UUID 在 map 中且 updated_at
                      未变的对话会被跳过（不 yield 也不发 API 请求）。

        yield 每一条完整 conversation dict。
        """
        convs_meta = self.list_conversations(org_uuid)
        total = len(convs_meta)

        if save_dir:
            save_dir.mkdir(parents=True, exist_ok=True)

        for idx, meta in enumerate(convs_meta):
            uuid = meta.get("uuid")
            if not uuid:
                continue
            remote_updated = meta.get("updated_at", "")
            if progress:
                progress(idx, total, meta.get("name") or _("renderer.unnamed"))

            # 增量跳过：已备份且未更新的对话直接跳过
            if skip_map and uuid in skip_map and skip_map[uuid] == remote_updated:
                continue

            # Resume: берём копию с диска только если она актуальна
            if save_dir:
                cached = self._load_fresh_copy(save_dir / f"{uuid}.json", remote_updated)
                if cached is not None:
                    yield cached
                    continue

            try:
                conv = self.fetch_conversation(org_uuid, uuid)
                if save_dir:
                    tmp = save_dir / f"{uuid}.json.tmp"
                    tmp.write_text(json.dumps(conv, ensure_ascii=False, indent=2),
                                   encoding="utf-8")
                    tmp.replace(save_dir / f"{uuid}.json")
                yield conv
            except ApiError as e:
                log.warning("Mode A: не удалось скачать %s: %s", uuid, e)
                if save_dir:
                    failed_path = save_dir / "_failed.jsonl"
                    with open(failed_path, "a", encoding="utf-8") as f:
                        f.write(json.dumps({"uuid": uuid, "org": org_uuid, "error": str(e)},
                                           ensure_ascii=False) + "\n")
                continue
            time.sleep(self.sleep_between)

        if progress:
            progress(total, total, "done")

    @staticmethod
    def _load_fresh_copy(path: Path, remote_updated: str) -> dict | None:
        """Вернуть сохранённый JSON, если его updated_at == remote_updated."""
        if not path.is_file():
            return None
        try:
            conv = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(conv, dict):
            return None
        if remote_updated and conv.get("updated_at", "") != remote_updated:
            return None
        return conv


if __name__ == "__main__":
    from .cookies import get_session_key
    sk = get_session_key()
    if not sk:
        print(_("api.no_key"))
        raise SystemExit(1)
    f = ApiFetcher(sk)
    if not f.probe():
        print(_("api.invalid_key"))
        raise SystemExit(1)
    orgs = f.list_organizations_for_backup()
    print(f"organizations: {len(orgs)}")
    for o in orgs:
        convs = f.list_conversations(o["uuid"])
        print(f"  {o.get('name', '')} ({o['uuid'][:8]}): {len(convs)} conversations")
