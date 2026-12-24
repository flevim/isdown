"""Sonda: revisa los servicios del catálogo desde una región y envía los resultados al servidor
central. Se instala una por región (un VPS barato en cada país).

    PULSO_CHECKER_REGION=santiago PULSO_CENTRAL_URL=https://pulso.example \\
    PULSO_CHECKER_TOKEN=... python -m pulso.checker

Reglas de cortesía y seguridad:
* Una petición HEAD (o GET de máx. 32 KB si HEAD no se acepta) por servicio y minuto.
* User-Agent identificado, sin cookies, sin JavaScript, sin proxies del entorno.
* Solo https/http en puertos 80/443; rechaza nombres que resuelven a IP no públicas (SSRF) y se
  conecta a la IP ya validada (evita DNS rebinding). Redirecciones manuales, máx. 5.
"""
from __future__ import annotations

import hmac
import json
import ipaddress
import logging
import socket
import ssl
import html
import re
import time
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit

import httpx

from .config import get_settings

log = logging.getLogger("pulso.sonda")

FAIL_KINDS = {"dns", "timeout", "conexion", "tls", "http_5xx", "contenido", "otro"}
MAX_BODY = 32 * 1024
# Redirección escondida en el HTML (<meta http-equiv="refresh" content="0; url=...">): algunos sitios
# públicos responden 200 con una página de paso que manda al sitio real (tcchile.cl → www1...).
META_BYTES = 8 * 1024
META_RE = re.compile(rb"""<meta[^>]+http-equiv\s*=\s*["']?refresh["']?[^>]*>|<meta[^>]+content\s*=\s*["'][^"']*url\s*=[^>]*http-equiv\s*=\s*["']?refresh[^>]*>""", re.I)
META_URL_RE = re.compile(rb"""content\s*=\s*["']?\s*(\d+)\s*[;,]\s*url\s*=\s*['"]?\s*([^"'>\s]+)""", re.I)
NOSCRIPT_RE = re.compile(rb"<noscript\b.*?(?:</noscript\s*>|\Z)", re.I | re.S)
# Páginas de error que en realidad son frenos a robots: el sitio responde, pero no a sondas. Se tratan
# como "bloqueado" (igual que un 403/429), no como caída. Ej.: Prime Video responde 503 con la página
# genérica de Amazon a los robots y 200 a los navegadores en el mismo segundo.
ANTI_ROBOTS = [
    re.compile(rb"images-amazon\.com/images/G/\d+/website/errors/503", re.I),
    re.compile(rb"to discuss automated access to amazon data", re.I),
    re.compile(rb"Request unsuccessful\. Incapsula incident", re.I),
    re.compile(rb"Pardon Our Interruption", re.I),
    re.compile(rb"(cf-chl-|challenge-platform|Just a moment\.\.\.</title>)", re.I),
    re.compile(rb"(captcha-delivery\.com|geo\.captcha|px-captcha|_Incapsula_Resource)", re.I),
]


def es_anti_robots(body: bytes) -> bool:
    return any(p.search(body[:MAX_BODY]) for p in ANTI_ROBOTS)


SIN_META_TTL = 3600  # una página revisada sin meta refresh no se vuelve a leer en 1 h
_sin_meta: dict[str, float] = {}


def meta_refresh(body: bytes) -> str | None:
    """Destino de un <meta http-equiv="refresh"> inmediato (≤ 5 s), o None.

    Ignora los que están dentro de <noscript>: son para navegadores sin JavaScript (Mercado Pago,
    Facebook, Google, X los usan) y un navegador normal no los sigue."""
    body = NOSCRIPT_RE.sub(b"", body[:META_BYTES])
    for tag in META_RE.finditer(body):
        m = META_URL_RE.search(tag.group(0))
        if m and int(m.group(1)) <= 5:
            return html.unescape(m.group(2).decode("utf-8", "replace")).strip()
    return None

