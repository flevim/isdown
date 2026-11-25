"""Widgets embebibles de isdown: una familia con la identidad del sitio y mucha personalización.

Tipos:
  /embed/{slug}?v=senal|compacto|tarjeta   un servicio (señal = cifra medida con su corte de 24 h)
  /embed/radar?servicios=a,b,c&titulo=…    el stack de una empresa como red
  /embed/pagos                              pagos en Chile por etapa (sitio, pagos, bancos)
  /embed/aviso?servicios=transbank,…        aviso para el checkout: solo con un problema de pagos

Personalización (igual en todos, validada; un valor inválido responde 400):
  tema=auto|claro|oscuro  acento=RRGGBB  fondo=solido|transparente  esquinas=rectas|suaves|redondas
  tamano=s|m|l  letra=geologica|sistema  marco=esquinas|linea|ninguno  sin=corte,crono,pie

Seguridad: sin scripts ni estilos en línea (CSP propia). El color de marca llega por /embed/acento.css,
una hoja de una regla generada a partir del valor validado. Todo lee el estado ya calculado.
"""
from __future__ import annotations

import math
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from urllib.parse import urlencode, urlsplit

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import analitica, limites, pagos, publico
from ..config import get_settings
from ..db import aware, get_db, utcnow
from ..models import Aggregate5m, PaymentStatus, Service

router = APIRouter()
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,79}$")
HEX_RE = re.compile(r"^[0-9a-fA-F]{6}$")
MAX_RADAR = 8

# Tamaño recomendado del iframe (ancho, alto) en tamaño «m»; el generador lo escala.
TIPOS = {"senal": (380, 312), "compacto": (360, 128), "tarjeta": (380, 312),
         "radar": (380, 400), "pagos": (420, 324), "aviso": (720, 104)}
OPCIONES = {
    "tema": ("auto", {"auto", "claro", "oscuro"}),
    "fondo": ("solido", {"solido", "transparente"}),
    "esquinas": ("rectas", {"rectas", "suaves", "redondas"}),
    "tamano": ("m", {"s", "m", "l"}),
    "letra": ("geologica", {"geologica", "sistema"}),
    "marco": ("esquinas", {"esquinas", "linea", "ninguno"}),
}
OCULTABLES = {"corte", "crono", "pie"}
ACENTO_ISDOWN = "3b74ff"


@dataclass(frozen=True)
class Estilo:
    tema: str
    fondo: str
    esquinas: str
    tamano: str
    letra: str
    marco: str
    acento: str
    sin: frozenset

    @property
    def clases(self) -> str:
        return " ".join(f"w--{v}" for v in (self.tema, self.fondo, f"esq-{self.esquinas}", f"t-{self.tamano}",
                                            f"letra-{self.letra}", f"marco-{self.marco}"))

    def muestra(self, parte: str) -> bool:
        return parte not in self.sin


def _estilo(params) -> Estilo | None:
    valores = {}
    for clave, (defecto, permitidos) in OPCIONES.items():
        v = params.get(clave, defecto)
        if v not in permitidos:
            return None
        valores[clave] = v
    acento = params.get("acento", ACENTO_ISDOWN)
    if not HEX_RE.match(acento):
        return None
    sin = frozenset(x for x in params.get("sin", "").split(",") if x)
    if not sin <= OCULTABLES:
        return None
    return Estilo(acento=acento.lower(), sin=sin, **valores)


def _tinta(hexa: str) -> str:
    """Texto legible sobre el color de marca: oscuro sobre colores claros, blanco sobre oscuros."""
    r, g, b = (int(hexa[i:i + 2], 16) / 255 for i in (0, 2, 4))
    lin = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in (r, g, b)]
    lum = 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]
    return "#0d1117" if lum > 0.32 else "#ffffff"


