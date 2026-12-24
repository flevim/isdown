"""Registro de sondas: red, modo, alcance y firma del protocolo v2.

Ver docs/fase1-confiabilidad.md. Reglas:

* La **red** de una sonda viene de PULSO_ALERT_PROBE_NETWORKS. Sin asignación, la red es el nombre
  (comportamiento anterior). El consenso cuenta redes distintas.
* El **modo** viene de PULSO_PROBE_MODES. "consenso" (por omisión) vota; "observacion" se guarda pero
  no vota; "desactivada" se rechaza en la ingesta.
* El **alcance** de una sonda v2 es una lista explícita de slugs (PULSO_PROBE_SCOPES) o `["*"]`
  (todos los servicios activos, ordenados por id: los nuevos entran solos). Una sonda sin alcance
  declarado mide todo el catálogo en el fragmento 0 (las sondas Python de siempre).
* La **firma v2** es HMAC-SHA256 sobre método, ruta, hora, nonce y hash del cuerpo, con un secreto
  distinto por sonda (PULSO_PROBE_SECRETS).
"""
from __future__ import annotations

import hashlib
import hmac
import re
from urllib.parse import urlsplit

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .config import get_settings
from .models import Service

MODOS = ("consenso", "observacion", "desactivada")
NONCE_RE = re.compile(r"[A-Za-z0-9_-]{16,64}")
NOMBRE_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")
LOTE_POR_OMISION = 8
LOTE_MAXIMO = 50            # el protocolo acepta 100 resultados por lote; cada Worker se limita con sus variables
LOTE_FREE = 10              # hasta aquí, cabe en Workers Free: 10 × (1 + 3 redirecciones) = 40 subsolicitudes
SUBSOLICITUDES_REVISION = 40  # de 50 en Workers Free: 3 quedan para objetivos, resultados y latido
REDIRECCIONES_MAX = 3         # igual que MAX_REDIRECCIONES del Worker
MARGEN_SUBSOLICITUDES = 8     # holgura sobre el peor caso de un lote ancho (Workers Paid)
CONCURRENCIA = 4
CONCURRENCIA_ANCHA = 6        # límite práctico de conexiones simultáneas por invocación
PLAZO_MS = 25_000
PLAZO_ANCHO_MS = 50_000       # un lote ancho (hasta 50 servicios) necesita más tiempo en total
TODOS = "*"


def red(region: str) -> str:
    return get_settings().alert_probe_networks.get(region) or region


def tipo(region: str) -> str:
    """Tipo de ventaja declarado (datacenter, residencial, movil, edge-worker)."""
    return str((get_settings().probe_identidad.get(region) or {}).get("tipo") or "")


def es_edge(region: str) -> bool:
    """¿La sonda comparte el borde de Cloudflare con los sitios que también usan Cloudflare?"""
    cfg = get_settings()
    if tipo(region) == "edge-worker":
        return True
    return region in cfg.probe_edge or red(region) in cfg.probe_edge


def independiente(region: str, cdn: str | None = None) -> bool:
    """Una sonda de borde no es independiente para un sitio servido por el mismo CDN."""
    return not (cdn == "cloudflare" and es_edge(region))


def modo(region: str) -> str:
    m = get_settings().probe_modes.get(region, "consenso")
    return m if m in MODOS else "observacion"  # un valor mal escrito no debe votar


def vota(region: str) -> bool:
    return modo(region) == "consenso"


def es_v2(region: str) -> bool:
    return bool(get_settings().probe_secrets.get(region))


def alcance_ids(s: Session, con_respaldo: bool = False) -> dict[str, set[int]]:
    """{sonda: ids de servicios que mide} solo para sondas con alcance explícito."""
    cfg = get_settings()
    scopes, exclude = cfg.probe_scopes, cfg.probe_exclude
    if not scopes and not exclude:
        return {}
    por_slug = dict(s.execute(select(Service.slug, Service.id).where(Service.active.is_(True))).all())
    def vetados(probe: str) -> list[str]:
        # Con `con_respaldo`, lo que la sonda mide solo como segunda opinión sí se acepta al ingerir.
        respaldo = set(cfg.probe_fallback.get(probe, [])) if con_respaldo else set()
        return [slug for slug in exclude.get(probe, []) if slug not in respaldo]

    def ids(probe: str, slugs: list[str]) -> set[int]:
        if TODOS in slugs:  # alcance «todos»: cualquier servicio activo, menos los vetados
            return {i for slug, i in por_slug.items() if slug not in vetados(probe)}
        return {por_slug[slug] for slug in slugs if slug in por_slug and slug not in vetados(probe)}

    out = {probe: ids(probe, slugs) for probe, slugs in scopes.items()}
    for probe in exclude:  # sonda de catálogo completo, menos lo que no debe tocar
        if probe not in scopes:
            fuera = vetados(probe)
            out[probe] = {i for slug, i in por_slug.items() if slug not in fuera}
    return out


def slugs_inexistentes(s: Session, probe: str) -> list[str]:
    activos = set(s.scalars(select(Service.slug).where(Service.active.is_(True))))
    return [slug for slug in get_settings().probe_scopes.get(probe, []) if slug != TODOS and slug not in activos]


def tamano_lote(probe: str) -> int:
    return max(1, min(LOTE_MAXIMO, int(get_settings().probe_batch.get(probe, LOTE_POR_OMISION))))