# Cabeceras que delatan el CDN o la plataforma.
CDN_HEADERS = [
    ("cf-ray", None, "cloudflare"),
    ("x-amz-cf-id", None, "aws"),
    ("x-amz-cf-pop", None, "aws"),
    ("x-vercel-id", None, "vercel"),
    ("x-nf-request-id", None, "netlify"),
    ("x-akamai-transformed", None, "akamai"),
    ("akamai-grn", None, "akamai"),
    ("x-fastly-request-id", None, "fastly"),
    ("x-served-by", "cache-", "fastly"),
    ("server", "cloudflare", "cloudflare"),
    ("server", "akamaighost", "akamai"),
    ("server", "cloudfront", "aws"),
    ("server", "awselb", "aws"),
    ("server", "gws", "google"),
    ("server", "gfe", "google"),
    ("server", "esf", "google"),
    ("server", "github.com", "github"),
    ("x-azure-ref", None, "azure"),
    ("x-msedge-ref", None, "azure"),
    ("x-fb-debug", None, "meta"),
]


class Blocked(Exception):
    pass


def is_public_ip(ip: str) -> bool:
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if isinstance(a, ipaddress.IPv6Address) and a.ipv4_mapped:
        a = a.ipv4_mapped
    return a.is_global and not (a.is_multicast or a.is_reserved or a.is_loopback or a.is_link_local
                                or a.is_private or a.is_unspecified)


def resolve_public(host: str) -> list[str]:
    try:
        ipaddress.ip_address(host)
        ips = [host]
    except ValueError:
        try:
            infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
        except socket.gaierror as exc:
            raise LookupError(str(exc)) from exc
        ips = list(dict.fromkeys(i[4][0] for i in infos))
    # Preferir IPv4 (muchas redes de servidores no tienen IPv6).
    ips.sort(key=lambda x: ":" in x)
    bad = [ip for ip in ips if not is_public_ip(ip)]
    if bad:
        raise Blocked("apunta a direcciones no públicas: " + ", ".join(bad))
    return ips


def detect_cdn(headers: httpx.Headers) -> str | None:
    for name, contains, key in CDN_HEADERS:
        v = headers.get(name)
        if v is None:
            continue
        if contains is None or contains in v.lower():
            return key
    return None


@dataclass
class Result:
    kind: str = "otro"
    status_code: int | None = None
    latency_ms: int | None = None
    detail: str = ""
    cdn: str | None = None
    ip: str | None = None
    hops: list = field(default_factory=list)
    incomplete_chain: bool = False
    final_host: str = ""

    @property
    def failed(self) -> bool:
        return self.kind in FAIL_KINDS


def pistas_de_bloqueo(headers) -> str:
    """Señales de cabeceras que explican una restricción, sin suponer que todo 403 es de Cloudflare."""
    out = []
    if str(headers.get("cf-mitigated", "")).lower() == "challenge":
        out.append("reto de Cloudflare (cf-mitigated)")
    elif "cloudflare" in str(headers.get("server", "")).lower():
        out.append("sitio protegido por Cloudflare")
    ra = str(headers.get("retry-after", "")).strip()
    if ra.isdigit():
        out.append(f"Retry-After {int(ra)}")
    return "; ".join(out)


def _texto(body: bytes) -> str:
    return body.decode("utf-8", "replace")


def _host_permitido(host: str, permitidos: list[str]) -> bool:
    host = (host or "").lower().rstrip(".")
    for p in permitidos:
        p = (p or "").lower().strip().rstrip(".")
        if p and (host == p or host.endswith("." + p)):
            return True
    return False


def revisar_contenido(res: "Result", body: bytes, contenido: dict | None) -> None:
    """Comprueba que la página final sea la esperada. No lanza: anota el resultado en `res`.

    Los marcadores distinguen el contenido real de una página de mantenimiento, un error blando o
    un destino equivocado que igual responde 200. Un fallo aquí es una falla funcional (`contenido`),
    no una restricción: se confirma con otra red o con el navegador antes de anunciar una caída."""
    if not contenido:
        return
    texto = _texto(body)
    bajo = texto.lower()
    for marcador in contenido.get("mantenimiento", []):
        if marcador.lower() in bajo:
            res.kind, res.detail = "mantenimiento", "página de mantenimiento"
            return
    faltan = [m for m in contenido.get("debe_contener", []) if m.lower() not in bajo]
    sobran = [m for m in contenido.get("no_debe_contener", []) if m.lower() in bajo]
    minimo = int(contenido.get("min_bytes") or 0)
    hosts = contenido.get("hosts_finales", [])
    problemas = []
    if faltan:
        problemas.append("falta " + ", ".join(repr(m) for m in faltan[:3]))
    if sobran:
        problemas.append("aparece " + ", ".join(repr(m) for m in sobran[:3]))
    if minimo and len(body) < minimo:
        problemas.append(f"cuerpo de {len(body)} bytes")
    if hosts and not _host_permitido(res.final_host, hosts):
        problemas.append(f"destino {res.final_host or 'desconocido'}")
    if problemas:
        res.kind, res.detail = "contenido", ("contenido inesperado: " + "; ".join(problemas))[:200]
    else:
        res.detail = (res.detail + "; contenido:ok")[:200]


