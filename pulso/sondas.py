"""Registro de sondas: red, modo, alcance y firma del protocolo v2.

Ver docs/fase1-confiabilidad.md. Reglas:

* La **red** de una sonda viene de PULSO_ALERT_PROBE_NETWORKS. Sin asignación, la red es el nombre
  (comportamiento anterior). El consenso cuenta redes distintas.
* El **modo** viene de PULSO_PROBE_MODES. "consenso" (por omisión) vota; "observacion" se guarda pero
  no vota; "desactivada" se rechaza en la ingesta.
* El **alcance** de una sonda v2 es una lista explícita de slugs (PULSO_PROBE_SCOPES). Una sonda
  sin alcance declarado mide todo el catálogo (las sondas Python de siempre).
* La **firma v2** es HMAC-SHA256 sobre método, ruta, hora, nonce y hash del cuerpo, con un secreto
  distinto por sonda (PULSO_PROBE_SECRETS).
"""
from __future__ import annotations

import hashlib
import hmac
import re
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import get_settings
from .models import Service

MODOS = ("consenso", "observacion", "desactivada")
NONCE_RE = re.compile(r"[A-Za-z0-9_-]{16,64}")
NOMBRE_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")
LOTE_POR_OMISION = 8
LOTE_MAXIMO = 10            # 10 servicios × (1 + 3 redirecciones) = 40 subsolicitudes
SUBSOLICITUDES_REVISION = 40  # de 50 en Workers Free: 3 quedan para objetivos, resultados y latido


def red(region: str) -> str:
    return get_settings().alert_probe_networks.get(region) or region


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

    out = {probe: {por_slug[slug] for slug in slugs if slug in por_slug and slug not in vetados(probe)}
           for probe, slugs in scopes.items()}
    for probe in exclude:  # sonda de catálogo completo, menos lo que no debe tocar
        if probe not in scopes:
            fuera = vetados(probe)
            out[probe] = {i for slug, i in por_slug.items() if slug not in fuera}
    return out


def slugs_inexistentes(s: Session, probe: str) -> list[str]:
    activos = set(s.scalars(select(Service.slug).where(Service.active.is_(True))))
    return [slug for slug in get_settings().probe_scopes.get(probe, []) if slug not in activos]


def tamano_lote(probe: str) -> int:
    return max(1, min(LOTE_MAXIMO, int(get_settings().probe_batch.get(probe, LOTE_POR_OMISION))))


def tiene_alcance(probe: str) -> bool:
    return probe in get_settings().probe_scopes


def mide(probe: str, slug: str) -> bool:
    """¿Esta sonda tiene a su cargo este servicio? Sin alcance declarado, mide todo el catálogo."""
    if slug in get_settings().probe_exclude.get(probe, []):
        return False
    return not tiene_alcance(probe) or slug in get_settings().probe_scopes.get(probe, [])


def excluidos(probe: str) -> list[str]:
    """Slugs que esta sonda tiene prohibido medir (p. ej. una red puede tener servicios vetados)."""
    return get_settings().probe_exclude.get(probe, [])


def lote(s: Session, probe: str, fragmento: int) -> list[Service]:
    """Servicios del fragmento pedido (el alcance se divide en trozos de tamano_lote, en orden).

    Una sonda v2 sin alcance declarado (las sondas Python del VPS y del PC) recibe todo el catálogo
    activo en el fragmento 0."""
    if not tiene_alcance(probe):
        return list(s.scalars(select(Service).where(Service.active.is_(True)).order_by(Service.id))) if fragmento == 0 else []
    slugs = get_settings().probe_scopes.get(probe, [])
    n = tamano_lote(probe)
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


def firma(secreto: str, metodo: str, ruta: str, ts: str, nonce: str, cuerpo: bytes) -> str:
    mensaje = "\n".join([metodo.upper(), ruta, ts, nonce, hashlib.sha256(cuerpo).hexdigest()])
    return hmac.new(secreto.encode(), mensaje.encode(), "sha256").hexdigest()
