"""Producto en autoservicio: Mi radar, alertas por Telegram, widgets embebibles y API pública v1.

Todo lee el estado ya calculado (pulso/publico.py): el tráfico público nunca dispara mediciones,
incidentes ni avisos. Ver docs/producto.md.
"""
from __future__ import annotations

import hashlib
import re
import secrets
from datetime import timedelta
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Request
from starlette.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import analitica, avisos, catalog, limites, publico
from ..config import get_settings
from ..db import aware, get_db, session_scope, utcnow
from ..models import Incident, Service, TelegramLink

router = APIRouter()
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,79}$")
MAX_RADAR = 30
VARIANTES = {"compacto": (320, 120), "tarjeta": (360, 210)}
TEMAS = {"auto", "claro", "oscuro"}
ANCHOS = {"estrecho": 0.85, "normal": 1.0, "ancho": 1.25}
VINCULO_TTL = timedelta(minutes=15)
NO_STORE = {"Cache-Control": "no-store"}


def _templates():
    from .app import templates

    return templates


def _ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def _error(status: int, codigo: str, mensaje: str, headers: dict | None = None) -> JSONResponse:
    return JSONResponse({"error": {"codigo": codigo, "mensaje": mensaje}}, status_code=status,
                        headers={"Cache-Control": "no-store", **(headers or {})})


def _mismo_sitio(request: Request) -> bool:
    origin = request.headers.get("origin") or ""
    return urlsplit(origin).netloc == urlsplit(get_settings().public_url).netloc


def _volcar_analitica() -> None:
    try:
        with session_scope() as s:
            analitica.volcar(s)
    except Exception:  # la analítica nunca debe romper una respuesta
        pass


# ------------------------------------------------------------------ Mi radar
@router.get("/favoritos", include_in_schema=False)
def favoritos() -> RedirectResponse:
    return RedirectResponse("/mi-radar", status_code=301)


@router.get("/mi-radar", response_class=HTMLResponse, include_in_schema=False)
def mi_radar(request: Request):
    cfg = get_settings()
    alertas = cfg.public_alerts and bool(avisos.bot_username())
    return _templates().TemplateResponse(request, "mi_radar.html", {"noindex": True, "alertas": alertas,
                                                                    "max_radar": MAX_RADAR})


def _slugs(texto: str, maximo: int) -> list[str]:
    vistos, out = set(), []
    for parte in (texto or "").split(","):
        slug = parte.strip().lower()
        if SLUG_RE.match(slug) and slug not in vistos:
            vistos.add(slug)
            out.append(slug)
        if len(out) >= maximo:
            break
    return out


@router.get("/api/v1/radar", tags=["API pública v1"], summary="Estado de una lista de servicios (Mi radar)")
def api_radar(request: Request, servicios: str = "", db: Session = Depends(get_db)):
    """Estado público de hasta 30 servicios, en el orden pedido. `servicios` = slugs separados por coma."""
    ok, restantes, reintento = limites.API.permitir(limites.cliente(_ip(request)))
    if not ok:
        analitica.registrar("api_v1_limite", "radar")
        return _error(429, "limite", "Demasiadas solicitudes. Intenta en un minuto.", {"Retry-After": str(reintento)})
    slugs = _slugs(servicios, MAX_RADAR)
    filas = {svc.slug: svc for svc in db.scalars(select(Service).where(Service.slug.in_(slugs), Service.active.is_(True)))}
    datos = publico.resumen(db, list(filas.values()), utcnow())
    analitica.registrar("api_v1", "radar")
    return JSONResponse(publico.iso({
        "servicios": [datos[filas[s].id] for s in slugs if s in filas],
        "no_encontrados": [s for s in slugs if s not in filas],
    }), headers={"Cache-Control": "no-store", "X-RateLimit-Remaining": str(restantes)})


# ------------------------------------------------------------------ analítica anónima
class Evento(BaseModel):
    evento: str = Field(max_length=40)
    clave: str = Field(default="", max_length=120)