def _cabeceras(resp: Response, max_age: int) -> Response:
    # Solo /embed se puede mostrar dentro de otros sitios. Sin scripts ni formularios.
    resp.headers["Content-Security-Policy"] = ("default-src 'none'; style-src 'self'; font-src 'self'; "
                                               "img-src 'self' data:; frame-ancestors *; base-uri 'none'; "
                                               "form-action 'none'")
    resp.headers["Cache-Control"] = f"public, max-age={max_age}"
    resp.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return resp


def _publico() -> str:
    return get_settings().public_url.rstrip("/")


def _templates():
    from .app import templates

    return templates


def _ip(request: Request) -> str:
    from .producto import _ip as ip

    return ip(request)


def _contexto(request: Request, estilo: Estilo, **extra) -> dict:
    return {"estilo": estilo, "PUBLIC": _publico(),
            "acento_css": "/embed/acento.css?" + urlencode({"c": estilo.acento}), **extra}


def _error(request: Request, mensaje: str, status: int, headers: dict | None = None) -> Response:
    estilo = _estilo({})
    resp = _templates().TemplateResponse(request, "embed.html", _contexto(request, estilo, error=mensaje, tipo="error"),
                                         status_code=status)
    for k, v in (headers or {}).items():
        resp.headers[k] = v
    return _cabeceras(resp, max_age=30)


def _permitir(request: Request) -> Response | None:
    ok, _, reintento = limites.EMBED.permitir(limites.cliente(_ip(request)))
    if ok:
        return None
    analitica.registrar("embed_limite")
    return _error(request, "Demasiadas solicitudes.", 429, {"Retry-After": str(reintento)})


def _vista(request: Request) -> None:
    from .producto import _volcar_analitica

    host = (urlsplit(request.headers.get("referer") or "").hostname or "directo").lower()[:120]
    analitica.registrar("embed_vista", host)
    _volcar_analitica()


def _duracion(desde: datetime | None, now: datetime) -> str | None:
    """«23 min», «6 h 41 min», «3 d 2 h». None si no hay fecha válida."""
    if not desde:
        return None
    s = int((now - aware(desde)).total_seconds())
    if s < 0:
        return None
    m = s // 60
    if m < 1:
        return "menos de 1 min"
    if m < 60:
        return f"{m} min"
    h, m = divmod(m, 60)
    if h < 48:
        return f"{h} h {m:02d} min"
    return f"{h // 24} d {h % 24} h"


