"""Endpoint de RUM: recibe una muestra anónima del navegador y devuelve agregados.

Reglas: mismo origen (o un origen autorizado), cuerpo pequeño, límite por conexión y ningún dato
personal. El navegador muestrea y envía una sola vez al salir; el servidor no guarda IP ni cookies.
"""
from __future__ import annotations

import json
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from .. import limites, rum
from ..config import get_settings
from ..db import get_db, session_scope, utcnow

router = APIRouter()
MAX_CUERPO = 4096


class Muestra(BaseModel):
    site: str = Field(default="isdown", max_length=40, pattern=r"^[a-z0-9][a-z0-9-]{0,39}$")
    route: str = Field(default="/", max_length=160)
    ttfb_ms: float | None = Field(default=None, ge=0, le=120_000)
    lcp_ms: float | None = Field(default=None, ge=0, le=120_000)
    inp_ms: float | None = Field(default=None, ge=0, le=120_000)
    cls: float | None = Field(default=None, ge=0, le=10)
    errores: int = Field(default=0, ge=0, le=1_000)
    recursos_fallidos: int = Field(default=0, ge=0, le=1_000)
    dispositivo: str = Field(default="otro", pattern=r"^(movil|escritorio|tablet|otro)$")
    conexion: str = Field(default="", max_length=20)


def _origen_ok(request: Request, site: str) -> bool:
    origen = (request.headers.get("origin") or "").strip()
    if not origen:
        return True  # sendBeacon puede omitirlo; el límite por conexión sigue aplicando
    host = (urlsplit(origen).hostname or "").lower()
    if site == "isdown":
        esperados = {(urlsplit(get_settings().public_url).hostname or "").lower(),
                     (request.url.hostname or "").lower()}
        return host in esperados
    return origen in get_settings().rum_origins


def _guardar(m: Muestra) -> None:
    with session_scope() as s:
        rum.guardar(s, site=m.site, route=m.route, ttfb_ms=m.ttfb_ms, lcp_ms=m.lcp_ms, inp_ms=m.inp_ms,
                    cls=m.cls, errores=m.errores, recursos_fallidos=m.recursos_fallidos,
                    dispositivo=m.dispositivo, conexion=m.conexion, now=utcnow())


@router.post("/api/rum", include_in_schema=False)
async def recibir(request: Request):
    cfg = get_settings()
    if not cfg.rum_enabled:
        return Response(status_code=404)
    cuerpo = await request.body()
    if len(cuerpo) > MAX_CUERPO:
        return JSONResponse({"ok": False, "error": "cuerpo demasiado grande"}, status_code=413)
    try:
        data = json.loads(cuerpo)
        m = Muestra.model_validate(data)
    except (ValueError, ValidationError):
        return JSONResponse({"ok": False, "error": "muestra inválida"}, status_code=422)
    if m.site not in cfg.rum_sites or not _origen_ok(request, m.site):
        return JSONResponse({"ok": False, "error": "sitio no autorizado"}, status_code=403)
    ok, restantes, reintento = limites.RUM.permitir(limites.cliente(request.client.host if request.client else None))
    if not ok:
        return JSONResponse({"ok": False, "error": "demasiadas muestras"}, status_code=429,
                            headers={"Retry-After": str(reintento)})
    await run_in_threadpool(_guardar, m)
    return Response(status_code=204, headers={"X-RateLimit-Remaining": str(restantes)})


@router.get("/api/rum/resumen")
def resumen(site: str = "isdown", horas: int = 24, db: Session = Depends(get_db)):
    """Agregado público por ruta. No expone muestras individuales."""
    cfg = get_settings()
    if site not in cfg.rum_sites:
        return JSONResponse({"error": "sitio no autorizado"}, status_code=404)
    return JSONResponse(rum.resumen(db, site=site, horas=max(1, min(horas, 168))),
                        headers={"Cache-Control": "no-store"})