@router.post("/api/eventos", include_in_schema=False)
async def eventos(request: Request):
    # Solo leer la petición es asíncrono; la base va al grupo de hilos (nunca bloquear el bucle).
    if not _mismo_sitio(request):
        return _error(403, "origen", "Origen no permitido.")
    ok, _, _ = limites.EVENTOS.permitir(limites.cliente(_ip(request)))
    if not ok:
        return Response(status_code=204)
    try:
        ev = Evento.model_validate_json((await request.body())[:1024])
    except ValidationError:
        return _error(422, "invalido", "Evento no válido.")
    return await run_in_threadpool(_guardar_evento, ev)


def _guardar_evento(ev: Evento) -> Response:
    with session_scope() as db:
        return _guardar_evento_db(db, ev)


def _guardar_evento_db(db: Session, ev: Evento) -> Response:
    activos = None
    if analitica.EVENTOS_NAVEGADOR.get(ev.evento) == "slug":
        activos = set(db.scalars(select(Service.slug).where(Service.active.is_(True))))
    clave = analitica.clave_valida(ev.evento, ev.clave, activos)
    if clave is None or ev.evento not in analitica.EVENTOS_NAVEGADOR:
        return _error(422, "invalido", "Evento no válido.")
    analitica.registrar(ev.evento, clave)
    analitica.volcar(db)
    return Response(status_code=204)


# ------------------------------------------------------------------ alertas en autoservicio
class Vinculo(BaseModel):
    servicios: list[str] = Field(min_length=1, max_length=MAX_RADAR)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


@router.post("/api/alertas/vinculo", include_in_schema=False)
async def crear_vinculo(request: Request):
    """Crea un enlace de un solo uso al bot. El chat lo identifica Telegram, nunca el navegador."""
    cfg = get_settings()
    bot = avisos.bot_username()
    if not (cfg.public_alerts and bot):
        return _error(404, "desactivado", "Las alertas por Telegram aún no están disponibles.")
    if not _mismo_sitio(request):
        return _error(403, "origen", "Origen no permitido.")
    ok, _, reintento = limites.VINCULOS.permitir(limites.cliente(_ip(request)))
    if not ok:
        return _error(429, "limite", "Demasiados intentos. Espera un minuto.", {"Retry-After": str(reintento)})
    try:
        data = Vinculo.model_validate_json((await request.body())[:4096])
    except ValidationError:
        return _error(422, "invalido", "Elige entre 1 y 30 servicios.")
    return await run_in_threadpool(_crear_vinculo, data, bot)


def _crear_vinculo(data: Vinculo, bot: str) -> JSONResponse:
    with session_scope() as db:
        return _crear_vinculo_db(db, data, bot)


def _crear_vinculo_db(db: Session, data: Vinculo, bot: str) -> JSONResponse:
    slugs = _slugs(",".join(data.servicios), MAX_RADAR)
    ids = list(db.scalars(select(Service.id).where(Service.slug.in_(slugs), Service.active.is_(True))))
    if not ids:
        return _error(422, "invalido", "Ninguno de esos servicios existe.")
    token = secrets.token_urlsafe(24)  # 32 caracteres; Telegram admite hasta 64 en /start
    now = utcnow()
    db.add(TelegramLink(token_hash=hash_token(token), service_ids=ids, created_at=now, expires_at=now + VINCULO_TTL))
    analitica.registrar("alertas_vinculo_creado")
    return JSONResponse({"url": f"https://t.me/{bot}?start=v_{token}", "expira_en_s": int(VINCULO_TTL.total_seconds()),
                         "servicios": len(ids)}, headers=NO_STORE)


