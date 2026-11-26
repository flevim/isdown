"""Resumen para la barra superior: lo único que conviene ver en todas las páginas.

Cuenta cuántos servicios están caídos o con problemas ahora, con el mismo criterio que la portada:
un estado solo vale si el motor lo calculó hace poco. Caché de 30 s (se consulta en cada página).
"""
from __future__ import annotations

import time

from sqlalchemy import select

from . import salud
from .config import get_settings
from .db import aware, session_scope, utcnow
from .models import Service, ServiceState

ALCANCE = ("CL", "global")  # la barra mira lo mismo que la portada: Chile y servicios globales
_cache: dict = {"t": -1e9, "v": None}


def texto(caidos: int, problemas: int) -> str:
    """«Todo funciona», «3 caídos», «3 caídos, 4 con problemas» o «4 con problemas»."""
    if not caidos and not problemas:
        return "Todo funciona"
    partes = []
    if caidos:
        partes.append(f"{caidos} caído{'s' if caidos != 1 else ''}")
    if problemas:
        partes.append(f"{problemas} con problemas")
    return ", ".join(partes)


def partes(caidos: int, problemas: int) -> tuple[str, str]:
    """(lo más grave, el resto): «3 caídos» y «, 4 con problemas». El resto se oculta si falta espacio."""
    completo = texto(caidos, problemas)
    if caidos and problemas:
        principal = texto(caidos, 0)
        return principal, completo[len(principal):]
    return completo, ""


def calcular() -> dict | None:
    """None si el motor no tiene estados recientes (no se afirma nada)."""
    ahora = utcnow()
    with session_scope() as s:
        filas = s.execute(select(ServiceState.state, ServiceState.updated_at).join(
            Service, Service.id == ServiceState.service_id).where(Service.active.is_(True), Service.country.in_(ALCANCE))).all()
    vigentes = [estado for estado, actualizado in filas if ahora - aware(actualizado) <= salud.MOTOR_MAX_SILENCIO]
    if not vigentes:
        return None
    caidos = sum(e == "caido" for e in vigentes)
    problemas = sum(e in ("problemas", "degradado") for e in vigentes)
    principal = partes(caidos, problemas)[0]
    return {"caidos": caidos, "problemas": problemas, "texto": texto(caidos, problemas),
            "principal": principal,
            "tono": "down" if caidos else "warn" if problemas else "up",
            "url": "/incidentes" if (caidos or problemas) else "/"}


def actual() -> dict | None:
    ttl = 0 if get_settings().env == "pruebas" else 30
    if time.monotonic() - _cache["t"] < ttl:
        return _cache["v"]
    valor = calcular()
    _cache.update(t=time.monotonic(), v=valor)
    return valor
