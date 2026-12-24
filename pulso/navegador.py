"""Modo navegador honesto para páginas que necesitan JavaScript.

No es stealth, no resuelve CAPTCHAs, no rota IPs y no inicia sesión. Se identifica con el mismo
User-Agent de isdown, bloquea destinos no públicos y, si aparece un reto, lo clasifica como
restricción. Playwright es una dependencia opcional: si no está instalado, se usa la medición HTTP
normal y se anota que el navegador no estaba disponible.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

from . import checker
from .config import get_settings

# Un navegador consume mucha memoria: no se lanzan más de dos a la vez en una sonda.
_SEM = threading.Semaphore(2)


def disponible() -> bool:
    try:
        import playwright.sync_api  # noqa: F401
        return True
    except Exception:  # noqa: BLE001
        return False


@dataclass
class Pagina:
    status: int
    final_url: str
    headers: dict
    body: str
    title: str


def evaluar(pagina: Pagina, contenido: dict | None = None, inicio: float | None = None) -> checker.Result:
    """Clasifica una página ya renderizada. Función pura, fácil de probar sin navegador."""
    res = checker.Result()
    res.final_host = (urlsplit(pagina.final_url).hostname or "").rstrip(".")
    res.status_code = pagina.status
    res.latency_ms = int((time.perf_counter() - inicio) * 1000) if inicio else None
    if str(pagina.headers.get("cf-mitigated", "")).lower() == "challenge":
        res.kind = "bloqueado"
        res.detail = f"HTTP {pagina.status}: reto de Cloudflare (cf-mitigated)"
        return res
    cuerpo = pagina.body.encode("utf-8", "replace")
    if checker.es_anti_robots(cuerpo):
        res.kind = "bloqueado"
        res.detail = f"HTTP {pagina.status}: página anti-robots"
        return res
    res.kind = checker._classify_status(pagina.status)
    if res.kind == "ok":
        checker.revisar_contenido(res, cuerpo, contenido)
        if res.kind in ("contenido", "mantenimiento"):
            return res
    res.detail = f"HTTP {pagina.status}" + (f": {pagina.title}" if pagina.title else "")
    return res


def _error(exc: Exception, timeout_ms: int) -> checker.Result:
    msg = str(exc).lower()
    res = checker.Result()
    if "timeout" in msg or "exceeded" in msg:
        res.kind, res.detail = "timeout", f"sin respuesta en {timeout_ms // 1000} s (navegador)"
    elif "cert" in msg or "ssl" in msg or "tls" in msg:
        res.kind, res.detail = "tls", "error de certificado/TLS (navegador)"
    elif "name_not_resolved" in msg or "dns" in msg:
        res.kind, res.detail = "dns", "el nombre no resuelve (DNS)"
    elif "connection" in msg or "refused" in msg or "unreachable" in msg:
        res.kind, res.detail = "conexion", "conexión rechazada o red inalcanzable"
    else:
        res.kind, res.detail = "otro", f"navegador: {type(exc).__name__}"[:200]
    return res


def revisar(url: str, timeout: float = 15.0, user_agent: str = "isdownMonitor/1.0",
            contenido: dict | None = None, hosts: list[str] | None = None) -> checker.Result:
    """Abre la URL en Chromium, espera el DOM y clasifica la página final."""
    with _SEM:
        return _revisar(url, timeout, user_agent, contenido, hosts)


def _revisar(url: str, timeout: float, user_agent: str,
             contenido: dict | None, hosts: list[str] | None) -> checker.Result:
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import TimeoutError as PlaywrightTimeout
    from playwright.sync_api import sync_playwright

    inicio = time.perf_counter()
    timeout_ms = int(timeout * 1000)
    permitidos = {h.lower().rstrip(".") for h in (hosts or [])}
    try:
        with sync_playwright() as p:
            canal = get_settings().navegador_canal.strip() or None
            browser = p.chromium.launch(headless=True, channel=canal) if canal else p.chromium.launch(headless=True)
            context = browser.new_context(user_agent=user_agent, locale="es-CL", ignore_https_errors=False,
                                          accept_downloads=False, service_workers="block")
            page = context.new_page()
            page.set_default_timeout(timeout_ms)

            def permitir(route):
                try:
                    u = urlsplit(route.request.url)
                    if u.scheme not in ("http", "https") or not u.hostname:
                        route.abort()
                        return
                    h = u.hostname.lower().rstrip(".")
                    if permitidos and not any(h == x or h.endswith("." + x) for x in permitidos):
                        route.abort()
                        return
                    # El documento y sus recursos deben resolver a IP públicas (evita SSRF).
                    checker.resolve_public(h)
                    route.continue_()
                except Exception:  # noqa: BLE001
                    route.abort()

            context.route("**/*", permitir)
            respuesta = page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            # Deja pintar el contenido inicial y seguir un meta refresh normal (el TC tarda ~3 s).
            page.wait_for_timeout(get_settings().navegador_espera_ms)
            if respuesta is None:
                res = checker.Result(kind="otro", detail="el navegador no recibió respuesta")
                res.latency_ms = int((time.perf_counter() - inicio) * 1000)
                browser.close()
                return res
            final = page.url
            host_final = (urlsplit(final).hostname or "").lower().rstrip(".")
            if permitidos and not any(host_final == x or host_final.endswith("." + x) for x in permitidos):
                res = checker.Result(kind="bloqueado", status_code=respuesta.status,
                                     detail=f"redirige fuera del dominio autorizado: {host_final}")
                res.latency_ms = int((time.perf_counter() - inicio) * 1000)
                browser.close()
                return res
            cuerpo, titulo = "", ""
            for intento in range(3):
                try:
                    cuerpo, titulo = page.content(), page.title()
                    break
                except PlaywrightError:
                    # La página todavía está navegando (habitual tras un meta refresh).
                    page.wait_for_timeout(1000)
            if not cuerpo:
                res = checker.Result(kind="otro", detail="la página no terminó de navegar")
                res.latency_ms = int((time.perf_counter() - inicio) * 1000)
                browser.close()
                return res
            pagina = Pagina(status=respuesta.status, final_url=final,
                            headers={k.lower(): v for k, v in respuesta.all_headers().items()},
                            body=cuerpo, title=titulo)
            browser.close()
            return evaluar(pagina, contenido, inicio)
    except PlaywrightTimeout:
        return _error(Exception("timeout"), timeout_ms)
    except PlaywrightError as exc:
        return _error(exc, timeout_ms)
    except Exception as exc:  # noqa: BLE001
        return _error(exc, timeout_ms)