def _classify_status(code: int) -> str:
    if code < 400:
        return "ok"
    if code in (401, 403, 406, 429, 451):
        return "bloqueado"  # responde, pero filtra robots: NO es una caída
    if code < 500:
        return "http_4xx"
    return "http_5xx"


def resolve_any(host: str) -> list[str]:
    try:
        return list(dict.fromkeys(i[4][0] for i in socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)))
    except socket.gaierror as exc:
        raise LookupError(str(exc)) from exc


CAPA_RED_TTL = 300  # una conexión + certificado por sitio cada 5 min como máximo: no carga a nadie
_capa_red: dict[str, tuple[float, bool]] = {}


def _handshake(host: str, timeout: float = 6.0) -> bool:
    """Conexión TCP y certificado TLS válido hacia una IP pública del host. Ninguna protección web lo filtra,
    porque ocurre antes de cualquier petición HTTP. No se envía ninguna petición ni se evade nada."""
    ip = resolve_public(host)[0]
    with socket.create_connection((ip, 443), timeout=timeout) as sock:
        with ssl.create_default_context().wrap_socket(sock, server_hostname=host) as tls:
            return bool(tls.getpeercert())


def anotar_capa_red(res: "Result", host: str, ahora=time.monotonic) -> None:
    """Si el sitio rechazó la petición HTTP, comprueba la capa de red y lo anota en el detalle (`red:ok`/`red:fallo`).
    Así el sitio sigue siendo verificable desde cada red aunque no deje leer su contenido."""
    previo = _capa_red.get(host)
    if previo is None or ahora() - previo[0] > CAPA_RED_TTL:
        try:
            ok = _handshake(host)
        except Exception:
            ok = False
        _capa_red[host] = (ahora(), ok)
        previo = _capa_red[host]
    res.detail = f"{res.detail}; red:{'ok' if previo[1] else 'fallo'}"[:200]


def check_url(url: str, timeout: float = 10.0, user_agent: str = "isdownMonitor/1.0", max_redirects: int = 5,
              simulacro_host: str = "", contenido: dict | None = None,
              transport: httpx.BaseTransport | None = None, render: str = "http",
              hosts: list[str] | None = None) -> Result:
    if render == "browser":
        from . import navegador

        if navegador.disponible():
            res = navegador.revisar(url, timeout=max(timeout, get_settings().navegador_timeout),
                                    user_agent=user_agent, contenido=contenido, hosts=hosts)
        else:
            # Sin Playwright no se inventa una medición de navegador: se mide HTTP y se dice.
            res = _check(url, timeout, user_agent, max_redirects, simulacro_host, usar_head=not bool(contenido),
                         contenido=contenido, transport=transport)
            res.detail = (res.detail + "; navegador no disponible, medición HTTP")[:200]
    else:
        # Si hay marcadores de contenido, HEAD no alcanza: se necesita el cuerpo final.
        usar_head = not bool(contenido)
        res = _check(url, timeout, user_agent, max_redirects, simulacro_host, usar_head=usar_head,
                     contenido=contenido, transport=transport)
        if res.kind == "http_5xx" and len(res.hops) > 1:
            # Algunos sitios responden distinto a HEAD (p. ej. lo mandan a una página «fuera de línea»).
            # Si la falla vino tras redirigir, se confirma con un GET desde el principio.
            otra = _check(url, timeout, user_agent, max_redirects, simulacro_host, usar_head=False,
                          contenido=contenido, transport=transport)
            if not otra.failed:
                res = otra
        # `auto`: el navegador se usa solo cuando el HTTP quedó restringido. Evita gastar
        # navegador en todo el catálogo y solo intenta donde una persona sí podría entrar.
        if render == "auto" and res.kind == "bloqueado":
            from . import navegador

            if navegador.disponible():
                otra = navegador.revisar(url, timeout=max(timeout, get_settings().navegador_timeout),
                                         user_agent=user_agent, contenido=contenido, hosts=hosts)
                if otra.kind != "otro":
                    res = otra
                    res.detail = (res.detail + " (modo navegador)")[:200]
            else:
                res.detail = (res.detail + "; navegador no disponible")[:200]
    if res.kind == "bloqueado" and res.final_host and urlsplit(url).scheme == "https" and not simulacro_host:
        anotar_capa_red(res, res.final_host)
    # Si falla tras redirigir a otro dominio, se dice cuál (p. ej. tcchile.cl → www1.tribunalconstitucional.cl).
    inicio = (urlsplit(url).hostname or "").rstrip(".")
    if res.failed and res.final_host and res.final_host != inicio:
        res.detail = f"{res.detail} en {res.final_host}"[:200]
    return res