def tiene_alcance(probe: str) -> bool:
    return probe in get_settings().probe_scopes


def alcance_todos(probe: str) -> bool:
    """¿La sonda mide todo el catálogo activo, troceado en fragmentos (`["*"]`)?"""
    return TODOS in get_settings().probe_scopes.get(probe, [])


FRAGMENTOS_DESPLEGADOS = 10  # Workers de Cloudflare con fragmento 0..9 (docs/sonda-cloudflare-completa.md)


def resumen_alcance(s: Session, probe: str) -> dict:
    """Cuántos servicios y fragmentos tiene una sonda; con `["*"]` cuenta el catálogo activo, no la lista."""
    n = tamano_lote(probe)
    if alcance_todos(probe):
        servicios = s.scalar(select(func.count()).select_from(Service).where(Service.active.is_(True))) or 0
        fragmentos = -(-servicios // n) if servicios else 0
        out = {"servicios": servicios, "fragmentos": fragmentos, "modo_alcance": "todos"}
        if fragmentos > FRAGMENTOS_DESPLEGADOS:
            out["aviso"] = (f"{servicios - FRAGMENTOS_DESPLEGADOS * n} servicios quedarían sin medir: "
                            f"hay {fragmentos} fragmentos y solo {FRAGMENTOS_DESPLEGADOS} Workers")
        return out
    slugs = get_settings().probe_scopes.get(probe, [])
    return {"servicios": len(slugs), "fragmentos": -(-len(slugs) // n) if slugs else 0, "modo_alcance": "lista"}


def limite_subsolicitudes(probe: str) -> int:
    """Subsolicitudes de revisión que el central permite a la sonda por ejecución."""
    n = tamano_lote(probe)
    if n <= LOTE_FREE:
        return SUBSOLICITUDES_REVISION
    return n * (REDIRECCIONES_MAX + 1) + MARGEN_SUBSOLICITUDES


def concurrencia(probe: str) -> int:
    return CONCURRENCIA_ANCHA if tamano_lote(probe) > LOTE_FREE else CONCURRENCIA


def plazo_ms(probe: str) -> int:
    return PLAZO_ANCHO_MS if tamano_lote(probe) > LOTE_FREE else PLAZO_MS


def mide(probe: str, slug: str) -> bool:
    """¿Esta sonda tiene a su cargo este servicio? Sin alcance declarado, mide todo el catálogo."""
    if slug in get_settings().probe_exclude.get(probe, []):
        return False
    return not tiene_alcance(probe) or alcance_todos(probe) or slug in get_settings().probe_scopes.get(probe, [])


def excluidos(probe: str) -> list[str]:
    """Slugs que esta sonda tiene prohibido medir (p. ej. una red puede tener servicios vetados)."""
    return get_settings().probe_exclude.get(probe, [])


def lote(s: Session, probe: str, fragmento: int) -> list[Service]:
    """Servicios del fragmento pedido (el alcance se divide en trozos de tamano_lote, en orden).

    Una sonda v2 sin alcance declarado (las sondas Python del VPS y del PC) recibe todo el catálogo
    activo en el fragmento 0."""
    if not tiene_alcance(probe):
        return list(s.scalars(select(Service).where(Service.active.is_(True)).order_by(Service.id))) if fragmento == 0 else []
    n = tamano_lote(probe)
    if alcance_todos(probe):
        # Todo el catálogo activo por id: orden estable y los servicios nuevos entran solos. El veto lo
        # aplica failover.objetivos sobre el fragmento (así los fragmentos no se corren al vetar).
        if fragmento < 0:
            return []
        return list(s.scalars(select(Service).where(Service.active.is_(True)).order_by(Service.id)
                              .offset(fragmento * n).limit(n)))
    slugs = get_settings().probe_scopes.get(probe, [])
    trozo = slugs[fragmento * n:(fragmento + 1) * n] if fragmento >= 0 else []
    if not trozo:
        return []
    filas = {svc.slug: svc for svc in s.scalars(select(Service).where(Service.slug.in_(trozo),
                                                                      Service.active.is_(True)))}
    return [filas[slug] for slug in trozo if slug in filas]


def hosts_permitidos(url: str) -> list[str]:
    """Hosts a los que el Worker puede seguir una redirección: el mismo dominio y sus subdominios."""
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    base = host[4:] if host.startswith("www.") else host
    return sorted({host, base, "www." + base})


def hosts_objetivo(url: str, contenido: dict | None = None) -> list[str]:
    """Hosts permitidos para medir: los del dominio y los destinos finales declarados en el catálogo.

    `hosts_finales` lo decide el central, no la sonda: sirve para servicios que redirigen a un dominio
    hermano (por ejemplo, login.example). Si no se declara, solo se permite el dominio de la URL.
    """
    extra = {(h or "").strip().lower().rstrip(".") for h in (contenido or {}).get("hosts_finales", [])}
    return sorted(set(hosts_permitidos(url)) | {h for h in extra if h})


def firma(secreto: str, metodo: str, ruta: str, ts: str, nonce: str, cuerpo: bytes) -> str:
    mensaje = "\n".join([metodo.upper(), ruta, ts, nonce, hashlib.sha256(cuerpo).hexdigest()])
    return hmac.new(secreto.encode(), mensaje.encode(), "sha256").hexdigest()
