"""Ajuste final de los objetivos de una sonda: veto, circuit breaker y failover.

Orden: 1) los servicios vetados no se miden (PULSO_PROBE_EXCLUDE) salvo que la sonda sea de respaldo
para ellos (PULSO_PROBE_FALLBACK) y otra red haya recibido una restricción reciente; 2) un par servicio–sonda
con el breaker abierto no se mide hasta su enfriamiento. Las revisiones periódicas de las demás sondas no
cambian: el failover solo agrega una segunda opinión, como máximo una vez cada `failover_min_interval_seconds`.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import breaker, evidencia
from .config import get_settings
from .db import aware, utcnow
from .models import Check, Service

VENTANA_RESTRICCION = timedelta(minutes=10)  # una restricción más vieja ya no justifica pedir otra opinión


def vetados(probe: str) -> list[str]:
    """Servicios cuyos resultados la sonda NO puede enviar (los de respaldo sí, porque se piden aparte)."""
    cfg = get_settings()
    respaldo = set(cfg.probe_fallback.get(probe, []))
    return [slug for slug in cfg.probe_exclude.get(probe, []) if slug not in respaldo]


def otra_red_restringida(s: Session, service_id: int, probe: str, now: datetime) -> bool:
    """¿La última medición de alguna OTRA sonda fue una restricción reciente?"""
    ultimas: dict[str, Check] = {}
    for c in s.scalars(select(Check).where(Check.service_id == service_id, Check.region != probe,
                                           Check.ts >= now - VENTANA_RESTRICCION).order_by(Check.ts.desc())):
        ultimas.setdefault(c.region, c)
    return any(evidencia.esta_restringida(c) for c in ultimas.values())


def objetivos(s: Session, probe: str, servicios: list[Service], now: datetime | None = None) -> list[Service]:
    """Servicios que esta sonda debe medir ahora."""
    now = now or utcnow()
    cfg = get_settings()
    fuera = set(cfg.probe_exclude.get(probe, []))  # incluye los de respaldo: esos solo entran como segunda opinión
    out = [svc for svc in servicios if svc.slug not in fuera and breaker.permitido(s, svc.id, probe, now)]
    ya = {svc.id for svc in out}
    respaldo = cfg.probe_fallback.get(probe, [])
    if respaldo:
        intervalo = timedelta(seconds=cfg.failover_min_interval_seconds)
        for svc in s.scalars(select(Service).where(Service.slug.in_(respaldo), Service.active.is_(True))):
            if svc.id in ya:
                continue
            fila = breaker.obtener(s, svc.id, probe)
            if fila.last_failover_at and now - aware(fila.last_failover_at) < intervalo:
                continue  # no repetir: evita bucles y sobrecarga
            if not breaker.permitido(s, svc.id, probe, now) or not otra_red_restringida(s, svc.id, probe, now):
                continue
            fila.last_failover_at, fila.failovers = now, (fila.failovers or 0) + 1
            out.append(svc)
    return out


def registrar_resultado(s: Session, service_id: int, probe: str, kind: str, status_code: int | None,
                        detalle: str | None, now: datetime | None = None) -> None:
    breaker.registrar(s, service_id, probe, evidencia.clasificar(kind, status_code, detalle), now)
