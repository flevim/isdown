"""Panel de administración del catálogo: /admin

Un solo operador, con contraseña (hash scrypt en PULSO_ADMIN_PASSWORD_HASH). Sin la variable, el
panel no existe (404). Seguridad:
* sesión en cookie firmada con HMAC (PULSO_SECRET_KEY), HttpOnly, SameSite=Strict, 8 h;
* token CSRF por sesión en cada formulario, y la cabecera Origin debe ser la del propio sitio;
* 5 intentos de ingreso cada 5 minutos por conexión;
* las páginas del panel no se indexan (robots.txt y meta noindex).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import secrets
import time
from collections import defaultdict, deque
from urllib.parse import parse_qs, urlencode, urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool
from datetime import datetime, timedelta

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from .. import catalog, piloto_pagos
from ..avisos_tempranos import CHILE
from ..config import get_settings
from ..db import get_db, utcnow
from ..models import Correction, PaymentNoticeObservation, PilotPaymentSignal, Report, Service, ServiceState

log = logging.getLogger("pulso.admin")
router = APIRouter(prefix="/admin")
COOKIE = "pulso_admin"
SESSION_SECONDS = 8 * 3600
_attempts: dict[str, deque] = defaultdict(deque)


# ------------------------------------------------------------------ contraseñas
def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    n, r, p = 2 ** 15, 8, 1
    dk = hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, maxmem=64 * 1024 * 1024, dklen=32)
    # Separador ":" (no "$"): docker compose interpreta "$" dentro de .env como variables.
    return f"scrypt:{n}:{r}:{p}:{base64.b64encode(salt).decode()}:{base64.b64encode(dk).decode()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt, dk = stored.replace("$", ":").split(":")
        if algo != "scrypt":
            return False
        calc = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p),
                              maxmem=64 * 1024 * 1024, dklen=32)
        return hmac.compare_digest(calc, base64.b64decode(dk))
    except (ValueError, TypeError):
        return False


# ------------------------------------------------------------------ sesión firmada
def _sign(payload: bytes) -> str:
    return hmac.new(get_settings().secret_key.encode(), payload, "sha256").hexdigest()


def make_session() -> tuple[str, str]:
    csrf = secrets.token_urlsafe(24)
    payload = base64.urlsafe_b64encode(json.dumps({"exp": int(time.time()) + SESSION_SECONDS, "csrf": csrf}).encode())
    return f"{payload.decode()}.{_sign(payload)}", csrf


def read_session(request: Request) -> dict | None:
    raw = request.cookies.get(COOKIE, "")
    if "." not in raw:
        return None
    payload, sig = raw.rsplit(".", 1)
    if not hmac.compare_digest(_sign(payload.encode()), sig):
        return None
    try:
        data = json.loads(base64.urlsafe_b64decode(payload.encode()))
    except ValueError:
        return None
    return data if data.get("exp", 0) > time.time() else None


def enabled() -> None:
    if not get_settings().admin_password_hash:
        raise HTTPException(404, "No encontrado")


def require_admin(request: Request) -> dict:
    enabled()
    sess = read_session(request)
    if sess is None:
        raise HTTPException(303, headers={"Location": "/admin/ingresar"})
    return sess


async def read_form(request: Request, sess: dict | None = None) -> dict[str, str]:
    """Formulario urlencoded con verificación de origen y (si hay sesión) del token CSRF."""
    origin = request.headers.get("origin") or request.headers.get("referer") or ""
    if urlsplit(origin).netloc != urlsplit(get_settings().public_url).netloc:
        raise HTTPException(403, "Origen no permitido.")
    body = (await request.body())[:20_000].decode("utf-8", "replace")
    form = {k: v[0] for k, v in parse_qs(body, keep_blank_values=True).items()}
    if sess is not None and not hmac.compare_digest(form.get("csrf", ""), sess.get("csrf", "")):
        raise HTTPException(403, "El formulario expiró. Vuelve a cargar la página.")
    return form


def _limit(request: Request) -> bool:
    ip = request.client.host if request.client else "?"
    q, now = _attempts[ip], time.monotonic()
    while q and now - q[0] > 300:
        q.popleft()
    if len(q) >= 5:
        return False
    q.append(now)
    return True


def _templates():
    from .app import templates

    return templates


def _page(request: Request, name: str, ctx: dict, status: int = 200) -> HTMLResponse:
    r = _templates().TemplateResponse(request, name, {**ctx, "noindex": True}, status_code=status)
    r.headers["Cache-Control"] = "no-store"
    return r


# ------------------------------------------------------------------ rutas
@router.get("/ingresar", response_class=HTMLResponse)
def login_form(request: Request):
    enabled()
    return _page(request, "admin_login.html", {"error": None})


@router.post("/ingresar")
async def login(request: Request):
    enabled()
    form = await read_form(request)
    if not _limit(request):
        return _page(request, "admin_login.html", {"error": "Demasiados intentos. Espera unos minutos."}, 429)
    # scrypt usa CPU a propósito: fuera del bucle de eventos para no congelar la web.
    if not await run_in_threadpool(verify_password, form.get("clave", ""), get_settings().admin_password_hash):
        log.warning("ingreso fallido al panel desde %s", request.client.host if request.client else "?")
        return _page(request, "admin_login.html", {"error": "Contraseña incorrecta."}, 401)
    token, _ = make_session()
    r = RedirectResponse("/admin", status_code=303)
    r.set_cookie(COOKIE, token, max_age=SESSION_SECONDS, httponly=True, samesite="strict",
                 secure=get_settings().cookie_secure, path="/admin")
    log.info("ingreso al panel")
    return r


@router.post("/salir")
async def logout(request: Request, sess: dict = Depends(require_admin)):
    await read_form(request, sess)
    r = RedirectResponse("/admin/ingresar", status_code=303)
    r.delete_cookie(COOKIE, path="/admin")
    return r


@router.get("", response_class=HTMLResponse)
def lista(request: Request, q: str = "", pais: str = "", cat: str = "", sess: dict = Depends(require_admin),
          db: Session = Depends(get_db)):
    rows = db.execute(select(Service, ServiceState).outerjoin(ServiceState, ServiceState.service_id == Service.id)
                      .order_by(Service.active.desc(), Service.category, Service.name)).all()
    nq = q.strip().lower()
    if nq:
        rows = [r for r in rows if nq in r[0].name.lower() or nq in r[0].slug or nq in r[0].url]
    if pais:
        rows = [r for r in rows if r[0].country == pais]
    if cat:
        rows = [r for r in rows if r[0].category == cat]
    return _page(request, "admin_list.html", {"rows": rows, "q": q, "pais": pais, "cat": cat, "csrf": sess["csrf"],
                                              "CATEGORIES": catalog.CATEGORIES, "COUNTRIES": catalog.COUNTRIES,
                                              "total": db.query(Service).filter(Service.active.is_(True)).count()})


def _form_ctx(svc: Service | None, values: dict, error: str | None, sess: dict) -> dict:
    return {"svc": svc, "v": values, "error": error, "csrf": sess["csrf"], "CATEGORIES": catalog.CATEGORIES,
            "COUNTRIES": catalog.COUNTRIES}


def _values_from(svc: Service) -> dict:
    return {"slug": svc.slug, "nombre": svc.name, "categoria": svc.category, "pais": svc.country, "url": svc.url,
            "estado_oficial": svc.statuspage or "", "proveedor": svc.provider_key or "",
            "alias": ", ".join(svc.aliases or []), "asn": ", ".join(str(a) for a in svc.asns or []),
            "activo": "1" if svc.active else ""}


def _to_item(form: dict) -> dict:
    asns = []
    for part in form.get("asn", "").replace(" ", "").split(","):
        if part:
            if not part.isdigit():
                raise catalog.CatalogError("ASN debe ser una lista de números separados por coma")
            asns.append(int(part))
    return {"slug": form.get("slug", ""), "nombre": form.get("nombre", ""), "categoria": form.get("categoria", ""),
            "pais": form.get("pais", "global"), "url": form.get("url", ""), "estado_oficial": form.get("estado_oficial", ""),
            "proveedor": form.get("proveedor", ""), "alias": [a for a in form.get("alias", "").split(",") if a.strip()],
            "asn": asns}


@router.get("/servicios/nuevo", response_class=HTMLResponse)
def nuevo_form(request: Request, sess: dict = Depends(require_admin)):
    return _page(request, "admin_form.html", _form_ctx(None, {"pais": "CL", "activo": "1"}, None, sess))


@router.post("/servicios/nuevo")
async def nuevo(request: Request, sess: dict = Depends(require_admin), db: Session = Depends(get_db)):
    form = await read_form(request, sess)
    return await run_in_threadpool(_nuevo, request, form, sess, db)


def _nuevo(request: Request, form: dict, sess: dict, db: Session):
    try:
        item = catalog.validate(_to_item(form))
        if form.get("categoria") not in catalog.CATEGORIES:
            raise catalog.CatalogError("Elige una categoría de la lista")
        if db.scalar(select(Service.id).where(Service.slug == item["slug"])):
            raise catalog.CatalogError(f"Ya existe un servicio con el identificador «{item['slug']}»")
    except catalog.CatalogError as exc:
        return _page(request, "admin_form.html", _form_ctx(None, form, str(exc), sess), 422)
    svc = Service(**item, active=form.get("activo") == "1", edited_by_admin=True)
    db.add(svc)
    db.flush()
    log.info("servicio creado en el panel: %s", svc.slug)
    return RedirectResponse("/admin?" + urlencode({"q": svc.slug}), status_code=303)


@router.get("/servicios/{sid}", response_class=HTMLResponse)
def editar_form(request: Request, sid: int, sess: dict = Depends(require_admin), db: Session = Depends(get_db)):
    svc = db.get(Service, sid)
    if svc is None:
        raise HTTPException(404, "No encontrado")
    return _page(request, "admin_form.html", _form_ctx(svc, _values_from(svc), None, sess))


@router.post("/servicios/{sid}")
async def editar(request: Request, sid: int, sess: dict = Depends(require_admin), db: Session = Depends(get_db)):
    form = await read_form(request, sess)
    return await run_in_threadpool(_editar, request, sid, form, sess, db)


def _editar(request: Request, sid: int, form: dict, sess: dict, db: Session):
    svc = db.get(Service, sid)
    if svc is None:
        raise HTTPException(404, "No encontrado")
    form["slug"] = svc.slug  # el identificador no cambia: lo usan las URL públicas
    try:
        item = catalog.validate(_to_item(form))
        if form.get("categoria") not in catalog.CATEGORIES:
            raise catalog.CatalogError("Elige una categoría de la lista")
    except catalog.CatalogError as exc:
        return _page(request, "admin_form.html", _form_ctx(svc, form, str(exc), sess), 422)
    for k, v in item.items():
        setattr(svc, k, v)
    svc.active = form.get("activo") == "1"
    svc.edited_by_admin = True
    log.info("servicio editado en el panel: %s", svc.slug)
    return RedirectResponse("/admin?" + urlencode({"q": svc.slug}), status_code=303)


# ------------------------------------------------------------------ textos de «Otro problema»
@router.get("/reportes", response_class=HTMLResponse)
def textos(request: Request, sess: dict = Depends(require_admin), db: Session = Depends(get_db)):
    """Lo que escribieron las personas en «Otro problema» (últimos 7 días). Nunca se publica."""
    rows = db.execute(select(Report, Service).join(Service, Service.id == Report.service_id)
                      .where(Report.texto.is_not(None), Report.ts >= utcnow() - timedelta(days=7))
                      .order_by(Report.ts.desc()).limit(300)).all()
    corrections = db.execute(select(Correction, Service).outerjoin(Service, Service.id == Correction.service_id)
                             .order_by(Correction.ts.desc()).limit(300)).all()
    return _page(request, "admin_reportes.html", {"rows": rows, "corrections": corrections, "csrf": sess["csrf"]})


@router.post("/correcciones/{correction_id}/borrar")
async def borrar_correccion(request: Request, correction_id: int, sess: dict = Depends(require_admin),
                           db: Session = Depends(get_db)):
    await read_form(request, sess)
    if 0 < correction_id <= 2_147_483_647:
        await run_in_threadpool(db.execute, delete(Correction).where(Correction.id == correction_id))
    return RedirectResponse("/admin/reportes#correcciones", status_code=303)


@router.get("/piloto-pagos", response_class=HTMLResponse)
def ver_piloto_pagos(request: Request, hasta: str = "", comparar: str = "", _sess: dict = Depends(require_admin),
                     db: Session = Depends(get_db)):
    ahora = utcnow()

    def interpretar(valor: str) -> datetime:
        fecha = datetime.fromisoformat(valor)
        return fecha.replace(tzinfo=CHILE) if fecha.tzinfo is None else fecha

    try:
        fin = piloto_pagos.fin_de_bloque(interpretar(hasta) if hasta else ahora - timedelta(minutes=1))
        referencia = piloto_pagos.fin_de_bloque(interpretar(comparar)) if comparar else None
        if fin > ahora or (referencia and referencia > fin - timedelta(minutes=15)):
            raise ValueError
    except (OverflowError, ValueError) as exc:
        raise HTTPException(422, "Elige una fecha pasada y una referencia que termine al menos 15 minutos antes") from exc
    avisos = db.scalars(select(PaymentNoticeObservation).order_by(PaymentNoticeObservation.first_seen_at.desc())
                        .limit(20)).all()
    senales = db.scalars(select(PilotPaymentSignal).order_by(PilotPaymentSignal.detected_at.desc()).limit(20)).all()
    return _page(request, "admin_piloto_pagos.html", {
        "fin": fin, "inicio": fin - timedelta(minutes=15), "hasta": fin.astimezone(CHILE).strftime("%Y-%m-%dT%H:%M"),
        "comparar": comparar, "operaciones": piloto_pagos.diagnosticar(db, fin, referencia),
        "avisos": avisos, "senales": senales, "etapas": piloto_pagos.ETAPAS,
    })


@router.post("/reportes/{rid}/borrar")
async def borrar_texto(request: Request, rid: int, sess: dict = Depends(require_admin), db: Session = Depends(get_db)):
    await read_form(request, sess)
    await run_in_threadpool(db.execute, update(Report).where(Report.id == rid).values(texto=None))  # sigue contando
    return RedirectResponse("/admin/reportes", status_code=303)


# ------------------------------------------------------------------ métricas de producto (agregadas y anónimas)
@router.get("/metricas", response_class=HTMLResponse)
def metricas(request: Request, sess: dict = Depends(require_admin), db: Session = Depends(get_db)):
    from collections import defaultdict as _dd

    from sqlalchemy import func as _func

    from .. import analitica
    from ..models import EventoDiario, TelegramChat, TelegramFollow

    analitica.volcar(db, forzar=True)
    desde = (utcnow() - timedelta(days=30)).strftime("%Y-%m-%d")
    filas = db.execute(select(EventoDiario.evento, EventoDiario.clave, _func.sum(EventoDiario.n))
                       .where(EventoDiario.dia >= desde).group_by(EventoDiario.evento, EventoDiario.clave)).all()
    totales, por_clave = _dd(int), _dd(lambda: _dd(int))
    for evento, clave, n in filas:
        totales[evento] += n
        por_clave[evento][clave] += n
    favoritos = {k: por_clave["favorito_agregado"][k] - por_clave["favorito_eliminado"].get(k, 0)
                 for k in por_clave["favorito_agregado"]}
    dias = db.execute(select(EventoDiario.dia, EventoDiario.evento, _func.sum(EventoDiario.n)).where(
        EventoDiario.dia >= desde, EventoDiario.evento.in_(("radar_visto", "radar_retorno", "api_v1", "embed_vista")))
        .group_by(EventoDiario.dia, EventoDiario.evento).order_by(EventoDiario.dia.desc())).all()
    por_dia = _dd(dict)
    for d, evento, n in dias:
        por_dia[d][evento] = n
    chats = db.scalar(select(_func.count(_func.distinct(TelegramFollow.chat_id)))) or 0
    pausados = db.scalar(select(_func.count()).select_from(TelegramChat).where(TelegramChat.paused_at.is_not(None))) or 0
    return _page(request, "admin_metricas.html", {
        "t": totales, "favoritos": sorted(favoritos.items(), key=lambda x: -x[1])[:15],
        "sitios": sorted(por_clave["embed_vista"].items(), key=lambda x: -x[1])[:15],
        "api": sorted(por_clave["api_v1"].items(), key=lambda x: -x[1]),
        "por_dia": sorted(por_dia.items(), reverse=True)[:30], "chats": chats, "pausados": pausados,
        "seguimientos": db.scalar(select(_func.count()).select_from(TelegramFollow)) or 0, "csrf": sess["csrf"]})
