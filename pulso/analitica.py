"""Analítica de producto mínima y respetuosa: contadores diarios agregados, sin IP ni identificadores.

* Los eventos del navegador están en una lista blanca; la clave, cuando existe, es un slug del catálogo
  o un valor de una lista cerrada.
* "Personas que vuelven" se mide sin identificar a nadie: el navegador recuerda (en su propio
  almacenamiento) el último día en que usó el radar y envía "radar_retorno" si es otro día.
* Los contadores se acumulan en memoria y se escriben como mucho una vez por minuto, para que el tráfico
  público no compita con el motor por la base de datos.
"""
from __future__ import annotations

import re
import threading
import time
from collections import Counter
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from .models import EventoDiario

CHILE = ZoneInfo("America/Santiago")
# evento -> tipo de clave permitida: None (sin clave), "slug" o un conjunto cerrado.
EVENTOS_NAVEGADOR = {
    "favorito_agregado": "slug",
    "favorito_eliminado": "slug",
    "radar_visto": None,
    "radar_retorno": None,
    "alertas_vinculo_iniciado": None,
    "widget_generado": {"compacto", "tarjeta", "senal", "radar", "pagos", "aviso"},
    "widget_copiado": {"compacto", "tarjeta", "senal", "radar", "pagos", "aviso"},
    "docs_api_visita": None,
}
EVENTOS_SERVIDOR = {"api_v1", "api_v1_limite", "embed_vista", "embed_limite", "alertas_vinculo_creado",
                    "alertas_vinculo_completado", "alertas_suscripcion", "alertas_baja", "alertas_pausa"}
SLUG_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,79}")
HOST_RE = re.compile(r"[a-z0-9.-]{1,120}")
INTERVALO = 60

_lock = threading.Lock()
_pendientes: Counter = Counter()
_ultimo_volcado = time.monotonic()


def dia(ahora: datetime | None = None) -> str:
    return (ahora or datetime.now(CHILE)).astimezone(CHILE).strftime("%Y-%m-%d")


def clave_valida(evento: str, clave: str, slugs_activos: set[str] | None = None) -> str | None:
    """La clave normalizada si el evento la admite, o None si el evento/clave no es válido."""
    regla = EVENTOS_NAVEGADOR.get(evento, "servidor" if evento in EVENTOS_SERVIDOR else "invalido")
    if regla == "invalido":
        return None
    clave = (clave or "").strip().lower()[:120]
    if regla is None:
        return ""
    if regla == "slug":
        return clave if SLUG_RE.fullmatch(clave) and (slugs_activos is None or clave in slugs_activos) else None
    if isinstance(regla, set):
        return clave if clave in regla else None
    return clave if not clave or HOST_RE.fullmatch(clave) or SLUG_RE.fullmatch(clave) else None


def registrar(evento: str, clave: str = "", n: int = 1) -> None:
    with _lock:
        _pendientes[(dia(), evento, clave)] += n


def volcar(s: Session, forzar: bool = False) -> int:
    """Escribe los contadores pendientes en la base (como mucho una vez por INTERVALO)."""
    global _ultimo_volcado
    with _lock:
        if not _pendientes or (not forzar and time.monotonic() - _ultimo_volcado < INTERVALO):
            return 0
        lote = dict(_pendientes)
        _pendientes.clear()
        _ultimo_volcado = time.monotonic()
    for (d, evento, clave), n in lote.items():
        fila = s.get(EventoDiario, (d, evento, clave))
        if fila is None:
            s.add(EventoDiario(dia=d, evento=evento, clave=clave, n=n))
        else:
            fila.n += n
    s.flush()
    return len(lote)


def reiniciar() -> None:
    """Solo para pruebas."""
    global _ultimo_volcado
    with _lock:
        _pendientes.clear()
        _ultimo_volcado = time.monotonic()
