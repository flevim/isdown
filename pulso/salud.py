"""Salud del propio Pulso: ¿las sondas reportan y el motor de estado corre?

* /api/salud responde 200 si todo está bien y 503 si no (para un monitor externo gratuito).
* Si los datos están desactualizados, todas las páginas muestran una franja de aviso: es mejor
  decir "no sabemos" que mostrar todo en verde.
* El programador avisa por Telegram cuando Pulso deja de recibir datos y cuando se recupera.
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import get_settings
from .db import aware, session_scope, utcnow
from .models import Region, SchedulerRun

CHILE = ZoneInfo("America/Santiago")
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
        problemas.append("ninguna sonda reporta" + (f" desde las {ultima_sonda.astimezone(CHILE):%H:%M} (hora de Chile)"
                                                    if ultima_sonda else ""))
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


RESPALDO_MAX_EDAD = timedelta(hours=72)
INGESTA_MAX_SILENCIO = timedelta(minutes=5)


def respaldo_externo(now: datetime | None = None) -> dict | None:
    """Edad de la última copia externa (la marca la deja el PC al descargar). None si no se configuró."""
    from pathlib import Path

    ruta = get_settings().backup_marker_path
    if not ruta:
        return None
    now = now or utcnow()
    try:
        texto = Path(ruta).read_text(encoding="utf-8").strip()
        cuando = aware(datetime.fromisoformat(texto.replace("Z", "+00:00")))
    except (OSError, ValueError):
        return {"edad_horas": None, "viejo": True}
    edad = now - cuando
    return {"edad_horas": round(edad.total_seconds() / 3600, 1), "viejo": edad > RESPALDO_MAX_EDAD}


def detalle(s: Session, now: datetime | None = None) -> dict:
    """Preparación operacional completa, sin secretos ni rutas internas.

    "listo" exige: motor reciente, al menos 2 redes votando, ingesta reciente y ninguna tarea con un
    error más nuevo que su último éxito. /api/salud sigue siendo la prueba mínima (compatibilidad).
    """
    from sqlalchemy import func

    from . import sondas
    from .models import Check, ProbeState

    now = now or utcnow()
    base = revisar(s, now)
    motor = s.get(SchedulerRun, "estado")
    ultimo = (motor.last_result or {}) if motor else {}
    ultima_ingesta = s.scalar(select(func.max(Check.ts)))
    ultima_ingesta = aware(ultima_ingesta) if ultima_ingesta else None
    errores = {}
    for row in s.scalars(select(SchedulerRun).where(SchedulerRun.name.like("%:error"))):
        tarea = row.name[: -len(":error")]
        ok = s.get(SchedulerRun, tarea)
        if not ok or not ok.last_run_at or aware(row.last_run_at) > aware(ok.last_run_at):
            errores[tarea] = (row.last_result or {}).get("error", "")
    regiones = list(s.scalars(select(Region)))
    alcance = sondas.alcance_ids(s)
    v2 = {row.name: row for row in s.scalars(select(ProbeState))}
    lista = []
    for r in sorted(regiones, key=lambda x: x.name):
        edad = (now - aware(r.last_seen_at)).total_seconds() if r.last_seen_at else None
        info = {"sonda": r.name, "red": sondas.red(r.name), "modo": sondas.modo(r.name),
                "edad_mediciones_s": int(edad) if edad is not None else None,
                "activa": edad is not None and edad <= get_settings().region_alive_minutes * 60,
                "sospechosa": r.name in (ultimo.get("sospechosas") or {}),
                "servicios": len(alcance[r.name]) if r.name in alcance else "todo el catálogo"}
        if r.name in v2:
            hb = v2[r.name]
            info["latido_s"] = int((now - aware(hb.last_heartbeat_at)).total_seconds()) if hb.last_heartbeat_at else None
            info["latido_estado"] = (hb.heartbeat or {}).get("estado")
            info["desfase_reloj_s"] = (hb.heartbeat or {}).get("desfase_reloj_s")
            info["rechazadas"] = hb.rejected or 0
        lista.append(info)
    redes = ultimo.get("redes") or []
    respaldo = respaldo_externo(now)
    problemas = list(base["problemas"])
    if len(redes) < 2:
        problemas.append("menos de 2 redes votan: no se puede confirmar «Caído» por sondas")
    if ultima_ingesta is None or now - ultima_ingesta > INGESTA_MAX_SILENCIO:
        problemas.append("no llegan mediciones nuevas")
    if errores:
        problemas.append("tareas con error: " + ", ".join(sorted(errores)))
    if respaldo and respaldo["viejo"]:
        problemas.append("la copia externa del respaldo está desactualizada")
    return {"listo": not problemas, "problemas": problemas, "base_de_datos": True,
            "motor": {"ultimo_calculo": base["ultimo_calculo"].isoformat() if base["ultimo_calculo"] else None,
                      "duracion_ms": ultimo.get("duracion_ms"), "redes_votando": redes,
                      "sondas_sospechosas": ultimo.get("sospechosas") or {},
                      "sondas_en_observacion": ultimo.get("observacion") or []},
            "ingesta": {"ultima_medicion": ultima_ingesta.isoformat() if ultima_ingesta else None},
            "sondas": lista, "tareas_con_error": sorted(errores), "respaldo_externo": respaldo}