def _check(url: str, timeout: float, user_agent: str, max_redirects: int, simulacro_host: str,
           usar_head: bool = True, contenido: dict | None = None,
           transport: httpx.BaseTransport | None = None) -> Result:
    res = Result()
    current = url
    t_start = time.perf_counter()
    for _ in range(max_redirects + 1):
        parts = urlsplit(current)
        if parts.scheme not in ("http", "https") or parts.username or parts.password:
            res.kind, res.detail = "otro", "redirección a un destino no permitido"
            return res
        host = (parts.hostname or "").rstrip(".")
        res.final_host = host
        port = parts.port or (443 if parts.scheme == "https" else 80)
        # Excepción explícita para el simulacro: un único host interno configurado a mano
        # (PULSO_SIMULACRO_HOST). Sin esa variable, la protección SSRF aplica a todo.
        simulacro = bool(simulacro_host) and host == simulacro_host
        if port not in (80, 443) and not simulacro:
            res.kind, res.detail = "otro", f"puerto {port} no permitido"
            return res
        try:
            ips = resolve_any(host) if simulacro else resolve_public(host)
        except Blocked as exc:
            res.kind, res.detail = "otro", str(exc)[:200]
            return res
        except LookupError as exc:
            res.kind, res.detail = "dns", f"no resuelve: {exc}"[:200]
            return res
        ip = ips[0]
        res.ip = ip
        target = f"{parts.scheme}://{'[' + ip + ']' if ':' in ip else ip}:{port}{parts.path or '/'}"
        if parts.query:
            target += "?" + parts.query
        headers = {"Host": host, "User-Agent": user_agent, "Accept": "text/html,*/*;q=0.5",
                   "Accept-Language": "es-CL,es;q=0.9,en;q=0.5"}
        ext = {"sni_hostname": host} if parts.scheme == "https" else {}
        def fetch(verify: bool) -> httpx.Response:
            with httpx.Client(timeout=timeout, follow_redirects=False, trust_env=False, verify=verify,
                              transport=transport) as c:
                r, via_head = None, False
                if usar_head:
                    try:
                        r = c.request("HEAD", target, headers=headers, extensions=ext)
                        via_head = True
                    except (httpx.RemoteProtocolError, httpx.ReadError, httpx.ReadTimeout):
                        # Hay servidores que cortan la conexión (o no contestan) ante un HEAD y atienden bien el GET.
                        # Un fallo de conexión o de TLS NO entra aquí: eso sí es del sitio o de la red.
                        r = None
                if r is None or r.status_code in (403, 405, 501) or r.status_code >= 500:
                    via_head = False
                    with c.stream("GET", target, headers=headers, extensions=ext) as g:
                        cuerpo = b""
                        for chunk in g.iter_bytes():
                            cuerpo += chunk
                            if len(cuerpo) >= MAX_BODY:
                                break
                        r = g
                        r.extensions["cuerpo"] = cuerpo[:MAX_BODY]
                # ¿Página de paso con meta refresh? Se mira en el cuerpo que ya tenemos (GET) o en uno
                # corto (HEAD de HTML chico). Antes solo se hacía con HEAD, así que un sitio que no
                # acepta HEAD podía ocultar que el destino estaba caído.
                ctype = r.headers.get("content-type", "")
                size = r.headers.get("content-length")
                if via_head and 200 <= r.status_code < 300 and "html" in ctype.lower() \
                        and (size is None or (size.isdigit() and int(size) < 16384)) \
                        and _sin_meta.get(current, 0) < time.time():
                    body = b""
                    with c.stream("GET", target, headers=headers, extensions=ext) as g:
                        for chunk in g.iter_bytes():
                            body += chunk
                            if len(body) >= META_BYTES:
                                break
                        # El GET es la respuesta que ve un cliente sin HEAD: si difiere (por ejemplo,
                        # HEAD 200 pero GET 403), manda el GET.
                        r = g
                        r.extensions["cuerpo"] = body[:META_BYTES]
                cuerpo = r.extensions.get("cuerpo", b"")
                if cuerpo:
                    destino = meta_refresh(cuerpo)
                    if destino:
                        r.headers["location"] = destino
                        r.extensions["meta_refresh"] = True
                    elif via_head:
                        _sin_meta[current] = time.time() + SIN_META_TTL
                return r

        try:
            try:
                r = fetch(verify=True)
            except httpx.ConnectError as exc:
                # Cadena incompleta: el servidor no envía el certificado intermedio (común en sitios
                # públicos). El navegador lo completa solo; aquí se reintenta sin verificar la cadena.
                # Un certificado vencido o de otro dominio NO entra aquí y sigue siendo falla.
                if "unable to get local issuer certificate" not in str(exc):
                    raise
                r = fetch(verify=False)
                res.incomplete_chain = True
        except httpx.ConnectTimeout:
            res.kind, res.detail = "timeout", f"sin respuesta en {timeout:.0f} s (conexión)"
            return res
        except httpx.TimeoutException:
            res.kind, res.detail = "timeout", f"sin respuesta en {timeout:.0f} s"
            return res
        except httpx.ConnectError as exc:
            msg = str(exc)
            if "CERTIFICATE" in msg.upper() or "SSL" in msg.upper():
                res.kind, res.detail = "tls", ("certificado vencido" if "expired" in msg else "error de certificado/TLS")
            else:
                res.kind, res.detail = "conexion", "conexión rechazada o red inalcanzable"
            return res
        except httpx.HTTPError as exc:
            res.kind, res.detail = "otro", f"{type(exc).__name__}"[:200]
            return res
        res.hops.append(r.status_code)
        res.cdn = res.cdn or detect_cdn(r.headers)
        # Un reto antibot puede llegar con 200, 403 o 503. La cabecera es la señal fiable.
        if str(r.headers.get("cf-mitigated", "")).lower() == "challenge":
            res.kind = "bloqueado"
            res.status_code = r.status_code
            res.latency_ms = int((time.perf_counter() - t_start) * 1000)
            res.detail = f"HTTP {r.status_code}: reto de Cloudflare (cf-mitigated)"
            return res
        loc = r.headers.get("location")
        if (r.status_code in (301, 302, 303, 307, 308) or r.extensions.get("meta_refresh")) and loc:
            nxt = urljoin(current, loc)
            # Como hacen los navegadores modernos: una redirección de https a http del mismo dominio
            # se intenta por https (muchos sitios públicos redirigen a http con el puerto 80 cerrado).
            np_ = urlsplit(nxt)
            if parts.scheme == "https" and np_.scheme == "http" and (np_.hostname or "").rstrip(".") == host:
                nxt = "https" + nxt[4:]
            current = nxt
            continue
        res.status_code = r.status_code
        res.kind = _classify_status(r.status_code)
        cuerpo = r.extensions.get("cuerpo", b"")
        if cuerpo and es_anti_robots(cuerpo):
            res.kind = "bloqueado"
            res.latency_ms = int((time.perf_counter() - t_start) * 1000)
            res.detail = f"HTTP {r.status_code}: página anti-robots (el sitio responde, pero frena a las sondas)"
            return res
        if res.kind == "ok":
            revisar_contenido(res, cuerpo, contenido)
            if res.kind in ("contenido", "mantenimiento"):
                res.latency_ms = int((time.perf_counter() - t_start) * 1000)
                return res
        elif res.kind == "http_5xx" and cuerpo and contenido:
            # 503 + página de mantenimiento configurada: es una ventana, no una caída.
            for marcador in contenido.get("mantenimiento", []):
                if marcador.lower() in _texto(cuerpo).lower():
                    res.kind, res.detail = "mantenimiento", f"HTTP {r.status_code}: página de mantenimiento"
                    res.latency_ms = int((time.perf_counter() - t_start) * 1000)
                    return res
        res.latency_ms = int((time.perf_counter() - t_start) * 1000)
        res.detail = f"HTTP {r.status_code}" + (" (certificado con cadena incompleta)" if res.incomplete_chain else "")
        if res.kind == "bloqueado":
            pistas = pistas_de_bloqueo(r.headers)
            res.detail = f"HTTP {r.status_code}: filtra robots" + (f" ({pistas})" if pistas else "")
        return res
    # Un bucle de redirecciones es una respuesta del servidor (suele exigir cookies o depender del
    # país), no una caída: se trata como "responde pero filtra robots".
    res.kind, res.detail = "bloqueado", "redirige en bucle a los robots"
    res.latency_ms = int((time.perf_counter() - t_start) * 1000)
    return res


