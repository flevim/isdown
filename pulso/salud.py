"""Salud del propio Pulso: ¿las sondas reportan y el motor de estado corre?

* /api/salud responde 200 si todo está bien y 503 si no (para un monitor externo gratuito).
* Si los datos están desactualizados, todas las páginas muestran una franja de aviso: es mejor
  decir "no sabemos" que mostrar todo en verde.
* El programador avisa por Telegram cuando Pulso deja de recibir datos y cuando se recupera.
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import get_settings
from .db import aware, session_scope, utcnow
from .models import Region, SchedulerRun

SONDAS_MAX_SILENCIO = timedelta(minutes=8)
MOTOR_MAX_SILENCIO = timedelta(minutes=3)
_cache: dict = {"t": -1e9, "v": None}


def revisar(s: Session, now: datetime | None = None) -> dict:
    now = now or utcnow()
    regiones = list(s.scalars(select(Region)))
    vivas = [r.name for r in regiones if r.last_seen_at and now - aware(r.last_seen_at) <= SONDAS_MAX_SILENCIO]
    ultima_sonda = max((aware(r.last_seen_at) for r in regiones if r.last_seen_at), default=None)
    run = s.get(SchedulerRun, "estado")
    ultimo_motor = aware(run.last_run_at) if run and run.last_run_at else None
    problemas = []
    if not vivas:
        problemas.append("ninguna sonda reporta" + (f" desde las {ultima_sonda:%H:%M} UTC" if ultima_sonda else ""))
    if ultimo_motor is None or now - ultimo_motor > MOTOR_MAX_SILENCIO:
        problemas.append("el cálculo de estados está detenido")
    return {"ok": not problemas, "sondas_activas": vivas, "ultima_sonda": ultima_sonda,
            "ultimo_calculo": ultimo_motor, "problemas": problemas}


def actual() -> dict | None:
    """Para las páginas: None si todo está bien; si no, el texto de la franja (caché 30 s)."""
    ttl = 0 if get_settings().env == "pruebas" else 30
    if time.monotonic() - _cache["t"] < ttl:
        return _cache["v"]
    with session_scope() as s:
        r = revisar(s)
    v = None if r["ok"] else {"texto": "Datos desactualizados: " + " y ".join(r["problemas"]) +
                              ". Los estados que ves pueden no estar al día."}
    _cache.update(t=time.monotonic(), v=v)
    return v
