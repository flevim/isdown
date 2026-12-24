"""Alerta global: la franja roja que aparece en todas las páginas durante una caída grande.

Reglas, de la más grave a la más general:
0. Una fuente externa (IODA, Cloudflare Radar) detecta una caída de internet en un país.
1. Un proveedor explica la falla de 3 o más servicios (status.correlate ya lo calculó en
   ServiceState.cause_provider): "Cloudflare con problemas: 19 servicios afectados".
2. Un proveedor de infraestructura está caído (no solo "con problemas", para no alarmar por una
   sola ubicación): "AWS caído".
3. Cinco o más servicios con problemas a la vez, sin causa común conocida.
Si nada de eso ocurre, no hay franja.
"""
from __future__ import annotations

import time
from collections import Counter

from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import get_settings
from .db import session_scope
from .models import Service, ServiceState
from .sources.deps import provider_name
from .status import RANK

MIN_AFECTADOS_POR_CAUSA = 3
MIN_SERVICIOS_SIMULTANEOS = 5
_cache: dict = {"t": -1e9, "v": None}


def _parcial(st: ServiceState) -> bool:
    """Una falla de una sola red se ve en la ficha, pero no debería disparar la franja global."""
    if st.state != "problemas":
        return False
    estados = [info.get("estado") for info in (st.regions or {}).values()]
    return "operativo" in estados and any(e in ("caido", "problemas", "mantenimiento") for e in estados)


def calcular(s: Session) -> dict | None:
    from .db import utcnow
    from .senales import country_alerts

    paises = country_alerts(s, utcnow())  # una caída de internet de todo un país va primero
    if paises:
        a = paises[0]
        return {"texto": a["texto"], "url": a["url"], "afectados": 0}
    rows = s.execute(select(Service, ServiceState).join(ServiceState, ServiceState.service_id == Service.id)
                     .where(Service.active.is_(True))).all()
    malos = [(svc, st) for svc, st in rows
             if RANK.get(st.state, -1) >= RANK["problemas"] and not _parcial(st)]
    if not malos:
        return None
    slug_de = {k: slug for k, slug in s.execute(select(Service.provider_key, Service.slug).where(
        Service.active.is_(True), Service.provider_key.is_not(None)))}

    causas = Counter(st.cause_provider for _, st in malos if st.cause_provider)
    if causas:
        clave, n = causas.most_common(1)[0]
        if n >= MIN_AFECTADOS_POR_CAUSA:
            return {"texto": f"{provider_name(clave)} con problemas: {n} servicios afectados",
                    "url": f"/s/{slug_de[clave]}" if clave in slug_de else "/incidentes", "afectados": n}

    for svc, st in malos:
        if svc.is_provider and st.state == "caido":
            return {"texto": f"{svc.name} está caído y puede afectar a otros servicios",
                    "url": f"/s/{svc.slug}", "afectados": 1}

    if len(malos) >= MIN_SERVICIOS_SIMULTANEOS:
        return {"texto": f"{len(malos)} servicios con problemas en este momento", "url": "/",
                "afectados": len(malos)}
    return None


def actual() -> dict | None:
    """La alerta vigente, con caché de 30 s (se consulta en cada página)."""
    ttl = 0 if get_settings().env == "pruebas" else 30
    now = time.monotonic()
    if now - _cache["t"] < ttl:
        return _cache["v"]
    with session_scope() as s:
        v = calcular(s)
    _cache.update(t=now, v=v)
    return v
