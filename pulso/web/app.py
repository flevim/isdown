"""Sitio público y API de Pulso (FastAPI + plantillas HTML renderizadas en el servidor, para que
los buscadores indexen "¿está caído X?").

    uvicorn pulso.web.app:app --port 8090
"""
from __future__ import annotations

import hashlib
import hmac
from collections import Counter, defaultdict
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
from urllib.parse import urlencode, urlsplit

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import alerta, avisos, barra, catalog, evidencia, failover, geo, incidentes as tiempos, salud
from ..config import get_settings
from ..db import aware, create_all, get_db, session_scope, utcnow
from .. import buscar, limites, metricas, sondas, pagos, regiones_cl, reportes
from ..models import Aggregate5m, Check, Correction, Dependency, ExternalSignal, Incident, OfficialStatus, PaymentStatus, Region, Report, Service, ServiceState
from ..sources import noticias
from ..sources.deps import PROVIDER_ALIASES, provider_name
from ..status import LABELS, RANK, detalle_medicion, official_fresh

HERE = Path(__file__).parent
CHECK_KINDS = {"ok", "bloqueado", "http_4xx", "http_5xx", "dns", "timeout", "conexion", "tls", "contenido",
               "mantenimiento", "otro"}
COUNTRY = {"CL": "Chile", "AR": "Argentina", "MX": "México", "PE": "Perú", "CO": "Colombia", "BR": "Brasil",
           "global": "Global"}


@asynccontextmanager
async def lifespan(_app: FastAPI):
    create_all()
    try:
        with session_scope() as s:
            catalog.sync(s, get_settings().catalog_path)
    except IntegrityError:  # el programador lo cargó al mismo tiempo: no es un problema
        pass
    yield