# ------------------------------------------------------------------ bucle de la sonda
def auth_header(token: str, region: str) -> dict:
    sig = hmac.new(token.encode(), region.encode(), "sha256").hexdigest()
    return {"X-Pulso-Region": region, "X-Pulso-Firma": sig}


# ------------------------------------------------------------------ protocolo v2 (firma por petición)
V2 = "/api/interno/v2"
LOTE_V2 = 100  # máximo de resultados por lote que acepta el central


class SondaV2:
    """Cliente del protocolo v2: cada petición lleva hora, nonce y firma HMAC del cuerpo.

    `http` es cualquier cliente con .get/.post al estilo httpx (en pruebas, el TestClient de la app)."""

    def __init__(self, http, base: str, probe: str, secret: str, reloj=time.time):
        self.http, self.base, self.probe, self.secret = http, base.rstrip("/"), probe, secret
        self.reloj = reloj  # inyectable en pruebas (reloj de la sonda distinto del central)

    def _headers(self, method: str, path: str, body: bytes) -> dict:
        import secrets as _secrets

        from .sondas import firma

        ts, nonce = str(int(self.reloj())), _secrets.token_urlsafe(18)
        h = {"X-Isdown-Probe": self.probe, "X-Isdown-Ts": ts, "X-Isdown-Nonce": nonce,
             "X-Isdown-Signature": firma(self.secret, method, path, ts, nonce, body)}
        if method == "POST":
            h["Content-Type"] = "application/json"
        return h

    def get(self, path: str):
        return self.http.get(self.base + path, headers=self._headers("GET", path, b""), timeout=20)

    def post(self, path: str, data: dict):
        body = json.dumps(data, separators=(",", ":")).encode()
        return self.http.post(self.base + path, content=body, headers=self._headers("POST", path, body), timeout=30)

    def objetivos(self) -> list[dict]:
        r = self.get(f"{V2}/objetivos?fragmento=0")
        r.raise_for_status()
        return r.json()["lote"]

    def enviar(self, medidos: list[tuple[dict, "Result", datetime, float]]) -> tuple[int, int]:
        """Envía los resultados en lotes de LOTE_V2. Devuelve (guardados, rechazados)."""
        import uuid

        guardados = rechazados = 0
        for i in range(0, len(medidos), LOTE_V2):
            parte = medidos[i:i + LOTE_V2]
            ahora = time.monotonic()
            r = self.post(f"{V2}/resultados", {
                "lote_id": uuid.uuid4().hex, "medido_en": datetime.now(timezone.utc).isoformat(),
                "resultados": [{"service_id": t["id"], "kind": x.kind, "status_code": x.status_code,
                                "latency_ms": x.latency_ms, "detail": x.detail[:200], "cdn": x.cdn,
                                "medido_en": cuando.isoformat(),
                                "antiguedad_ms": max(0, int((ahora - mono) * 1000))}
                               for t, x, cuando, mono in parte]})
            r.raise_for_status()
            data = r.json()
            guardados, rechazados = guardados + data["guardados"], rechazados + data["rechazados"]
        return guardados, rechazados

    def latido(self, estado: str, revisados: int, duracion_ms: int, error: str = "",
               autodiagnostico: dict | None = None) -> None:
        import uuid

        try:
            self.post(f"{V2}/latido", {"ejecucion": uuid.uuid4().hex, "estado": estado, "revisados": revisados,
                                       "subsolicitudes": revisados, "duracion_ms": duracion_ms, "error": error[:200],
                                       "autodiagnostico": autodiagnostico})
        except httpx.HTTPError:
            pass  # sin central no hay a quién avisar; lo verá por la falta de latido


