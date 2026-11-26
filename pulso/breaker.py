"""Circuit breaker por (servicio, sonda): CLOSED → OPEN → HALF_OPEN.

Solo reacciona a restricciones persistentes (403, retos anti-robots, límites de tasa), nunca a caídas:
si el sitio está caído hay que seguir midiéndolo. Mientras está OPEN la sonda no recibe ese servicio, así
no se insiste contra un sitio que ya dijo que no. Pasado el enfriamiento pasa a HALF_OPEN y se permite
UNA medición de prueba: si responde, vuelve a CLOSED; si sigue restringido, vuelve a OPEN con más espera
(retroceso exponencial con jitter, o `Retry-After` si el sitio lo pidió).

Nunca apaga una sonda entera: el estado es de cada par servicio–sonda.
"""
from __future__ import annotations

import random
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import evidencia
from .config import get_settings
from .db import aware, utcnow
from .models import ProbeBreaker

CLOSED, OPEN, HALF_OPEN = "CLOSED", "OPEN", "HALF_OPEN"


def _cooldown(consecutivas: int, retry_after: int | None, rng=random) -> timedelta:
    cfg = get_settings()
    if retry_after:  # el sitio pidió esperar: se respeta (con tope)
        return timedelta(seconds=min(retry_after, cfg.breaker_max_cooldown_seconds))
    exceso = max(0, consecutivas - cfg.breaker_threshold)
    base = min(cfg.breaker_base_cooldown_seconds * (2 ** exceso), cfg.breaker_max_cooldown_seconds)
    return timedelta(seconds=base * rng.uniform(0.8, 1.2))


def obtener(s: Session, service_id: int, probe: str) -> ProbeBreaker:
    row = s.get(ProbeBreaker, (service_id, probe))
    if row is None:
        row = ProbeBreaker(service_id=service_id, probe=probe, state=CLOSED, consecutive=0, opened_count=0,
                           failovers=0)
        s.add(row)
    return row


def registrar(s: Session, service_id: int, probe: str, evid: evidencia.Evidencia, now: datetime | None = None,
              rng=random) -> ProbeBreaker:
    """Anota el resultado de una medición. Solo las restricciones cuentan contra el breaker."""
    now = now or utcnow()
    cfg = get_settings()
    row = obtener(s, service_id, probe)
    row.last_evidence = evid.codigo
    row.last_seen_at = now
    if evid.restringida:
        row.consecutive = (row.consecutive or 0) + 1
        if row.state == HALF_OPEN or row.consecutive >= cfg.breaker_threshold:
            row.state = OPEN
            row.opened_count = (row.opened_count or 0) + 1
            row.next_attempt_at = now + _cooldown(row.consecutive, evid.retry_after, rng)
    elif evid.codigo == evidencia.HEALTHY:
        row.consecutive, row.state, row.next_attempt_at = 0, CLOSED, None
    # Una caída real (timeout, 5xx…) no abre ni cierra el breaker: no es una restricción.
    return row


def permitido(s: Session, service_id: int, probe: str, now: datetime | None = None) -> bool:
    """¿Se le puede pedir a esta sonda que mida este servicio ahora?"""
    now = now or utcnow()
    row = s.get(ProbeBreaker, (service_id, probe))
    if row is None or row.state == CLOSED:
        return True
    if row.state == OPEN:
        if row.next_attempt_at and now >= aware(row.next_attempt_at):
            row.state = HALF_OPEN  # una medición de prueba
            return True
        return False
    return True  # HALF_OPEN: la prueba en curso decide


def ultimas_mediciones(s: Session, pausados: dict, now: datetime | None = None) -> dict:
    """Última medición de cada par en pausa, para que el motor la siga usando mientras dura el enfriamiento."""
    if not pausados:
        return {}
    from .models import Check  # evita un ciclo de importación al cargar los modelos
    now = now or utcnow()
    limite = now - timedelta(seconds=get_settings().breaker_max_cooldown_seconds + 600)
    out: dict = {}
    for c in s.scalars(select(Check).where(Check.ts >= limite, Check.service_id.in_({k[0] for k in pausados}))
                       .order_by(Check.ts.desc())):
        clave = (c.service_id, c.region)
        if clave in pausados and clave not in out:
            out[clave] = c
    return out


def abiertos(s: Session, now: datetime | None = None) -> dict[tuple[int, str], ProbeBreaker]:
    """Pares (servicio, sonda) en OPEN o HALF_OPEN, para mostrarlos como «en pausa»."""
    return {(r.service_id, r.probe): r for r in s.scalars(select(ProbeBreaker).where(ProbeBreaker.state != CLOSED))}