# ------------------------------------------------------------------ widgets
@router.get("/embed/{slug}", response_class=HTMLResponse, include_in_schema=False)
def embed(request: Request, slug: str, v: str = "compacto", tema: str = "auto", db: Session = Depends(get_db)):
    if v not in VARIANTES or tema not in TEMAS or not SLUG_RE.match(slug):
        return _embed_error(request, "Parámetros no válidos.", 400)
    ok, _, reintento = limites.EMBED.permitir(limites.cliente(_ip(request)))
    if not ok:
        analitica.registrar("embed_limite")
        return _embed_error(request, "Demasiadas solicitudes.", 429, {"Retry-After": str(reintento)})
    clave = f"embed|{slug}"
    estado = limites.CACHE.obtener(clave)
    if estado is None:
        svc = db.scalar(select(Service).where(Service.slug == slug, Service.active.is_(True)))
        if svc is None:
            return _embed_error(request, "Servicio no encontrado.", 404)
        estado = publico.resumen(db, [svc], utcnow())[svc.id]
        limites.CACHE.guardar(clave, estado)
    host = (urlsplit(request.headers.get("referer") or "").hostname or "directo").lower()[:120]
    analitica.registrar("embed_vista", host)
    _volcar_analitica()
    resp = _templates().TemplateResponse(request, "embed.html", {"e": estado, "v": v, "tema": tema,
                                                                 "PUBLIC": get_settings().public_url.rstrip("/")})
    return _cabeceras_embed(resp, max_age=60)


def _cabeceras_embed(resp: Response, max_age: int) -> Response:
    # Solo estas rutas se pueden mostrar dentro de otros sitios. Sin scripts, sin formularios.
    resp.headers["Content-Security-Policy"] = ("default-src 'none'; style-src 'self'; img-src 'self' data:; "
                                               "frame-ancestors *; base-uri 'none'; form-action 'none'")
    resp.headers["Cache-Control"] = f"public, max-age={max_age}"
    resp.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return resp


def _embed_error(request: Request, mensaje: str, status: int, headers: dict | None = None) -> Response:
    resp = _templates().TemplateResponse(request, "embed.html", {"error": mensaje, "v": "compacto", "tema": "auto",
                                                                 "PUBLIC": get_settings().public_url.rstrip("/")},
                                         status_code=status)
    for k, val in (headers or {}).items():
        resp.headers[k] = val
    return _cabeceras_embed(resp, max_age=30)


@router.get("/widgets", response_class=HTMLResponse, include_in_schema=False)
def widgets(request: Request):
    return _templates().TemplateResponse(request, "widgets.html", {
        "VARIANTES": VARIANTES, "ANCHOS": ANCHOS, "PUBLIC": get_settings().public_url.rstrip("/")})


@router.get("/desarrolladores", response_class=HTMLResponse, include_in_schema=False)
def desarrolladores(request: Request):
    return _templates().TemplateResponse(request, "desarrolladores.html", {
        "PUBLIC": get_settings().public_url.rstrip("/"), "limite": limites.API.por_minuto})


# ------------------------------------------------------------------ API pública v1
def _limite_api(request: Request, nombre: str) -> JSONResponse | None:
    ok, restantes, reintento = limites.API.permitir(limites.cliente(_ip(request)))
    request.state.restantes = restantes
    if not ok:
        analitica.registrar("api_v1_limite", nombre)
        return _error(429, "limite", f"Límite de {limites.API.por_minuto} solicitudes por minuto. Intenta de nuevo.",
                      {"Retry-After": str(reintento)})
    analitica.registrar("api_v1", nombre)
    return None


def _json_v1(request: Request, datos, max_age: int = 30) -> JSONResponse:
    _volcar_analitica()
    return JSONResponse(publico.iso(datos), headers={
        "Cache-Control": f"public, max-age={max_age}", "Access-Control-Allow-Origin": "*",
        "X-RateLimit-Limit": str(limites.API.por_minuto),
        "X-RateLimit-Remaining": str(getattr(request.state, "restantes", 0))})


