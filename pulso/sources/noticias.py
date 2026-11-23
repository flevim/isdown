"""Cobertura editorial reciente sobre servicios. Contexto para las fichas públicas."""
from __future__ import annotations

import html
import re
import unicodedata
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit, urlunsplit

import httpx
from sqlalchemy.orm import Session

from ..models import SchedulerRun

REGISTRO = "cobertura-publica"
MAX_EDAD = timedelta(hours=6)
MAX_SILENCIO = timedelta(minutes=20)
MAX_RSS = 2_000_000
FUENTES = {
    "latercera": ("La Tercera", "https://www.latercera.com/arc/outboundfeeds/rss/?outputType=xml", "latercera.com"),
    "cooperativa": ("Cooperativa", "https://www.cooperativa.cl/noticias/site/tax/port/all/rss_3___1.xml", "cooperativa.cl"),
    "diario-financiero": ("Diario Financiero", "https://www.df.cl/noticias/site/list/port/rss.xml", "df.cl"),
}
SERVICIOS = {
    "transbank": r"\bwebpay(?: plus)?\b",
    "mercado-pago": r"\bmercado ?pago\b",
    "khipu": r"\bkhipu\b",
    "bancoestado": r"\b(?:banco ?estado|cuenta ?rut)\b",
    "claveunica": r"\bclave ?unica\b",
    "sii": r"\b(?:sii|servicio de impuestos internos)\b",
    "whatsapp": r"\bwhatsapp\b",
    "instagram": r"\binstagram\b",
    "microsoft-365": r"\b(?:microsoft 365|office 365)\b",
    "microsoft-teams": r"\bmicrosoft teams\b",
}
COMPARTIDOS = {"mercado-pago", "khipu"}
PAGOS = {"transbank", *COMPARTIDOS}
FALLA = re.compile(r"\b(?:caid[ao]s?|intermiten\w*|fallas?|fallos?|indisponibil\w*|no (?:funciona|carga|responde)|"
                   r"fuera de servicio|sin servicio|rechazos (?:de|en) (?:los )?pagos|errores? al pagar|"
                   r"(?:reportan?|presentan?|sufren?) problemas|problemas (?:de acceso|de conexion|para pagar|en pagos))\b")
PASIVO = re.compile(r"\b(?:como saber|que hacer|por que ocurre|guia|tutorial|desmiente\w*|restablec\w*|"
                    r"normaliz\w*|volvio a funcionar|funciona con normalidad|opera(?:n|ndo)? normalmente|"
                    r"no esta caid[ao]|sin (?:fallas|problemas|intermitencias)|manteni(?:cion|miento)|"
                    r"programad\w*|ayer|historica|recordando|sancion por|descuentos|ofertas|"
                    r"caida (?:del precio|de las (?:acciones|ventas)))\b")
PAIS_CL = re.compile(r"\b(?:chile|chilen[oa]s?|bancoestado|banco de chile|mlc)\b")
OTRO_PAIS = re.compile(r"\b(?:argentina|argentinos?|buenos aires|peru|mexico|brasil|uruguay|colombia|mla|mlb|mlm|mlu|mco|mpe)\b")
PRESENCIAL = re.compile(r"\b(?:point|terminal(?:es)?|pos|qr|cajeros?|presencial(?:es)?|ambiente de (?:integracion|pruebas))\b")
ONLINE = re.compile(r"\b(?:online|en linea|checkout|compras por internet)\b")


def _texto(entrada: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]*>", " ", entrada)).split())


