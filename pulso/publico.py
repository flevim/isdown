"""Estado público de los servicios: una sola fuente para Mi radar, los widgets y la API v1.

Solo lee lo que el motor ya calculó (ServiceState, revisiones recientes, incidentes abiertos y fuentes
oficiales). Nunca dispara mediciones ni crea incidentes. Ninguna salida incluye datos internos
(reportantes, suscriptores, IP, secretos).

Categorías para personas (no técnicas):
* "responde"      → las sondas reciben respuesta normal. No garantiza que todas las funciones
                    (inicio de sesión, pagos) operen: lo dice el texto.
* "incidente"     → caída confirmada (≥ 2 redes, o la empresa la declara).
* "parcial"       → con problemas o lento: algo falla, pero no es una caída general.
* "mantenimiento" → la empresa informa mantenimiento.
* "sin_datos"     → evidencia insuficiente o sin mediciones recientes. No es lo mismo que caído.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import sondas
from .db import aware
from .models import Check, Incident, OfficialStatus, Region, Service, ServiceState
from .status import LABELS, official_fresh

CATEGORIA = {"operativo": "responde", "caido": "incidente", "problemas": "parcial", "degradado": "parcial",
             "mantenimiento": "mantenimiento", "desconocido": "sin_datos"}
TEXTO_CATEGORIA = {
    "responde": "Sin incidentes confirmados",
    "incidente": "Incidente confirmado",
    "parcial": "Problemas parciales",
    "mantenimiento": "En mantenimiento",
    "sin_datos": "Sin datos suficientes",
}
ACLARACION = {
    "responde": "El sitio responde desde nuestras ubicaciones. No garantiza que todas sus funciones operen.",
    "incidente": "No responde desde varias redes independientes, o la empresa informa una falla mayor.",
    "parcial": "Algo falla o está lento, pero no es una caída general.",
    "mantenimiento": "La empresa informa un mantenimiento en curso.",
    "sin_datos": "Todavía no tenemos mediciones suficientes para afirmar su estado.",
}
FRESCA = timedelta(minutes=3)


def resumen(s: Session, servicios: list[Service], now: datetime) -> dict[int, dict]:
    """Estado público de cada servicio, en pocas consultas (también para 30 servicios a la vez)."""
    ids = [svc.id for svc in servicios]
    if not ids:
        return {}
    estados = {st.service_id: st for st in s.scalars(select(ServiceState).where(ServiceState.service_id.in_(ids)))}
    ultimas: dict[int, dict[str, datetime]] = {}
    for sid, region, ts in s.execute(select(Check.service_id, Check.region, func.max(Check.ts)).where(
            Check.service_id.in_(ids), Check.ts <= now, Check.ts >= now - timedelta(minutes=8))
            .group_by(Check.service_id, Check.region)):
        ultimas.setdefault(sid, {})[region] = aware(ts)
    from .config import get_settings

    vivas = {r.name for r in s.scalars(select(Region)) if r.last_seen_at and
             now - aware(r.last_seen_at) <= timedelta(minutes=get_settings().region_alive_minutes) and sondas.vota(r.name)}
    abiertos = {}
    for inc in s.scalars(select(Incident).where(Incident.service_id.in_(ids), Incident.ended_at.is_(None))
                         .order_by(Incident.started_at)):
        abiertos.setdefault(inc.service_id, inc)
    oficiales = {o.service_id: o for o in s.scalars(select(OfficialStatus).where(OfficialStatus.service_id.in_(ids)))}
    out = {}
    for svc in servicios:
        st = estados.get(svc.id)
        estado = st.state if st else "desconocido"
        reg = ultimas.get(svc.id, {})
        redes = {sondas.red(r) for r, ts in reg.items() if r in vivas and now - ts <= FRESCA}
        ultima = max(reg.values(), default=None)
        categoria = CATEGORIA.get(estado, "sin_datos")
        if categoria == "responde" and not redes:  # nada fresco: no afirmar que responde
            categoria = "sin_datos"
        inc = abiertos.get(svc.id)
        oficial = oficiales.get(svc.id)
        out[svc.id] = {
            "slug": svc.slug, "nombre": svc.name, "categoria_servicio": svc.category, "pais": svc.country,
            "estado": estado, "estado_texto": LABELS.get(estado, estado),
            "categoria": categoria, "resumen": TEXTO_CATEGORIA[categoria], "aclaracion": ACLARACION[categoria],
            "desde": aware(st.since) if st else None,
            "motivo": (st.reasons or [None])[0] if st else None,
            "actualizado": aware(st.updated_at) if st else None,
            "evidencia": {
                "ultima_medicion": ultima,
                "antiguedad_s": int((now - ultima).total_seconds()) if ultima else None,
                "redes_con_medicion_fresca": len(redes),
                "redes_disponibles": len({sondas.red(r) for r in vivas if sondas.mide(r, svc.slug)}),
                "fuente_oficial_fresca": official_fresh(oficial, now) if oficial else False,
            },
            "incidente": {"id": inc.id, "desde": aware(inc.started_at),
                          "alcance": "pagos" if inc.scope == "pagos" else "sitio",
                          "confirmado": inc.alert_ready_at is not None} if inc else None,
            "url": f"/s/{svc.slug}",
        }
    return out


def iso(valor):
    """Fechas a ISO 8601 con zona horaria explícita para JSON."""
    if isinstance(valor, datetime):
        return aware(valor).isoformat()
    if isinstance(valor, dict):
        return {k: iso(v) for k, v in valor.items()}
    if isinstance(valor, list):
        return [iso(v) for v in valor]
    return valor