@router.get("/api/v1/servicios", tags=["API pública v1"], summary="Lista paginada de servicios con su estado")
def v1_servicios(request: Request, pais: str = "", categoria: str = "", estado: str = "", pagina: int = 1,
                 por_pagina: int = 50, db: Session = Depends(get_db)):
    """Filtros opcionales: `pais` (CL, AR, MX, PE, CO, BR, global), `categoria` (nombre exacto) y `estado`
    (responde, incidente, parcial, mantenimiento, sin_datos). `por_pagina` máximo 100."""
    if (bloqueo := _limite_api(request, "servicios")):
        return bloqueo
    if pais and pais not in catalog.COUNTRIES:
        return _error(422, "parametro", "pais no válido.")
    if categoria and categoria not in catalog.CATEGORIES:
        return _error(422, "parametro", "categoria no válida.")
    if estado and estado not in publico.TEXTO_CATEGORIA:
        return _error(422, "parametro", "estado no válido.")
    if not (1 <= por_pagina <= 100) or not (1 <= pagina <= 1000):
        return _error(422, "parametro", "pagina debe ser ≥ 1 y por_pagina entre 1 y 100.")
    clave = f"v1|lista|{pais}|{categoria}"
    todos = limites.CACHE.obtener(clave)
    if todos is None:
        q = select(Service).where(Service.active.is_(True)).order_by(Service.name)
        if pais:
            q = q.where(Service.country == pais)
        if categoria:
            q = q.where(Service.category == categoria)
        svcs = list(db.scalars(q))
        resumen = publico.resumen(db, svcs, utcnow())
        todos = [resumen[s.id] for s in svcs]
        limites.CACHE.guardar(clave, todos)
    filtrados = [x for x in todos if not estado or x["categoria"] == estado]
    inicio = (pagina - 1) * por_pagina
    return _json_v1(request, {"servicios": filtrados[inicio:inicio + por_pagina], "pagina": pagina,
                              "por_pagina": por_pagina, "total": len(filtrados),
                              "siguiente": pagina + 1 if inicio + por_pagina < len(filtrados) else None})


@router.get("/api/v1/servicios/{slug}", tags=["API pública v1"], summary="Estado y evidencia de un servicio")
def v1_servicio(request: Request, slug: str, db: Session = Depends(get_db)):
    if (bloqueo := _limite_api(request, "servicio")):
        return bloqueo
    if not SLUG_RE.match(slug):
        return _error(422, "parametro", "slug no válido.")
    clave = f"v1|servicio|{slug}"
    datos = limites.CACHE.obtener(clave)
    if datos is None:
        svc = db.scalar(select(Service).where(Service.slug == slug, Service.active.is_(True)))
        if svc is None:
            return _error(404, "no_encontrado", "Servicio no encontrado.")
        datos = publico.resumen(db, [svc], utcnow())[svc.id]
        limites.CACHE.guardar(clave, datos)
    return _json_v1(request, datos)


@router.get("/api/v1/servicios/{slug}/incidentes", tags=["API pública v1"], summary="Incidentes de un servicio")
def v1_incidentes(request: Request, slug: str, pagina: int = 1, por_pagina: int = 20, db: Session = Depends(get_db)):
    """Incidentes del más reciente al más antiguo. `por_pagina` máximo 50."""
    if (bloqueo := _limite_api(request, "incidentes")):
        return bloqueo
    if not SLUG_RE.match(slug) or not (1 <= por_pagina <= 50) or not (1 <= pagina <= 200):
        return _error(422, "parametro", "Parámetros no válidos (por_pagina entre 1 y 50).")
    svc = db.scalar(select(Service).where(Service.slug == slug, Service.active.is_(True)))
    if svc is None:
        return _error(404, "no_encontrado", "Servicio no encontrado.")
    total = db.scalar(select(func.count()).select_from(Incident).where(Incident.service_id == svc.id)) or 0
    filas = db.scalars(select(Incident).where(Incident.service_id == svc.id).order_by(Incident.started_at.desc())
                       .offset((pagina - 1) * por_pagina).limit(por_pagina))
    from ..incidentes import recuperacion

    base = get_settings().public_url.rstrip("/")
    items = [{"id": i.id, "alcance": "pagos" if i.scope == "pagos" else "sitio", "peor_estado": i.peak_state,
              "inicio": aware(i.started_at), "recuperacion_observada": recuperacion(i),
              "cierre": aware(i.ended_at) if i.ended_at else None, "en_curso": i.ended_at is None,
              "confirmado": i.alert_ready_at is not None, "resumen": (i.summary or "")[:300],
              "url": f"{base}/incidentes/{i.id}"} for i in filas]
    return _json_v1(request, {"servicio": slug, "incidentes": items, "pagina": pagina, "por_pagina": por_pagina,
                              "total": total, "siguiente": pagina + 1 if pagina * por_pagina < total else None})
