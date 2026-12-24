"""RUM: experiencia real de visitantes, sin cookies, IP ni identificadores.

El navegador muestrea (por omisión 5 %), envía una sola muestra al salir de la página y el servidor
guarda solo ruta, tiempos y contadores. No se guarda la URL completa ni el user-agent. Sirve para
corroborar lo que ven las sondas y para detectar fallas que solo sufren las personas.
"""
from __future__ import annotations

import math
import re
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from .db import utcnow
from .models import RumSample

ROUTE_RE = re.compile(r"^/[A-Za-z0-9/_.~%+-]{0,159}$")
SITE_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")


def ruta_limpia(valor: str | None) -> str:
    ruta = (valor or "/").split("?", 1)[0].split("#", 1)[0]
    if not ruta.startswith("/"):
        ruta = "/" + ruta
    ruta = re.sub(r"[\x00-\x1f\x7f]", "", ruta)[:160]
    return ruta if ROUTE_RE.fullmatch(ruta) else "/"


def guardar(s: Session, *, site: str, route: str, ttfb_ms: float | None, lcp_ms: float | None,
            inp_ms: float | None, cls: float | None, errores: int, recursos_fallidos: int,
            dispositivo: str, conexion: str, now: datetime) -> RumSample:
    fila = RumSample(ts=now, site=site, route=ruta_limpia(route), ttfb_ms=ttfb_ms, lcp_ms=lcp_ms,
                     inp_ms=inp_ms, cls=cls, errores=errores, recursos_fallidos=recursos_fallidos,
                     dispositivo=dispositivo, conexion=conexion[:20])
    s.add(fila)
    return fila


def _pct(valores: list[float], p: float) -> float | None:
    if not valores:
        return None
    orden = sorted(valores)
    k = max(0, min(len(orden) - 1, math.ceil(p * len(orden)) - 1))
    return round(orden[k], 1)


def resumen(s: Session, *, site: str = "isdown", horas: int = 24, limite: int = 10_000) -> dict:
    """Agregado por ruta: muestras, p50/p95 de TTFB y LCP, errores y recursos fallidos."""
    now = utcnow()
    desde = now - timedelta(hours=max(1, min(horas, 168)))
    filas = list(s.scalars(select(RumSample).where(RumSample.site == site, RumSample.ts >= desde)
                           .order_by(RumSample.ts.desc()).limit(limite)))
    por_ruta: dict[str, list[RumSample]] = {}
    for f in filas:
        por_ruta.setdefault(f.route, []).append(f)
    out = []
    for ruta, datos in por_ruta.items():
        ttfb = [f.ttfb_ms for f in datos if f.ttfb_ms is not None]
        lcp = [f.lcp_ms for f in datos if f.lcp_ms is not None]
        errores = sum(f.errores for f in datos)
        recursos = sum(f.recursos_fallidos for f in datos)
        out.append({"ruta": ruta, "muestras": len(datos),
                    "ttfb_p50_ms": _pct(ttfb, 0.50), "ttfb_p95_ms": _pct(ttfb, 0.95),
                    "lcp_p50_ms": _pct(lcp, 0.50), "lcp_p95_ms": _pct(lcp, 0.95),
                    "errores_js": errores, "recursos_fallidos": recursos,
                    "tasa_error": round((errores + recursos) / max(1, len(datos)), 3)})
    out.sort(key=lambda x: (-x["muestras"], x["ruta"]))
    return {"site": site, "horas": horas, "muestras": len(filas), "rutas": out[:100]}