def ciclo_v2(sonda: SondaV2, targets: list[dict], pool, check=None) -> dict:
    """Una vuelta de la sonda v2: mide todos los objetivos y envía resultados y latido."""
    from . import autodiagnostico

    cfg = get_settings()
    if check is None:
        def medir_objetivo(t):
            return check_url(t["url"], cfg.check_timeout_seconds, cfg.user_agent,
                             simulacro_host=cfg.simulacro_host, contenido=t.get("contenido"),
                             render=t.get("render", "http"), hosts=t.get("hosts"))
    else:
        # Compatibilidad con pruebas y sondas antiguas que inyectan una función de URL.
        def medir_objetivo(t):
            return check(t["url"])
    t0 = time.monotonic()
    diag = autodiagnostico.revisar()

    def medir(t):
        x = medir_objetivo(t)
        return t, x, datetime.now(timezone.utc), time.monotonic()

    medidos = list(pool.map(medir, targets))
    guardados, rechazados = sonda.enviar(medidos)
    duracion = int((time.monotonic() - t0) * 1000)
    estado = "ok" if not rechazados else "parcial"
    sonda.latido(estado, len(medidos), duracion, f"{rechazados} rechazados" if rechazados else "", diag)
    return {"revisados": len(medidos), "guardados": guardados, "rechazados": rechazados,
            "fallas": sum(1 for _, x, _, _ in medidos if x.failed), "duracion_ms": duracion}