# ------------------------------------------------------------------ datos
def _corte(db: Session, sid: int, now: datetime) -> dict:
    """48 bloques de 30 min (24 h) con su estado, la disponibilidad y dónde empezó la falla actual."""
    inicio = now - timedelta(hours=24)
    bloques: dict[int, list[int]] = defaultdict(lambda: [0, 0])
    for bucket, checks, fails in db.execute(
            select(Aggregate5m.bucket, func.sum(Aggregate5m.checks), func.sum(Aggregate5m.fails))
            .where(Aggregate5m.service_id == sid, Aggregate5m.bucket >= inicio).group_by(Aggregate5m.bucket)):
        i = int((aware(bucket) - inicio).total_seconds() // 1800)
        if 0 <= i < 48:
            bloques[i][0] += checks or 0
            bloques[i][1] += fails or 0
    celdas, total, fallas = [], 0, 0
    for i in range(48):
        n, f = bloques.get(i, [0, 0])
        total, fallas = total + n, fallas + f
        frac = f / n if n else None
        celdas.append("none" if frac is None else "bad" if frac >= 0.5 else "warn" if frac > 0 else "ok")
    falla = None
    if celdas and celdas[-1] == "bad":
        falla = 47
        while falla > 0 and celdas[falla - 1] == "bad":
            falla -= 1
    disp = round(100 * (1 - fallas / total), 2) if total else None
    return {"celdas": celdas, "disponibilidad": disp, "falla": falla,
            "falla_hora": inicio + timedelta(minutes=30 * falla) if falla is not None else None}


def _resumenes(db: Session, slugs: list[str], now: datetime) -> dict[str, dict]:
    svcs = list(db.scalars(select(Service).where(Service.slug.in_(slugs), Service.active.is_(True))))
    res = publico.resumen(db, svcs, now) if svcs else {}
    return {svc.slug: {**res[svc.id], "id": svc.id} for svc in svcs}


CORTO = {"responde": "Funciona", "parcial": "Con problemas", "mantenimiento": "Mantenimiento", "incidente": "Caído",
         "sin_datos": "Sin datos"}


def nombre_corto(nombre: str, maximo: int = 14) -> str:
    """«Amazon Web Services (AWS)» → «AWS»; «Transbank / Webpay» → «Webpay»; recorta lo demás."""
    m = re.search(r"\(([^)]{2,8})\)", nombre)
    if m:
        return m.group(1)
    corto = nombre.split(" (")[0].split(" / ")[-1].strip()
    return corto if len(corto) <= maximo else corto[:maximo - 1].rstrip() + "…"


TONO_CATEGORIA = {"responde": "up", "parcial": "warn", "mantenimiento": "maint", "incidente": "down", "sin_datos": "none"}
TONO_FUNCION = {"operational": "up", "degraded_performance": "warn", "partial_outage": "warn",
                "major_outage": "down", "under_maintenance": "maint"}


def datos_senal(db: Session, slug: str, now: datetime) -> dict | None:
    e = _resumenes(db, [slug], now).get(slug)
    if e is None:
        return None
    return {**e, "tono": TONO_CATEGORIA.get(e["categoria"], "none"), "corto": CORTO.get(e["categoria"], e["resumen"]),
            "corte": _corte(db, e["id"], now),
            "duracion": _duracion(e["desde"], now)}


def datos_radar(db: Session, slugs: list[str], now: datetime) -> dict:
    res = _resumenes(db, slugs, now)
    nodos = [res[s] for s in slugs if s in res]
    n = len(nodos)
    cx, cy, r = 170, 104, 80
    for i, e in enumerate(nodos):
        a = -math.pi / 2 + 2 * math.pi * i / max(n, 1)
        x, y = cx + r * math.cos(a), cy + r * math.sin(a)
        e["tono"] = TONO_CATEGORIA.get(e["categoria"], "none")
        e["corto"], e["etiqueta"] = CORTO.get(e["categoria"], e["resumen"]), nombre_corto(e["nombre"])
        e["x"], e["y"] = round(x, 1), round(y, 1)
        e["ancla"] = "start" if math.cos(a) > 0.3 else "end" if math.cos(a) < -0.3 else "middle"
        e["lx"] = round(x + (14 if e["ancla"] == "start" else -14 if e["ancla"] == "end" else 0), 1)
        e["ly"] = round(y + (22 if math.sin(a) > 0.5 else -12 if math.sin(a) < -0.5 else 4), 1)
    funcionan = sum(e["categoria"] == "responde" for e in nodos)
    circ = 2 * math.pi * 30
    arcos, acumulado = [], 0.0
    for tono in ("up", "maint", "warn", "down", "none"):
        k = sum(e["tono"] == tono for e in nodos)
        if k:
            largo = circ * k / n
            arcos.append({"tono": tono, "largo": round(max(largo - 3, 1), 1), "inicio": round(-acumulado, 1)})
            acumulado += largo
    fallan = [e for e in nodos if e["tono"] in ("down", "warn", "maint")]
    for e in fallan:
        e["duracion"] = _duracion(e["desde"], now)
    return {"nodos": nodos, "funcionan": funcionan, "total": n, "arcos": arcos, "circ": round(circ, 1),
            "fallan": fallan, "centro": (cx, cy), "r": r}


def _fichas_pago(db: Session, now: datetime) -> list[dict]:
    filas = dict(db.execute(select(Service.slug, PaymentStatus).outerjoin(PaymentStatus, PaymentStatus.service_id == Service.id)
                            .where(Service.slug.in_(pagos.PROVEEDORES), Service.active.is_(True))).all())
    web = _resumenes(db, list(filas), now)
    out = []
    for slug in pagos.PROVEEDORES:
        if slug not in filas:
            continue
        f = pagos.ficha(slug, filas[slug], now)
        codigos = {x["nombre"]: x["codigo"] for x in f["funciones"]}
        nombre_principal = pagos.PROVEEDORES[slug]["funciones"][pagos.PROVEEDORES[slug]["principal"]]
        tono_pagos = TONO_FUNCION.get(codigos.get(nombre_principal), "none") if f["vigente"] else "none"
        if f["tono"] == "problemas" and tono_pagos == "up":
            tono_pagos = "warn"
        bancos = codigos.get("Bancos")
        etapas = [
            {"nombre": "Sitio", "tono": TONO_CATEGORIA.get(web.get(slug, {}).get("categoria"), "none")},
            {"nombre": "Pagos", "tono": tono_pagos},
            {"nombre": "Bancos", "tono": TONO_FUNCION.get(bancos, "none") if bancos and f["vigente"] else "none"},
        ]
        tono = "down" if tono_pagos == "down" else "warn" if f["tono"] == "problemas" else \
            "maint" if f["tono"] == "mantenimiento" else "up" if f["tono"] == "operativo" else "none"
        out.append({"slug": slug, "nombre": f["nombre"], "fuente": f["fuente"], "titular": f["titular"], "tono": tono,
                    "etapas": etapas, "aviso": f["aviso_principal"], "web": web.get(slug), "consultada": f["consultada"]})
    return out


def datos_pagos(db: Session, now: datetime) -> dict:
    return {"pasarelas": _fichas_pago(db, now)}


def datos_aviso(db: Session, slugs: list[str], now: datetime) -> dict | None:
    """El problema de pagos más grave entre las pasarelas pedidas, o None si no hay ninguno."""
    candidatos = []
    for p in _fichas_pago(db, now):
        if p["slug"] not in slugs:
            continue
        web = p["web"] or {}
        if p["tono"] in ("down", "warn"):
            aviso = p["aviso"] or {}
            desde = aviso.get("desde") or aviso.get("actualizado")
            desde = datetime.fromisoformat(desde) if isinstance(desde, str) else desde
            candidatos.append({"grave": p["tono"] == "down", "texto": p["titular"], "fuente": f"Informado por {p['fuente']}",
                               "desde": desde, "slug": p["slug"], "tono": p["tono"]})
        elif web.get("categoria") == "incidente":
            candidatos.append({"grave": True, "texto": f"El sitio de {p['nombre']} no responde",
                               "fuente": "Medido por isdown", "desde": web.get("desde"), "slug": p["slug"], "tono": "down"})
    if not candidatos:
        return None
    c = sorted(candidatos, key=lambda x: not x["grave"])[0]
    c["duracion"] = _duracion(c["desde"], now)
    return c


# ------------------------------------------------------------------ rutas
def _con_cache(clave: str, fabricar):
    dato = limites.CACHE.obtener(clave)
    if dato is None:
        dato = fabricar()
        if dato is not None:
            limites.CACHE.guardar(clave, dato)
    return dato


def _responder(request: Request, tipo: str, estilo: Estilo, **datos) -> Response:
    _vista(request)
    resp = _templates().TemplateResponse(request, "embed.html", _contexto(request, estilo, tipo=tipo, now=utcnow(), **datos))
    return _cabeceras(resp, max_age=60)


@router.get("/embed/acento.css", include_in_schema=False)
def acento_css(c: str = ACENTO_ISDOWN) -> Response:
    if not HEX_RE.match(c):
        c = ACENTO_ISDOWN
    css = f":root {{ --acento: #{c.lower()}; --acento-tinta: {_tinta(c)}; }}\n"
    resp = Response(css, media_type="text/css")
    resp.headers["Cache-Control"] = "public, max-age=86400"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    return resp


def _lista_slugs(texto: str, maximo: int) -> list[str] | None:
    slugs = list(dict.fromkeys(s.strip().lower() for s in texto.split(",") if s.strip()))
    if not slugs or len(slugs) > maximo or not all(SLUG_RE.match(s) for s in slugs):
        return None
    return slugs


@router.get("/embed/radar", response_class=HTMLResponse, include_in_schema=False)
def embed_radar(request: Request, servicios: str = "", titulo: str = "", db: Session = Depends(get_db)):
    estilo, slugs = _estilo(request.query_params), _lista_slugs(servicios, MAX_RADAR)
    if estilo is None or slugs is None or len(titulo) > 48:
        return _error(request, "Parámetros no válidos.", 400)
    if (bloqueo := _permitir(request)) is not None:
        return bloqueo
    datos = _con_cache("w-radar|" + ",".join(slugs), lambda: datos_radar(db, slugs, utcnow()))
    if not datos["total"]:
        return _error(request, "Ningún servicio encontrado.", 404)
    return _responder(request, "radar", estilo, radar=datos, titulo=titulo.strip() or "Servicios que usamos")


@router.get("/embed/pagos", response_class=HTMLResponse, include_in_schema=False)
def embed_pagos(request: Request, db: Session = Depends(get_db)):
    estilo = _estilo(request.query_params)
    if estilo is None:
        return _error(request, "Parámetros no válidos.", 400)
    if (bloqueo := _permitir(request)) is not None:
        return bloqueo
    return _responder(request, "pagos", estilo, pagos_w=_con_cache("w-pagos", lambda: datos_pagos(db, utcnow())))


@router.get("/embed/aviso", response_class=HTMLResponse, include_in_schema=False)
def embed_aviso(request: Request, servicios: str = "transbank,mercado-pago,khipu", vacio: str = "oculto",
                db: Session = Depends(get_db)):
    estilo, slugs = _estilo(request.query_params), _lista_slugs(servicios, 3)
    if estilo is None or slugs is None or not set(slugs) <= set(pagos.PROVEEDORES) or vacio not in {"oculto", "linea"}:
        return _error(request, "Parámetros no válidos.", 400)
    if (bloqueo := _permitir(request)) is not None:
        return bloqueo
    clave = "w-aviso|" + ",".join(sorted(slugs))
    aviso = limites.CACHE.obtener(clave)
    if aviso is None:
        aviso = datos_aviso(db, slugs, utcnow()) or {}
        limites.CACHE.guardar(clave, aviso)
    return _responder(request, "aviso", estilo, aviso=aviso or None, vacio=vacio)


@router.get("/embed/{slug}", response_class=HTMLResponse, include_in_schema=False)
def embed_servicio(request: Request, slug: str, v: str = "compacto", db: Session = Depends(get_db)):
    estilo = _estilo(request.query_params)
    if v not in ("senal", "compacto", "tarjeta") or estilo is None or not SLUG_RE.match(slug):
        return _error(request, "Parámetros no válidos.", 400)
    if (bloqueo := _permitir(request)) is not None:
        return bloqueo
    e = _con_cache(f"w-senal|{slug}", lambda: datos_senal(db, slug, utcnow()))
    if e is None:
        return _error(request, "Servicio no encontrado.", 404)
    return _responder(request, "senal" if v == "tarjeta" else v, estilo, e=e, v=v)


@router.get("/widgets", response_class=HTMLResponse, include_in_schema=False)
def widgets(request: Request):
    return _templates().TemplateResponse(request, "widgets.html", {
        "TIPOS": TIPOS, "OPCIONES": OPCIONES, "PUBLIC": _publico(), "MAX_RADAR": MAX_RADAR,
        "PROVEEDORES": pagos.PROVEEDORES})