app = FastAPI(title="isdown", docs_url="/api/docs", redoc_url=None, openapi_url="/api/openapi.json", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
from .admin import read_form, router as admin_router  # noqa: E402
from .piloto_pagos import router as piloto_pagos_router  # noqa: E402
from .sondas_v2 import router as sondas_v2_router  # noqa: E402
from .widgets import router as widgets_router  # noqa: E402
from .producto import router as producto_router  # noqa: E402
from .rum import router as rum_router  # noqa: E402
from .red import observacion, red_portada  # noqa: E402

app.include_router(admin_router)
app.include_router(piloto_pagos_router)
app.include_router(sondas_v2_router)
app.include_router(widgets_router)  # antes que producto: /embed/radar no debe caer en /embed/{slug}
app.include_router(producto_router)
app.include_router(rum_router)


@app.middleware("http")
async def ocultar_api_publica(request: Request, call_next):
    """La API para desarrolladores es opcional. Apagada, ni rutas ni documentación existen."""
    if not get_settings().public_api_enabled:
        ruta = request.url.path
        if (ruta == "/api/v1" or ruta.startswith("/api/v1/") or ruta.startswith("/desarrolladores")
                or ruta.startswith("/api/docs") or ruta == "/api/openapi.json"):
            return PlainTextResponse("No encontrado", status_code=404)
    return await call_next(request)


# Rutas /api/* con su propio control: las sondas firman con HMAC, el monitor externo necesita /api/salud,
# y la analítica y las muestras de rendimiento ya tienen su límite.
# Con coincidencia exacta o por prefijo según el caso: /api/rum/resumen (consulta pública) sí se limita.
_API_EXACTAS_SIN_LIMITE = ("/api/salud", "/api/rum", "/api/eventos")
_API_PREFIJOS_SIN_LIMITE = ("/api/interno/", "/api/v1/", "/api/piloto/")  # sondas (HMAC), API pública, tiendas piloto (Bearer)


@app.middleware("http")
async def proteger_api(request: Request, call_next):
    """Las rutas /api/* existen para el propio sitio, no como API pública (esa sigue apagada).
    1) Un navegador que las llame desde otro sitio se rechaza (Sec-Fetch-Site: cross-site).
    2) Cada IP tiene un tope por minuto y por hora; pasado el tope, 429 con Retry-After.
    Un programa que no sea navegador puede omitir la cabecera del punto 1: lo que realmente lo frena es el punto 2."""
    ruta = request.url.path
    if (ruta.startswith("/api/") and ruta.rstrip("/") not in _API_EXACTAS_SIN_LIMITE
            and not ruta.startswith(_API_PREFIJOS_SIN_LIMITE)):
        if request.headers.get("sec-fetch-site") == "cross-site":
            return JSONResponse({"error": {"codigo": "origen", "mensaje": "Origen no permitido."}}, status_code=403,
                                headers={"Cache-Control": "no-store"})
        cliente = limites.cliente(request.client.host if request.client else None)
        for limite in (limites.SITIO_MIN, limites.SITIO_HORA):
            ok, _, reintento = limite.permitir(cliente)
            if not ok:
                return JSONResponse({"error": {"codigo": "limite", "mensaje": "Demasiadas solicitudes. Intenta más tarde."}},
                                    status_code=429, headers={"Retry-After": str(reintento), "Cache-Control": "no-store"})
    return await call_next(request)


templates = Jinja2Templates(directory=HERE / "templates")
OFFICIAL_PAGES = {"gcp": "https://status.cloud.google.com", "aws": "https://health.aws.amazon.com/health/status",
                  "azure": "https://azure.status.microsoft/es-es/status"}


def official_url(spec: str | None) -> str | None:
    """Dirección pública de la página de estado oficial que leemos (para mostrar la fuente)."""
    if not spec:
        return None
    if spec.startswith("statuspage:"):
        return spec.split(":", 1)[1]
    return OFFICIAL_PAGES.get(spec)


templates.env.globals.update(LABELS=LABELS, COUNTRY=COUNTRY, provider_name=provider_name,
                             alerta_global=alerta.actual, estado_datos=salud.actual, barra_estado=barra.actual, official_url=official_url,
                             duracion_incidente=tiempos.duracion, recuperacion_incidente=tiempos.recuperacion,
                             PUBLIC_URL=get_settings().public_url.rstrip("/"),
                             RUM_ENABLED=get_settings().rum_enabled, RUM_SAMPLE=get_settings().rum_sample_rate,
                             RUM_SITE="isdown", PUBLIC_API=lambda: get_settings().public_api_enabled)
templates.env.globals.update(reciente=lambda v: reciente(v), tono_aviso=lambda a: tono_aviso(a))


def _fmt(dt: datetime | None) -> str:
    if not dt:
        return "—"
    # Se guarda en UTC (no se repite en el cambio de horario); se muestra en hora de Chile.
    return aware(dt).astimezone(CHILE).strftime("%d-%m-%Y %H:%M")


def _ago(dt: datetime | None) -> str:
    if not dt:
        return ""
    m = int((utcnow() - aware(dt)).total_seconds() // 60)
    if m < 1:
        return "hace menos de 1 min"
    if m < 60:
        return f"hace {m} min"
    h = m // 60
    return f"hace {h} h" if h < 48 else f"hace {h // 24} días"


CHILE = ZoneInfo("America/Santiago")


def _hora_cl(value) -> str:
    """Hora de Chile; con la fecha si no es de hoy. Acepta datetime o texto ISO (línea de tiempo)."""
    if not value:
        return ""
    dt = datetime.fromisoformat(value) if isinstance(value, str) else value
    local = aware(dt).astimezone(CHILE)
    hoy = utcnow().astimezone(CHILE).date()
    return local.strftime("%H:%M") if local.date() == hoy else local.strftime("%d-%m %H:%M")


def _lista(nombres: list[str], maximo: int = 3) -> str:
    """«A», «A y B», «A, B y C», «A, B, C y 2 más»."""
    if len(nombres) > maximo:
        return ", ".join(nombres[:maximo]) + f" y {len(nombres) - maximo} más"
    return nombres[0] if len(nombres) == 1 else ", ".join(nombres[:-1]) + " y " + nombres[-1]


def _desde(since) -> str:
    """« desde hace 12 min», o « (recién detectado)» cuando aún no pasa un minuto."""
    if not since:
        return ""
    hace = _ago(since)
    return " (recién detectado)" if hace == "hace menos de 1 min" else f" desde {hace}"


import re as _re  # noqa: E402
_REGIONES_CACHE: dict = {"t": None, "nombres": set()}


def ubicacion_publica(region: str) -> str:
    """Nombre para el público de una sonda, en minúscula para ir dentro de una frase:
    «centro de datos de Santiago», «red residencial de Santiago», «red de Cloudflare»."""
    if not region:
        return ""
    clave = f"{region} {sondas.red(region)}".lower()
    if "cloudflare" in clave:
        return "red de Cloudflare"
    tipo = "red residencial" if any(k in clave for k in ("hogar", "casa", "home")) else "centro de datos"
    ciudad = region.split("-")[0].replace("_", " ").title()
    return f"{tipo} de {ciudad}"


def ubicacion_titulo(region: str) -> str:
    texto = ubicacion_publica(region)
    return texto[:1].upper() + texto[1:]


def _regiones_conocidas() -> set[str]:
    ahora = utcnow()
    if _REGIONES_CACHE["t"] is None or (ahora - _REGIONES_CACHE["t"]).total_seconds() > 60:
        cfg = get_settings()
        nombres = set(cfg.alert_probe_networks) | set(cfg.probe_legacy_regions) | set(cfg.probe_secrets)
        try:
            with session_scope() as s_:
                nombres |= set(s_.scalars(select(Region.name)))
        except Exception:  # noqa: BLE001 — sin base, se usan solo los nombres configurados
            pass
        _REGIONES_CACHE.update(t=ahora, nombres={n for n in nombres if n})
    return _REGIONES_CACHE["nombres"]


def texto_publico(texto: str) -> str:
    """Reemplaza nombres internos de sondas dentro de un texto del motor por su nombre público."""
    if not texto:
        return texto or ""
    nombres = sorted(_regiones_conocidas(), key=len, reverse=True)
    if not nombres:
        return texto
    patron = _re.compile(r"(?<![\w-])(" + "|".join(_re.escape(n) for n in nombres) + r")(?![\w-])")
    return patron.sub(lambda m: ubicacion_publica(m.group(1)), texto)


RECUPERADO_MIN = 5  # minutos de falla para listar un servicio en «Recuperados» de la portada


def volvio(inc: Incident | None, state: str, now: datetime, horas: int = 6) -> dict | None:
    """Cuándo se recuperó y cuánto duró la falla una vez confirmado el cierre."""
    if state != "operativo" or inc is None or inc.ended_at is None:
        return None
    vuelta = tiempos.recuperacion(inc)
    if vuelta is None or now - vuelta > timedelta(hours=horas) or vuelta > now:
        return None
    return {"ts": vuelta, "hace": _ago(vuelta), "duracion": tiempos.duracion(inc), "peor": inc.peak_state,
            "minutos": int((vuelta - aware(inc.started_at)).total_seconds() // 60),
            "incidente": inc.id, "reciente": now - vuelta <= timedelta(hours=2)}


RECIENTE = timedelta(hours=2)  # una actualización se destaca como «lo más reciente» durante este tiempo


def reciente(valor) -> bool:
    """¿La fecha (datetime o texto ISO) es de las últimas 2 horas? Sin fecha válida: no."""
    if not valor:
        return False
    try:
        dt = aware(datetime.fromisoformat(valor) if isinstance(valor, str) else valor)
    except (TypeError, ValueError):
        return False
    return timedelta(0) <= utcnow() - dt <= RECIENTE


def tono_aviso(aviso: dict) -> str:
    """Color de un aviso oficial de pagos: resuelto, mantenimiento o problema en curso."""
    if aviso.get("estado") in pagos.CERRADOS:
        return "operativo"
    return "mantenimiento" if aviso.get("mantencion") else "problemas"


def titular_servicio(nombre: str, state: str, since) -> str:
    desde = _desde(since)
    return {"operativo": f"{nombre} funciona con normalidad",
            "degradado": f"{nombre} está más lento de lo normal",
            "problemas": f"{nombre} tiene problemas{desde}",
            "caido": f"{nombre} está caído{desde}",
            "mantenimiento": f"{nombre} está en mantenimiento",
            }.get(state, f"Aún no tenemos datos de {nombre}")


def titular_portada(fallando: list[dict], counts: dict, total: int) -> tuple[str, str]:
    """La respuesta en una frase, como un titular, y una bajada con el detalle."""
    caidos = [f for f in fallando if f["st"].state == "caido"]
    problemas = [f for f in fallando if f["st"].state == "problemas"]
    grupo, verbo1, verboN = (caidos, "está caído", "están caídos") if caidos else (problemas, "tiene problemas", "tienen problemas")
    if not grupo:
        if counts.get("desconocido") == total and total:
            return "Aún no tenemos estados verificados", "Las comprobaciones aparecerán cuando lleguen mediciones recientes."
        if counts.get("desconocido"):
            return "Sin interrupciones detectadas en los servicios con datos", (
                f"{counts['desconocido']} de {total} servicios están sin verificación reciente.")
        return "Todo funciona con normalidad", (f"Revisamos {total} servicios cada minuto y ninguno tiene problemas "
                                                "importantes en este momento.")
    nombres = [f["svc"].name for f in grupo]
    primero = grupo[0]
    if len(grupo) == 1:
        titular = f"{nombres[0]} {verbo1}{_desde(primero['st'].since)}"
    elif len(grupo) <= 3:
        titular = f"{_lista(nombres)} {verboN}"
    else:
        titular = f"{len(grupo)} servicios {verboN}: {_lista(nombres)}"
    partes = []
    if primero["reportes"]:
        partes.append(f"{primero['reportes']} persona{'s' if primero['reportes'] != 1 else ''} reportaron problemas "
                      f"con {primero['svc'].name} en la última hora" + (f"; la mayoría dice «{primero['mayoria']}»"
                                                                         if primero["mayoria"] else "") + ".")
    if primero["st"].cause_provider:
        partes.append(f"Posible causa: {provider_name(primero['st'].cause_provider)}.")
    otros = [f["svc"].name for f in problemas] if caidos else []
    if otros:
        partes.append(f"Además, {_lista(otros)} {'tiene' if len(otros) == 1 else 'tienen'} problemas.")
    resto = counts.get("operativo", 0)
    partes.append(f"{resto} de los {total} servicios funcionan con normalidad.")
    return titular, " ".join(partes)


def _slug_id(text: str) -> str:
    return "cat-" + "-".join(buscar.normalizar(text).split())


templates.env.filters.update(fecha=_fmt, hace=_ago, slug_id=_slug_id, hora_cl=_hora_cl, ubicacion=ubicacion_titulo, publico=texto_publico,
                             iso=lambda dt: aware(dt).isoformat() if dt else "")


CSP = ("default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; connect-src 'self'; "
       "frame-ancestors 'none'; base-uri 'self'")


@app.middleware("http")
async def headers(request: Request, call_next):
    resp = await call_next(request)
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    if not request.url.path.startswith("/embed/"):  # los widgets sí se muestran dentro de otros sitios
        resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Content-Security-Policy", CSP)
    if request.url.path.startswith("/api/piloto/"):
        resp.headers["Cache-Control"] = "no-store"
    elif request.url.path.startswith("/api/") and "cache-control" not in resp.headers:
        resp.headers["Cache-Control"] = "public, max-age=30"
    return resp


# ------------------------------------------------------------------ utilidades de consulta
def _all_services(s: Session) -> list[tuple[Service, ServiceState | None]]:
    rows = s.execute(select(Service, ServiceState).outerjoin(ServiceState, ServiceState.service_id == Service.id)
                     .where(Service.active.is_(True)).order_by(Service.name)).all()
    return [(a, b) for a, b in rows]


def _state(st: ServiceState | None) -> str:
    return st.state if st and utcnow() - aware(st.updated_at) <= salud.MOTOR_MAX_SILENCIO else "desconocido"


templates.env.globals["estado_servicio"] = _state
# Versión de los archivos estáticos: cambia con su contenido, así ningún navegador usa una hoja vieja.
ASSET_V = hashlib.sha256(b"".join(f.read_bytes() for f in sorted((HERE / "static").glob("*.*")))).hexdigest()[:10]
templates.env.globals["ASSET_V"] = ASSET_V


def _service_or_404(s: Session, slug: str) -> Service:
    svc = s.scalar(select(Service).where(Service.slug == slug, Service.active.is_(True)))
    if svc is None:
        raise HTTPException(404, "Servicio no encontrado")
    return svc


def _availability(s: Session, sid: int, now: datetime) -> list[dict]:
    """288 bloques de 5 min (24 h), combinando todas las regiones."""
    start = now.replace(minute=now.minute - now.minute % 5, second=0, microsecond=0) - timedelta(hours=24)
    agg: dict[datetime, list] = defaultdict(lambda: [0, 0, []])
    for a in s.scalars(select(Aggregate5m).where(Aggregate5m.service_id == sid, Aggregate5m.bucket >= start)):
        x = agg[aware(a.bucket)]
        x[0] += a.checks
        x[1] += a.fails
        if a.latency_ms is not None:
            x[2].append(a.latency_ms)
    out = []
    for i in range(288):
        b = start + timedelta(minutes=5 * i)
        n, f, lats = agg.get(b, [0, 0, []])
        out.append({"t": b, "n": n, "fail": (f / n) if n else None, "lat": sorted(lats)[len(lats) // 2] if lats else None})
    return out


def _ultimas_mediciones(db: Session, sid: int, now: datetime) -> dict[str, Check]:
    orden = func.row_number().over(partition_by=Check.region, order_by=(Check.ts.desc(), Check.id.desc()))
    recientes = select(Check.id, orden.label("orden")).where(
        Check.service_id == sid, Check.ts <= now, Check.ts >= now - timedelta(minutes=8)
    ).subquery()
    return {c.region: c for c in db.scalars(select(Check).join(recientes, recientes.c.id == Check.id)
                                          .where(recientes.c.orden == 1))}


RESULTADOS_MEDICION = {
    "ok": ("operativo", "Respondió"), "bloqueado": ("desconocido", "Acceso restringido a la sonda"),
    "timeout": ("caido", "Sin respuesta"), "conexion": ("caido", "Error de conexión"),
    "dns": ("caido", "Error de DNS"), "tls": ("caido", "Error de TLS"),
    "http_5xx": ("caido", "Error del servidor"), "http_4xx": ("problemas", "Error de acceso"),
    "otro": ("problemas", "Error de la medición"),
}


def _reports_series(s: Session, sid: int, now: datetime) -> list[int]:
    """Reportes por bloque de 15 min en las últimas 24 h (96 bloques)."""
    start = now - timedelta(hours=24)
    counts = [0] * 96
    for (ts,) in s.execute(select(Report.ts).where(Report.service_id == sid, Report.ts >= start)):
        i = int((aware(ts) - start).total_seconds() // 900)
        if 0 <= i < 96:
            counts[i] += 1
    return counts


def _report_places(s: Session, sid: int, now: datetime) -> list[dict]:
    """Dónde reportan en la última hora: lugares con su cantidad, de mayor a menor."""
    rows = s.execute(select(Report.country, Report.region, Report.city, func.count())
                     .where(Report.service_id == sid, Report.ts >= now - timedelta(hours=1))
                     .group_by(Report.country, Report.region, Report.city)).all()
    total = sum(n for *_, n in rows)
    out = [{"lugar": geo.Place(c, r, ci).label or "Ubicación desconocida", "pais": c, "n": n,
            "pct": round(100 * n / total) if total else 0} for c, r, ci, n in rows]
    return sorted(out, key=lambda x: -x["n"])[:8]


def _mapa_chile(s: Session, now: datetime, sid: int | None = None) -> dict:
    """Reportes de la última hora desde Chile, por región (para el mapa esquemático)."""
    q = select(Report.region, func.count()).where(Report.country == "CL", Report.ts >= now - timedelta(hours=1))
    if sid is not None:
        q = q.where(Report.service_id == sid)
    return regiones_cl.mapa(dict(s.execute(q.group_by(Report.region)).all()))


def _dependents(s: Session, provider_key: str) -> list[tuple[Service, ServiceState | None, str]]:
    keys = {provider_key, *PROVIDER_ALIASES.get(provider_key, [])}
    rows = s.execute(select(Service, ServiceState, Dependency.kind)
                     .join(Dependency, Dependency.service_id == Service.id)
                     .outerjoin(ServiceState, ServiceState.service_id == Service.id)
                     .where(Dependency.provider_key.in_(keys), Service.active.is_(True),
                            Service.provider_key.is_distinct_from(provider_key))).all()
    seen: dict[int, tuple] = {}
    for svc, st, kind in rows:
        if svc.id in seen:
            seen[svc.id] = (svc, st, seen[svc.id][2] + ", " + kind)
        else:
            seen[svc.id] = (svc, st, kind)
    return sorted(seen.values(), key=lambda x: (-RANK.get(_state(x[1]), -1), x[0].name))


# ------------------------------------------------------------------ páginas públicas
def _regions_alive(db: Session) -> list[Region]:
    return [r for r in db.scalars(select(Region)) if r.last_seen_at and
            utcnow() - aware(r.last_seen_at) < timedelta(minutes=get_settings().region_alive_minutes)]


ALCANCE_CHILE = ("CL", "global")  # lo que mira la portada por defecto
FALLANDO = ("caido", "problemas")  # «Lento» va aparte, en una línea: no tapa lo que de verdad falla


def _fichas_pagos(db: Session, now: datetime) -> list[dict]:
    fuentes = dict(db.execute(select(Service.slug, PaymentStatus).outerjoin(
        PaymentStatus, PaymentStatus.service_id == Service.id
    ).where(Service.active.is_(True), Service.slug.in_(pagos.PROVEEDORES))).all())
    return [pagos.ficha(slug, fuentes[slug], now) for slug in pagos.PROVEEDORES if slug in fuentes]


@app.get("/", response_class=HTMLResponse)
def inicio(request: Request, q: str = "", pais: str = "", alcance: str = "", db: Session = Depends(get_db)):
    """Portada «Ahora»: qué está fallando, los más reportados y tus servicios fijados.

    Por defecto mira solo Chile y los servicios globales; `?alcance=todos` abre todos los países."""
    if q or pais:  # enlaces antiguos de búsqueda: la lista completa vive en /servicios
        return RedirectResponse("/servicios?" + urlencode({k: v for k, v in (("q", q), ("pais", pais)) if v}),
                                status_code=307)
    now = utcnow()
    rows = _all_services(db)
    todos_los_paises = alcance == "todos"
    total_mundo = len(rows)
    if not todos_los_paises:
        rows = [r for r in rows if r[0].country in ALCANCE_CHILE]
    counts = defaultdict(int)
    for _, st in rows:
        counts[_state(st)] += 1
    hour = now - timedelta(hours=1)
    rep_counts = dict(db.execute(select(Report.service_id, func.count()).where(Report.ts >= hour)
                                 .group_by(Report.service_id)).all())
    kinds: dict[int, list] = defaultdict(list)
    for sid, kind, n in db.execute(select(Report.service_id, Report.kind, func.count()).where(Report.ts >= hour)
                                   .group_by(Report.service_id, Report.kind)):
        kinds[sid].append((n, kind))
    fallando = []
    for svc, st in rows:
        if _state(st) not in FALLANDO:
            continue
        n = rep_counts.get(svc.id, 0)
        top = max(kinds.get(svc.id, []), default=None)
        mayoria = reportes.etiqueta(top[1]) if top and n >= 3 and top[0] / n >= 0.4 else None
        deps = _dependents(db, svc.provider_key) if svc.is_provider and svc.provider_key else []
        fallando.append({"svc": svc, "st": st, "reportes": n, "mayoria": mayoria, "dependen": len(deps),
                         "dependen_mal": sum(1 for d in deps if _state(d[1]) in FALLANDO)})
    fallando.sort(key=lambda f: (-RANK[_state(f["st"])], -f["reportes"], f["svc"].name))
    groups: dict[str, list] = defaultdict(list)
    for r in rows:
        groups[r[0].category].append(r)
    order = catalog.CATEGORIES
    cats = sorted(groups.items(), key=lambda kv: order.index(kv[0]) if kv[0] in order else 99)
    lentos = sorted((svc for svc, st in rows if _state(st) == "degradado"), key=lambda x: x.name)
    by_id = {svc.id: (svc, st) for svc, st in rows}
    top_reportados = [(by_id[sid][0], by_id[sid][1], n) for sid, n in
                      sorted(rep_counts.items(), key=lambda kv: -kv[1]) if sid in by_id][:5]
    titular, bajada = titular_portada(fallando, counts, len(rows))
    recuperados = []
    for inc in db.scalars(select(Incident).where(Incident.started_at >= now - timedelta(hours=26))
                          .order_by(Incident.started_at.desc()).limit(60)):
        par = by_id.get(inc.service_id)
        v = volvio(inc, _state(par[1]), now, horas=2) if par else None
        # Solo fallas de 5 min o más: los microcortes ya se resolvieron solos y llenan la lista de ruido.
        if v and v["minutos"] >= RECUPERADO_MIN and all(r["svc"].id != inc.service_id for r in recuperados):
            recuperados.append({"svc": par[0], **v})
    recuperados = sorted(recuperados, key=lambda r: r["ts"], reverse=True)[:6]
    fichas = _fichas_pagos(db, now)
    pagos_afectados = sorted((f for f in fichas if f["tono"] in {"problemas", "mantenimiento"}),
                             key=lambda f: f["tono"] != "problemas")
    if pagos_afectados and not fallando:
        primero = pagos_afectados[0]
        titular = primero["titular"]
        aviso = primero["aviso_principal"]
        bajada = aviso["titulo"] if aviso else f"Estado del componente según la página oficial de {primero['fuente']}."
    return templates.TemplateResponse(request, "index.html", {
        "pagos_afectados": pagos_afectados, "pago_titular": pagos_afectados[0] if pagos_afectados and not fallando else None,
        "fuentes_pagos_sin_datos": sum(not f["vigente"] for f in fichas),
        "titular": titular, "bajada": bajada, "hora": utcnow().astimezone(CHILE).strftime("%H:%M"),
        "fallando": fallando[:8], "mas_fallando": max(0, len(fallando) - 8), "counts": counts, "lentos": lentos, "cats": cats,
        "top_reportados": top_reportados, "mapa": _mapa_chile(db, now), "regions": _regions_alive(db), "total": len(rows),
        "recuperados": recuperados, "alcance_todos": todos_los_paises, "total_mundo": total_mundo,
        "red": red_portada(db, rows, _state, [f["svc"].slug for f in fallando] + [x.slug for x in lentos])})


@app.get("/servicios", response_class=HTMLResponse)
def servicios(request: Request, q: str = "", pais: str = "", estado: str = "", globales: str = "",
              db: Session = Depends(get_db)):
    rows = _all_services(db)
    pais = pais if pais in COUNTRY else ""
    con_globales = globales != "0"  # con un país elegido, los globales se incluyen salvo que se pida lo contrario
    por_pais = Counter(r[0].country for r in rows)

    def enlace(codigo: str, incluir: bool = True) -> str:
        datos = {"q": q, "pais": codigo, "estado": estado if estado in LABELS else "", "globales": "" if incluir else "0"}
        return "/servicios?" + urlencode({k: v for k, v in datos.items() if v}) if any(datos.values()) else "/servicios"

    opciones_pais = [{"codigo": "", "nombre": "Todos", "n": len(rows), "href": enlace(""), "activo": not pais}]
    for codigo, nombre in COUNTRY.items():
        n = por_pais.get(codigo, 0) + (por_pais.get("global", 0) if codigo not in ("global",) and con_globales else 0)
        opciones_pais.append({"codigo": codigo, "nombre": nombre, "n": n, "activo": pais == codigo,
                              "href": enlace(codigo, con_globales)})
    if pais == "global":
        rows = [r for r in rows if r[0].country == "global"]
    elif pais:
        rows = [r for r in rows if r[0].country == pais or (con_globales and r[0].country == "global")]
    aproximado = False
    if q:
        by_id = {r[0].id: r for r in rows}
        hits = buscar.buscar(q.strip()[:60], [r[0] for r in rows])
        aproximado = bool(hits) and hits[0][0] < buscar.EXACTO
        rows = [by_id[s.id] for _, s in hits]
    estado = estado if estado in LABELS else ""
    if estado:
        rows = [row for row in rows if _state(row[1]) == estado]
    groups: dict[str, list] = defaultdict(list)
    for r in rows:
        groups[r[0].category].append(r)
    order = catalog.CATEGORIES
    cats = sorted(groups.items(), key=lambda kv: order.index(kv[0]) if kv[0] in order else 99)
    incidents = db.scalars(select(Incident).where(Incident.ended_at.is_(None)).order_by(Incident.started_at.desc())).all()
    return templates.TemplateResponse(request, "servicios.html", {
        "cats": cats, "incidents": incidents, "q": q, "pais": pais, "estado": estado, "aproximado": aproximado,
        "regions": _regions_alive(db), "total": len(rows), "opciones_pais": opciones_pais, "con_globales": con_globales,
        "enlace_globales": enlace(pais, not con_globales) if pais and pais != "global" else ""})


@app.get("/api/buscar")
def api_buscar(q: str = "", db: Session = Depends(get_db)):
    """Sugerencias mientras se escribe: hasta 8 servicios, tolerando errores de tipeo."""
    q = q.strip()[:60]
    if len(buscar.normalizar(q).replace(" ", "")) < 2:
        return {"resultados": []}
    rows = _all_services(db)
    states = {svc.id: _state(st) for svc, st in rows}
    hits = buscar.buscar(q, [r[0] for r in rows], limite=8)
    return {"resultados": [{"slug": s.slug, "nombre": s.name, "categoria": s.category,
                            "pais": COUNTRY.get(s.country, s.country), "estado": states[s.id],
                            "aproximado": p < buscar.EXACTO} for p, s in hits]}


@app.get("/s/{slug}", response_class=HTMLResponse)
def servicio(request: Request, slug: str, db: Session = Depends(get_db)):
    svc = _service_or_404(db, slug)
    now = utcnow()
    pago = None
    if slug in pagos.PROVEEDORES:
        pago = pagos.ficha(slug, db.get(PaymentStatus, svc.id), now)
        pago["reportes"] = db.execute(select(Report.kind, func.count()).where(
            Report.service_id == svc.id, Report.ts >= now - timedelta(hours=1), Report.ts <= now
        ).group_by(Report.kind).order_by(func.count().desc(), Report.kind)).all()
        pago["sonda"] = db.scalar(select(Check).where(
            Check.service_id == svc.id, Check.ts >= now - pagos.MAX_ANTIGUEDAD, Check.ts <= now
        ).order_by(Check.ts.desc()).limit(1))
    st = db.get(ServiceState, svc.id)
    deps = db.scalars(select(Dependency).where(Dependency.service_id == svc.id).order_by(Dependency.kind)).all()
    official = db.get(OfficialStatus, svc.id) if pago is None else None
    incidents = db.scalars(select(Incident).where(Incident.service_id == svc.id)
                           .order_by(Incident.started_at.desc()).limit(10)).all()
    avail = _availability(db, svc.id, now)
    # Barra compacta para la caja de estado: 48 bloques de 30 min (6 bloques de 5 min cada uno).
    barra = []
    for i in range(0, 288, 6):
        grupo = [a["fail"] for a in avail[i:i + 6] if a["fail"] is not None]
        f = max(grupo) if grupo else None
        barra.append({"t": avail[i]["t"], "cls": "none" if f is None else "bad" if f >= 0.5 else "warn" if f > 0 else "ok"})
    lats = sorted(r["latencia_ms"] for r in (st.regions or {}).values() if st and r.get("latencia_ms")) if st else []
    latencia = lats[len(lats) // 2] if lats else None
    last_checks = _ultimas_mediciones(db, svc.id, now)
    ultima = max((aware(c.ts) for c in last_checks.values()), default=None)
    recent_regions = {region for region, c in last_checks.items() if now - aware(c.ts) <= timedelta(minutes=3)}
    # Solo cuentan las sondas que tienen este servicio a su cargo (Cloudflare mide un alcance acotado).
    active_regions = {r.name for r in _regions_alive(db) if sondas.mide(r.name, svc.slug)}
    fresh_probes = recent_regions & active_regions
    mediciones = []
    for region in sorted(active_regions, key=ubicacion_publica):
        check = last_checks.get(region)
        tono, resultado = RESULTADOS_MEDICION.get(check.kind if region in fresh_probes else "",
                                                 ("desconocido", "Sin medición reciente"))
        evid = evidencia.de_medicion(check) if check and region in fresh_probes else None
        if evid and evid.restringida:  # el motivo concreto, no un 403 suelto
            resultado = "Restringido: " + evid.motivo[0].lower() + evid.motivo[1:]
        sin_alcance = bool(st and (st.regions or {}).get(region, {}).get("estado") == "sin_alcance"
                            and not (check and check.kind == "ok"))
        if sin_alcance:  # lo decide el motor con historia de 1 h; no es «sin respuesta» ni «error», es neutro
            tono, resultado = "desconocido", "No alcanza este sitio"
        mediciones.append({"nombre": ubicacion_publica(region), "ts": aware(check.ts) if check else None,
                           "tono": tono, "resultado": resultado, "evidencia": evid.codigo if evid else "",
                           "detalle": detalle_medicion(check) if region in fresh_probes else "",
                           "latencia": check.latency_ms if tono == "operativo" else None})
    source_fresh = official_fresh(official, now)
    reports_recent = st.reports_recent if st and now - aware(st.updated_at) <= timedelta(minutes=3) else 0
    measured_state = _state(st)
    falla_desde = aware(st.since) if st and measured_state == "caido" else None
    indice_corte = (min(len(barra) - 1, int((falla_desde - barra[0]["t"]) // timedelta(minutes=30)))
                    if falla_desde and falla_desde >= barra[0]["t"] else None)
    ultimo_incidente_web = next((inc for inc in incidents if inc.scope is None), None)
    confirmando = bool(measured_state == "operativo" and ultimo_incidente_web and not ultimo_incidente_web.ended_at)
    vuelta = volvio(ultimo_incidente_web, measured_state, now)
    titular = titular_servicio(svc.name, measured_state, st.since if st else None)
    if confirmando:
        titular = f"Confirmando la recuperación de {svc.name}"
    elif vuelta and vuelta["reciente"]:
        titular = f"{svc.name} volvió a funcionar"
    evidence = {"probes": len(fresh_probes), "possible": len(active_regions), "source_fresh": source_fresh,
                "reports": reports_recent}
    # Alertas públicas solo con la bandera encendida (se enciende tras el ensayo real con el bot).
    bot = avisos.bot_username() if get_settings().public_alerts else ""
    measured = [a for a in avail if a["fail"] is not None]
    uptime = (1 - sum(a["fail"] for a in measured) / len(measured)) * 100 if measured else None
    dependents = _dependents(db, svc.provider_key) if svc.provider_key else []
    dependents_bad = [d for d in dependents if _state(d[1]) in ("caido", "problemas", "degradado")]
    dependents_ok = [d for d in dependents if d not in dependents_bad]
    keys = {d.provider_key for d in deps if d.provider_key}
    provider_slugs = dict(db.execute(select(Service.provider_key, Service.slug).where(
        Service.provider_key.in_(keys), Service.is_provider.is_(True), Service.active.is_(True))).all()) if keys else {}
    resp = templates.TemplateResponse(request, "service.html", {
        "pago": pago, "reporte_etiqueta": reportes.etiqueta,
        "cobertura": noticias.vigentes(db, now).get(slug, []) if slug in noticias.SERVICIOS else [],
        "titular": titular, "verificacion": evidencia.resumen(st.regions if st else {}, sondas.red),
        "volvio": vuelta, "falla_desde": falla_desde, "indice_corte": indice_corte, "confirmando": confirmando,
        "titular_sin_tiempo": titular_servicio(svc.name, measured_state, None),
        "titular_con_tiempo": bool(st and measured_state in ("caido", "problemas") and not (vuelta and vuelta["reciente"])),
        "evidence": evidence, "mediciones": mediciones, "bot_url": f"https://t.me/{bot}?start=follow_{svc.id}" if bot else "",
        "hora": now.astimezone(CHILE).strftime("%H:%M"),
        "barra": barra, "latencia": latencia, "ultima": ultima,
        "svc": svc, "report_options": reportes.etiquetas(svc.slug, svc.category), "mapa": _mapa_chile(db, now, svc.id),
        "ultimo": incidents[0] if incidents and (not incidents[0].ended_at or
                                                 now - aware(incidents[0].ended_at) < timedelta(hours=48)) else None, "provider_slugs": provider_slugs, "st": st, "state": measured_state, "deps": deps, "official": official, "incidents": incidents,
        "avail": avail, "uptime": uptime, "reports": _reports_series(db, svc.id, now), "dependents": dependents, "dependents_bad": dependents_bad, "dependents_ok": dependents_ok,
        "places": _report_places(db, svc.id, now), "geo_source": get_settings().geo_source,
        "max_lat": max((a["lat"] for a in avail if a["lat"]), default=0)})
    # «¿Es solo a mí?» necesita que el navegador pueda conectarse al sitio del servicio.
    resp.headers["Content-Security-Policy"] = CSP.replace("connect-src 'self'", "connect-src 'self' https:")
    return resp


@app.get("/pagos/chile", response_class=HTMLResponse)
def pagos_chile(request: Request, db: Session = Depends(get_db)):
    ahora = utcnow()
    web = {svc.slug: (_state(st), st.reports_recent if st else 0) for svc, st in db.execute(
        select(Service, ServiceState).outerjoin(ServiceState, ServiceState.service_id == Service.id)
        .where(Service.slug.in_(pagos.PROVEEDORES))).all()}
    return templates.TemplateResponse(request, "pagos.html", {"fichas": _fichas_pagos(db, ahora), "web": web,
                                                             "cobertura": noticias.vigentes(db, ahora)})


@app.get("/og/{slug}.png")
def og_imagen(slug: str, db: Session = Depends(get_db)) -> Response:
    """Imagen para compartir en redes con el estado actual (ver pulso/web/og.py)."""
    from . import og  # Pillow solo se carga si alguien comparte

    dominio = urlsplit(get_settings().public_url).hostname or "isdown"
    if slug == "isdown":
        data = og.imagen("Estado de servicios en tiempo real", "operativo", "En vivo", None, 0, dominio)
    else:
        svc = _service_or_404(db, slug)
        if slug in pagos.PROVEEDORES:
            pago = pagos.ficha(slug, db.get(PaymentStatus, svc.id), utcnow())
            etiqueta = {"operativo": "Sin avisos", "problemas": "Incidencias", "mantenimiento": "Mantención",
                        "desconocido": "Sin verificar"}[pago["tono"]]
            data = og.imagen(pago["nombre"], pago["tono"], etiqueta, None, 0, dominio)
            return Response(data, media_type="image/png", headers={"Cache-Control": "public, max-age=120"})
        st = db.get(ServiceState, svc.id)
        n = db.scalar(select(func.count()).select_from(Report).where(
            Report.service_id == svc.id, Report.ts >= utcnow() - timedelta(hours=1))) or 0
        state = _state(st)
        data = og.imagen(svc.name, state, LABELS[state], st.since if st and state != "desconocido" else None, n, dominio)
    return Response(data, media_type="image/png", headers={"Cache-Control": "public, max-age=120"})


@app.get("/incidentes", response_class=HTMLResponse)
def incidentes(request: Request, db: Session = Depends(get_db)):
    rows = db.scalars(select(Incident).order_by(Incident.started_at.desc()).limit(100)).all()
    signals = db.scalars(select(ExternalSignal).where(ExternalSignal.started_at >= utcnow() - timedelta(days=2))
                         .order_by(ExternalSignal.started_at.desc()).limit(50)).all()
    from ..senales import SOURCE_NAME

    return templates.TemplateResponse(request, "incidents.html", {"incidents": rows, "signals": signals,
                                                                  "SOURCE_NAME": SOURCE_NAME})


@app.get("/incidentes/{incident_id}", response_class=HTMLResponse, name="incident_detail")
def incidente(request: Request, incident_id: int, db: Session = Depends(get_db)):
    inc = db.get(Incident, incident_id) if 0 < incident_id <= 2_147_483_647 else None
    if not inc:
        raise HTTPException(404, "Incidente no encontrado.")
    svc = inc.service
    nombre = pagos.PROVEEDORES.get(svc.slug, {}).get("nombre", svc.name) if inc.scope == "pagos" else svc.name
    return templates.TemplateResponse(request, "incident.html", {"inc": inc, "svc": svc, "nombre": nombre,
                                      "source": pagos.PROVEEDORES.get(svc.slug) if inc.scope == "pagos" else None})


@app.get("/og/incidentes/{incident_id}.png", include_in_schema=False)
def og_incidente(incident_id: int, db: Session = Depends(get_db)) -> Response:
    from . import og

    inc = db.get(Incident, incident_id) if 0 < incident_id <= 2_147_483_647 else None
    if not inc:
        raise HTTPException(404, "Incidente no encontrado.")
    svc = inc.service
    nombre = pagos.PROVEEDORES.get(svc.slug, {}).get("nombre", svc.name) if inc.scope == "pagos" else svc.name
    estado, etiqueta = ("operativo", "Recuperado") if inc.ended_at else (inc.peak_state, "En seguimiento")
    dominio = urlsplit(get_settings().public_url).hostname or "isdown"
    data = og.imagen(nombre, estado, etiqueta, None, 0, dominio)
    return Response(data, media_type="image/png", headers={"Cache-Control": "public, max-age=120"})


@app.get("/corregir", response_class=HTMLResponse)
@app.post("/corregir", response_class=HTMLResponse, include_in_schema=False)
async def corregir(request: Request, servicio: str = "", incidente: int | None = None, enviado: bool = False):
    # Leer el formulario es asíncrono; todo lo de la base va al grupo de hilos (nunca bloquear el bucle).
    form = await read_form(request) if request.method == "POST" else None
    return await run_in_threadpool(_corregir, request, servicio, incidente, enviado, form)


def _corregir(request: Request, servicio: str, incidente: int | None, enviado: bool, form: dict | None):
    with session_scope() as db:
        return _corregir_db(db, request, servicio, incidente, enviado, form)


def _corregir_db(db: Session, request: Request, servicio: str, incidente: int | None, enviado: bool,
                 form: dict | None):
    inc = None
    if incidente is not None:
        inc = db.get(Incident, incidente) if 0 < incidente <= 2_147_483_647 else None
        if not inc:
            raise HTTPException(404, "Incidente no encontrado.")
    svc = inc.service if inc else _service_or_404(db, servicio) if servicio else None
    query = urlencode({"incidente": inc.id} if inc else {"servicio": svc.slug} if svc else {})
    url = "/corregir" + (f"?{query}" if query else "")
    ctx = {"svc": svc, "inc": inc, "url": url, "enviado": enviado, "noindex": True}
    if form is None:
        return templates.TemplateResponse(request, "correction.html", ctx)
    if not form.get("sitio_web"):
        contenido = reportes.limpiar_texto(form.get("texto", ""), maximo=400)
        if not contenido:
            return templates.TemplateResponse(request, "correction.html", {**ctx, "error": "Cuéntanos qué dato debemos corregir."}, status_code=422)
        now, fingerprint = utcnow(), _ip_hash(request)
        count = db.scalar(select(func.count()).select_from(Correction).where(
            Correction.ip_hash == fingerprint, Correction.ts >= now - timedelta(hours=1)))
        if count >= 3:
            return templates.TemplateResponse(request, "correction.html", {**ctx, "error": "Ya recibimos varias correcciones. Intenta más tarde."}, status_code=429)
        db.add(Correction(service_id=svc.id if svc else None, incident_id=inc.id if inc else None,
                          ts=now, ip_hash=fingerprint, text=contenido))
    return RedirectResponse(url + ("&" if query else "?") + "enviado=true", status_code=303)


@app.get("/metodologia", response_class=HTMLResponse)
def metodologia(request: Request, db: Session = Depends(get_db)):
    regions = db.scalars(select(Region).order_by(Region.name)).all()
    return templates.TemplateResponse(request, "metodologia.html", {"regions": regions,
                                      "alert_minutes": get_settings().incident_alert_minutes,
                                      "probe_ips": get_settings().probe_public_ips})


@app.get("/monitor", response_class=HTMLResponse)
def monitor(request: Request):
    cfg = get_settings()
    return templates.TemplateResponse(request, "monitor.html", {"probe_ips": cfg.probe_public_ips,
                                                                 "contact_email": cfg.contact_email})


@app.get("/terminos", response_class=HTMLResponse)
def terminos(request: Request):
    return templates.TemplateResponse(request, "terminos.html", {"contact_email": get_settings().contact_email})


@app.get("/robots.txt", response_class=PlainTextResponse)
def robots() -> str:
    return f"User-agent: *\nDisallow: /api/interno/\nDisallow: /admin\nSitemap: {get_settings().public_url}/sitemap.xml\n"


@app.get("/sitemap.xml")
def sitemap(db: Session = Depends(get_db)) -> Response:
    base = get_settings().public_url.rstrip("/")
    urls = [f"{base}/", f"{base}/pagos/chile", f"{base}/servicios", f"{base}/incidentes", f"{base}/metodologia",
            f"{base}/monitor", f"{base}/terminos", f"{base}/widgets"]
    if get_settings().public_api_enabled:
        urls.append(f"{base}/desarrolladores")
    urls += [f"{base}/s/{svc.slug}" for svc in db.scalars(select(Service).where(Service.active.is_(True)))]
    # Incidentes confirmados de los últimos 90 días: páginas con contenido propio y útil.
    urls += [f"{base}/incidentes/{iid}" for iid in db.scalars(select(Incident.id).where(
        Incident.alert_ready_at.is_not(None), Incident.started_at >= utcnow() - timedelta(days=90))
        .order_by(Incident.started_at.desc()).limit(500))]
    body = '<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' + \
           "".join(f"<url><loc>{u}</loc><changefreq>always</changefreq></url>" for u in urls) + "</urlset>"
    return Response(body, media_type="application/xml")


# ------------------------------------------------------------------ API pública
def _svc_json(svc: Service, st: ServiceState | None) -> dict:
    datos = {"slug": svc.slug, "nombre": svc.name, "categoria": svc.category, "pais": svc.country,
            "estado": _state(st), "estado_texto": LABELS[_state(st)], "desde": st.since if st else None,
            "motivos": st.reasons if st else [], "causa_probable": provider_name(st.cause_provider) if st and st.cause_provider else None,
            "reportes_recientes": st.reports_recent if st else 0, "url": f"/s/{svc.slug}"}
    if svc.slug in pagos.PROVEEDORES:
        datos["alcance_estado"] = "sitio_web_y_reportes"
    return datos


@app.get("/api/metricas")
def api_metricas(db: Session = Depends(get_db)) -> JSONResponse:
    """Estado de la red de sondas: restricciones, latencia, cobertura, failover y circuit breakers."""
    return JSONResponse(metricas.calcular(db), headers={"Cache-Control": "public, max-age=60"})


@app.get("/api/salud/detalle")
def api_salud_detalle() -> JSONResponse:
    """Preparación operacional (redes, ingesta, tareas, respaldo). Siempre 200: leer "listo"."""
    try:
        with session_scope() as s:
            body = salud.detalle(s)
    except Exception:
        body = {"listo": False, "problemas": ["la base de datos no responde"], "base_de_datos": False}
    return JSONResponse(body, headers={"Cache-Control": "no-store"})


@app.get("/api/salud")
def api_salud() -> JSONResponse:
    """Para un monitor externo: 200 si las sondas reportan y el motor corre; 503 si no."""
    try:
        with session_scope() as db:
            r = salud.revisar(db)
    except Exception:  # PostgreSQL caído: 503 claro en vez de un error 500
        return JSONResponse({"ok": False, "sondas_activas": [], "ultima_sonda": None, "ultimo_calculo": None,
                             "problemas": ["la base de datos no responde"]}, status_code=503,
                            headers={"Cache-Control": "no-store"})
    body = {**r, "ultima_sonda": r["ultima_sonda"].isoformat() if r["ultima_sonda"] else None,
            "ultimo_calculo": r["ultimo_calculo"].isoformat() if r["ultimo_calculo"] else None}
    return JSONResponse(body, status_code=200 if r["ok"] else 503, headers={"Cache-Control": "no-store"})


@app.get("/api/estado")
def api_estado(red: str = "", ficha: str = "", db: Session = Depends(get_db)) -> dict:
    rows = _all_services(db)
    servicios = [_svc_json(a, b) for a, b in rows]
    datos = {"generado": utcnow(), "alerta_global": alerta.actual(), "servicios": servicios}
    if red:
        visibles = set(red[:600].split(",")[:20])
        datos["red"] = {svc.slug: observacion(st, dato["estado"]) for (svc, st), dato in zip(rows, servicios)
                        if svc.slug in visibles}
    if ficha:
        sid = next((svc.id for svc, _ in rows if svc.slug == ficha), None)
        datos["confirmando"] = bool(sid and db.scalar(select(Incident.id).where(
            Incident.service_id == sid, Incident.scope.is_(None), Incident.ended_at.is_(None)
        ).limit(1)))
    return datos


@app.get("/api/servicios/{slug}")
def api_servicio(slug: str, db: Session = Depends(get_db)) -> dict:
    svc = _service_or_404(db, slug)
    st = db.get(ServiceState, svc.id)
    d = _svc_json(svc, st)
    d["regiones"] = st.regions if st else {}
    if slug in noticias.SERVICIOS:
        d["cobertura_externa"] = noticias.vigentes(db, utcnow()).get(slug, [])
    if slug in pagos.PROVEEDORES:
        ficha = pagos.ficha(slug, db.get(PaymentStatus, svc.id), utcnow())
        d["pagos"] = {clave: ficha[clave] for clave in ("resumen", "consultada", "vigente", "funciones", "activos",
                                                     "recientes", "sin_novedades")}
        d["pagos"]["fuente"] = ficha["url"]
    return d


class ReportIn(BaseModel):
    tipo: str = Field(max_length=20)  # se valida contra las opciones del servicio (pulso/reportes.py)
    texto: str = Field(default="", max_length=400)  # solo con "otro"; no se publica
    sitio_web: str = Field(default="", max_length=200)  # trampa para robots: debe venir vacío


def _ip_hash(request: Request) -> str:
    cfg = get_settings()
    ip = request.client.host if request.client else "0.0.0.0"
    day = utcnow().strftime("%Y-%m-%d")
    return hashlib.sha256(f"{cfg.report_ip_salt}|{day}|{ip}".encode()).hexdigest()


@app.post("/api/reportar/{slug}")
def reportar(slug: str, body: ReportIn, request: Request, db: Session = Depends(get_db)) -> dict:
    cfg = get_settings()
    # Solo desde nuestro propio sitio (evita que otros sitios inflen reportes con formularios ocultos).
    origin = request.headers.get("origin") or ""
    if urlsplit(origin).netloc != urlsplit(cfg.public_url).netloc:
        raise HTTPException(403, "Origen no permitido.")
    if body.sitio_web:
        return {"ok": True}  # robot: se ignora en silencio
    svc = _service_or_404(db, slug)
    if not reportes.acepta(svc.slug, svc.category, body.tipo):
        raise HTTPException(422, "Tipo de reporte no válido para este servicio.")
    h = _ip_hash(request)
    now = utcnow()
    recent_same = db.scalar(select(func.count(Report.id)).where(
        Report.service_id == svc.id, Report.ip_hash == h,
        Report.ts >= now - timedelta(minutes=cfg.report_per_service_minutes)))
    if recent_same:
        return JSONResponse({"ok": False, "mensaje": "Ya registramos tu reporte. Gracias."}, status_code=429)
    hour = db.scalar(select(func.count(Report.id)).where(Report.ip_hash == h, Report.ts >= now - timedelta(hours=1)))
    if hour >= cfg.report_per_ip_hour:
        return JSONResponse({"ok": False, "mensaje": "Demasiados reportes desde tu conexión. Intenta más tarde."},
                            status_code=429)
    place = geo.locate(request.client.host if request.client else None, request.headers)  # la IP no se guarda
    texto = reportes.limpiar_texto(body.texto) if body.tipo == "otro" else None
    db.add(Report(service_id=svc.id, kind=body.tipo, ip_hash=h, ts=now, country=place.country, region=place.region,
                  city=place.city, texto=texto))
    return {"ok": True, "mensaje": "Gracias. Tu reporte ayuda a detectar problemas antes."}


# ------------------------------------------------------------------ API interna (sondas)
def checker_region(x_pulso_region: str = Header(...), x_pulso_firma: str = Header(...)) -> str:
    cfg = get_settings()
    region = x_pulso_region.strip()[:40]
    if not region or not region.replace("-", "").replace("_", "").isalnum():
        raise HTTPException(400, "región inválida")
    expected = hmac.new(cfg.checker_token.encode(), region.encode(), "sha256").hexdigest()
    if not hmac.compare_digest(expected, x_pulso_firma):
        raise HTTPException(401, "firma inválida")
    # Con la lista blanca definida, el token antiguo no puede inventar sondas nuevas.
    if cfg.probe_legacy_regions and region not in cfg.probe_legacy_regions:
        raise HTTPException(403, "sonda no registrada")
    if sondas.modo(region) == "desactivada" or sondas.es_v2(region):
        raise HTTPException(403, "sonda desactivada o con protocolo v2")
    return region


@app.get("/api/interno/objetivos")
def objetivos(region: str = Depends(checker_region), db: Session = Depends(get_db)) -> Response:
    activos = list(db.scalars(select(Service).where(Service.active.is_(True))))
    rows = [{"id": svc.id, "url": svc.url, "contenido": svc.contenido, "render": svc.render or "http",
             "hosts": sondas.hosts_objetivo(svc.url, svc.contenido)}
            for svc in failover.objetivos(db, region, activos)]
    return JSONResponse(rows, headers={"Cache-Control": "no-store"})


class CheckIn(BaseModel):
    service_id: int
    kind: str
    status_code: int | None = None
    latency_ms: int | None = Field(default=None, ge=0, le=120_000)
    detail: str = Field(default="", max_length=200)
    cdn: str | None = Field(default=None, max_length=40)
    ip: str | None = Field(default=None, max_length=64)


@app.post("/api/interno/resultados")
def resultados(items: list[CheckIn], region: str = Depends(checker_region), db: Session = Depends(get_db)) -> Response:
    if len(items) > 5000:
        raise HTTPException(413, "demasiados resultados")
    now = utcnow()
    valid = set(db.scalars(select(Service.id).where(Service.active.is_(True),
                                                    Service.slug.not_in(failover.vetados(region)))))
    cdn_now = {(d.service_id): d for d in db.scalars(select(Dependency).where(Dependency.kind == "cdn"))}
    n = 0
    for it in items:
        if it.service_id not in valid or it.kind not in CHECK_KINDS:
            continue
        db.add(Check(service_id=it.service_id, region=region, ts=now, kind=it.kind, status_code=it.status_code,
                     latency_ms=it.latency_ms, detail=it.detail))
        n += 1
        failover.registrar_resultado(db, it.service_id, region, it.kind, it.status_code, it.detail, now)
        if it.cdn:
            d = cdn_now.get(it.service_id)
            if d is None:
                db.add(Dependency(service_id=it.service_id, kind="cdn", provider_key=it.cdn, detail="cabeceras HTTP",
                                  updated_at=now))
            elif d.provider_key != it.cdn:
                d.provider_key, d.updated_at = it.cdn, now
    reg = db.get(Region, region) or Region(name=region)
    reg.last_seen_at = now
    db.add(reg)
    return JSONResponse({"guardados": n}, headers={"Cache-Control": "no-store"})


@app.exception_handler(404)
async def not_found(request: Request, exc):
    if request.url.path.startswith("/api/"):
        return JSONResponse({"detail": getattr(exc, "detail", "No encontrado")}, status_code=404)
    ctx = await run_in_threadpool(_contexto_404, request.url.path)
    return templates.TemplateResponse(request, "404.html", ctx, status_code=404)


def _contexto_404(path: str) -> dict:
    ctx: dict = {"retirado": None, "parecidos": []}
    if path.startswith("/s/"):
        slug = path[3:].strip("/")[:80]
        try:
            with session_scope() as db:
                retirado = db.scalar(select(Service).where(Service.slug == slug, Service.active.is_(False)))
                activos = list(db.scalars(select(Service).where(Service.active.is_(True))))
                consulta = retirado.name if retirado else slug.replace("-", " ")
                parecidos = [x for _, x in buscar.buscar(consulta, activos, limite=6)]
                if retirado and not parecidos:  # al menos, otros de la misma categoría y país
                    parecidos = sorted((x for x in activos if x.category == retirado.category
                                        and x.country == retirado.country), key=lambda x: x.name)[:6]
                ctx = {"retirado": retirado.name if retirado else None,
                       "parecidos": [{"slug": x.slug, "name": x.name, "category": x.category} for x in parecidos]}
        except Exception:  # una página de error nunca debe fallar
            pass
    return ctx
