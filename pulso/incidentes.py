"""Tiempos de un incidente y compatibilidad con registros anteriores."""
from datetime import datetime

from .db import aware
from .models import Incident


def recuperacion(inc: Incident) -> datetime | None:
    if inc.recovered_at:
        return aware(inc.recovered_at)
    if inc.ended_at:
        for hito in reversed(inc.timeline or []):
            if hito.get("tipo") != "recupera":
                continue
            try:
                fecha = aware(datetime.fromisoformat(hito["ts"]))
            except (KeyError, TypeError, ValueError):
                continue
            if aware(inc.started_at) <= fecha <= aware(inc.ended_at):
                return fecha
    return None


def duracion(inc: Incident) -> str:
    vuelta = recuperacion(inc)
    if vuelta is None:
        return "Sin duración verificada"
    segundos = int((vuelta - aware(inc.started_at)).total_seconds())
    return f"{segundos // 60} min" if segundos >= 60 else "Menos de 1 min"