def run_forever_v2() -> None:
    cfg = get_settings()
    log.info("sonda %s (protocolo v2) → %s", cfg.checker_region, cfg.central_url)
    with httpx.Client(trust_env=False) as http, ThreadPoolExecutor(max_workers=cfg.check_concurrency) as pool:
        sonda = SondaV2(http, cfg.central_url, cfg.checker_region, cfg.probe_secret)
        targets: list[dict] = []
        last_targets = 0.0
        while True:
            t0 = time.monotonic()
            try:
                if not targets or t0 - last_targets > 60:
                    targets, last_targets = sonda.objetivos(), t0
                r = ciclo_v2(sonda, targets, pool)
                log.info("%d revisados, %d con falla, %d rechazados, %.1f s", r["revisados"], r["fallas"],
                         r["rechazados"], r["duracion_ms"] / 1000)
            except Exception as exc:  # el central puede estar caído: se reintenta
                log.warning("ciclo fallido: %s", type(exc).__name__)
                sonda.latido("error", 0, int((time.monotonic() - t0) * 1000), type(exc).__name__)
            time.sleep(max(5.0, cfg.check_interval_seconds - (time.monotonic() - t0)))


def run_forever() -> None:
    cfg = get_settings()
    if cfg.probe_secret:
        return run_forever_v2()
    base = cfg.central_url.rstrip("/")
    hdr = auth_header(cfg.checker_token, cfg.checker_region)
    targets: list[dict] = []
    last_targets = 0.0
    log.info("sonda %s → %s", cfg.checker_region, base)
    with ThreadPoolExecutor(max_workers=cfg.check_concurrency) as pool:
        while True:
            t0 = time.monotonic()
            try:
                if not targets or t0 - last_targets > 60:  # servicios nuevos llegan en ~1 minuto
                    r = httpx.get(f"{base}/api/interno/objetivos", headers=hdr, timeout=20, trust_env=False)
                    r.raise_for_status()
                    targets, last_targets = r.json(), t0
                results = list(pool.map(lambda t: (t, check_url(t["url"], cfg.check_timeout_seconds, cfg.user_agent,
                                                                simulacro_host=cfg.simulacro_host,
                                                                contenido=t.get("contenido"),
                                                                render=t.get("render", "http"), hosts=t.get("hosts"))),
                                        targets))
                payload = [{"service_id": t["id"], "kind": x.kind, "status_code": x.status_code,
                            "latency_ms": x.latency_ms, "detail": x.detail, "cdn": x.cdn, "ip": x.ip}
                           for t, x in results]
                r = httpx.post(f"{base}/api/interno/resultados", json=payload, headers=hdr, timeout=30, trust_env=False)
                r.raise_for_status()
                fails = sum(1 for _, x in results if x.failed)
                log.info("%d revisados, %d con falla, %.1f s", len(results), fails, time.monotonic() - t0)
            except Exception as exc:  # el servidor central puede estar caído: se reintenta
                log.warning("ciclo fallido: %s", exc)
            time.sleep(max(5.0, cfg.check_interval_seconds - (time.monotonic() - t0)))


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    run_forever()


if __name__ == "__main__":
    main()