def _normal(entrada: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", entrada.casefold()) if not unicodedata.combining(c))


def _servicios(titulo: str, resumen: str) -> list[str]:
    titulo_normal = _normal(titulo)
    if "?" in titulo or PASIVO.search(titulo_normal) or not FALLA.search(titulo_normal):
        return []
    detalle = _normal(resumen)
    encontrados = []
    for slug, alias in SERVICIOS.items():
        texto = titulo_normal
        if slug == "transbank" and not re.search(alias, texto) and re.search(r"\btransbank\b", texto):
            # Acepta una mención expresa de Webpay en la entradilla de una noticia sobre Transbank.
            texto = next((frase for frase in re.split(r"[.!?]\s+", detalle)
                          if re.search(alias, frase) and FALLA.search(frase) and not PASIVO.search(frase)), "")
        coincide = re.search(alias, texto)
        if not coincide or not FALLA.search(texto[max(0, coincide.start() - 60):coincide.end() + 60]):
            continue
        if slug in PAGOS and PRESENCIAL.search(texto) and not ONLINE.search(texto):
            continue
        if slug in COMPARTIDOS and (not PAIS_CL.search(texto) or OTRO_PAIS.search(texto)):
            continue
        if slug == "mercado-pago" and not ONLINE.search(texto):
            continue
        if slug == "transbank" and OTRO_PAIS.search(texto):
            continue
        encontrados.append(slug)
    return encontrados


def _enlace(uri: str, dominio: str) -> str | None:
    try:
        url = urlsplit(uri.strip())
    except ValueError:
        return None
    if (url.scheme not in {"http", "https"} or url.netloc.lower() not in {dominio, f"www.{dominio}"}
            or not url.path.strip("/")):
        return None
    return urlunsplit(("https", f"www.{dominio}", url.path, "", ""))


def leer_rss(origen: str, xml: bytes, ahora: datetime) -> list[dict]:
    nombre, _, dominio = FUENTES[origen]
    # Los canales elegidos usan RSS sin DTD. Evita interpretar entidades de un documento externo.
    if b"<!doctype" in xml.lower() or b"<!entity" in xml.lower():
        raise ValueError("El canal RSS contiene una declaración inesperada")
    canal = ET.fromstring(xml).find("channel")
    if canal is None:
        raise ValueError("La fuente no entregó un canal RSS")
    notas = {}
    for item in canal.findall("item")[:150]:
        try:
            fecha = parsedate_to_datetime(item.findtext("pubDate", ""))
        except (TypeError, ValueError, OverflowError):
            continue
        if fecha.tzinfo is None or not ahora - MAX_EDAD <= fecha <= ahora:
            continue
        uri = _enlace(item.findtext("link", ""), dominio)
        if uri is None:
            continue
        titulo = _texto(item.findtext("title", ""))
        servicios = _servicios(titulo, _texto(item.findtext("description", "")))
        if servicios:
            notas[uri] = {"titulo": titulo[:180], "url": uri, "medio": nombre, "servicios": servicios,
                          "publicado": fecha.astimezone(timezone.utc).isoformat()}
    return list(notas.values())


def _leer_fuente(origen: str, ahora: datetime) -> tuple[str, dict | None]:
    _, url, _ = FUENTES[origen]
    try:
        contenido = bytearray()
        with httpx.stream("GET", url, timeout=7, trust_env=False,
                          headers={"User-Agent": "isdownMonitor/1.0 (+https://isdown.duckdns.org/metodologia)"}) as r:
            r.raise_for_status()
            for parte in r.iter_bytes():
                if len(contenido) + len(parte) > MAX_RSS:
                    raise ValueError("El canal RSS es demasiado grande")
                contenido.extend(parte)
        notas = leer_rss(origen, bytes(contenido), ahora)
        return origen, {"leido": ahora.isoformat(), "notas": notas}
    except (httpx.HTTPError, ET.ParseError, ValueError):
        return origen, None


def consultar(anteriores: dict, ahora: datetime) -> tuple[dict, dict]:
    fuentes = {}
    correctas = 0
    fallidas = []
    with ThreadPoolExecutor(max_workers=len(FUENTES)) as pool:
        for origen, lectura in pool.map(_leer_fuente, FUENTES, (ahora for _ in FUENTES)):
            if lectura is None:
                fallidas.append(origen)
                previa = anteriores.get(origen)
                if previa and ahora - datetime.fromisoformat(previa["leido"]) <= MAX_SILENCIO:
                    fuentes[origen] = previa
                continue
            fuentes[origen] = lectura
            correctas += 1
    return fuentes, {"leidas": correctas, "sin_lectura": fallidas,
                     "notas_vigentes": sum(len(o["notas"]) for o in fuentes.values())}


def vigentes(db: Session, ahora: datetime) -> dict[str, list[dict]]:
    registro = db.get(SchedulerRun, REGISTRO)
    if not registro:
        return {}
    por_servicio: dict[str, list[dict]] = {}
    for lectura in registro.last_result.values():
        leido = datetime.fromisoformat(lectura["leido"])
        if not ahora - MAX_SILENCIO <= leido <= ahora:
            continue
        for nota in lectura["notas"]:
            fecha = datetime.fromisoformat(nota["publicado"])
            if not ahora - MAX_EDAD <= fecha <= ahora:
                continue
            for slug in nota["servicios"]:
                por_servicio.setdefault(slug, []).append({k: nota[k] for k in ("medio", "titulo", "url", "publicado")})
    return {slug: sorted(filas, key=lambda n: n["publicado"], reverse=True)[:4] for slug, filas in por_servicio.items()}
