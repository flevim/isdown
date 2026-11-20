"""Ubicación aproximada de quien reporta (país, región, ciudad). La IP se usa solo en memoria
durante la petición y nunca se guarda.

Fuentes (PULSO_GEO_SOURCE):
* "dbip": base DB-IP City Lite (CC BY 4.0, gratuita incluso para uso comercial, exige mención con
  enlace a DB-IP.com en las páginas que muestran el resultado). Archivo .mmdb en PULSO_GEOIP_DB_PATH.
* "cloudflare": cabeceras de ubicación del visitante de Cloudflare (cf-ipcountry, cf-region,
  cf-ipcity). Úselo SOLO si el sitio recibe tráfico únicamente a través de Cloudflare; si no,
  cualquiera podría falsificar esas cabeceras.
* "ninguna": no se registra ubicación.
"""
from __future__ import annotations

import ipaddress
import logging
import threading
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

from .config import get_settings

log = logging.getLogger(__name__)
_reader = None
_reader_path = None
_lock = threading.Lock()


@dataclass(frozen=True)
class Place:
    country: str | None = None
    region: str | None = None
    city: str | None = None

    @property
    def label(self) -> str:
        return ", ".join(x for x in (self.city, self.region) if x) or (self.country or "")


def _clean(v: str | None, n: int = 80) -> str | None:
    if not v:
        return None
    v = unquote(v).strip()
    return v[:n] if v and v.upper() not in ("XX", "T1") else None


_reader_mtime = 0.0


def _dbip_reader():
    """Abre la base y la reabre si el archivo cambió (actualización mensual sin reiniciar)."""
    global _reader, _reader_path, _reader_mtime
    path = get_settings().geoip_db_path
    with _lock:
        p = Path(path)
        if not p.is_file():
            return None
        mtime = p.stat().st_mtime
        if _reader is not None and _reader_path == path and _reader_mtime == mtime:
            return _reader
        import maxminddb

        _reader, _reader_path, _reader_mtime = maxminddb.open_database(path), path, mtime
        log.info("base de geolocalización cargada: %s", path)
        return _reader


# DB-IP Lite trae los nombres en inglés: se traducen los que cambian.
REGION_ES = {
    "Santiago Metropolitan": "Región Metropolitana", "Santiago Metropolitan Region": "Región Metropolitana",
    "Araucania": "Araucanía", "Bio Bio": "Biobío", "Biobio": "Biobío", "Nuble": "Ñuble",
    "Libertador General Bernardo O'Higgins": "O'Higgins", "Aysen": "Aysén",
    "Magallanes y la Antartica Chilena": "Magallanes", "Mexico City": "Ciudad de México",
    "Buenos Aires F.D.": "Ciudad de Buenos Aires", "Bogota D.C.": "Bogotá",
}


def _es(name: str | None) -> str | None:
    if not name:
        return name
    name = REGION_ES.get(name, name)
    for suffix in (" Region", " Province", " Department"):
        if name.endswith(suffix):
            name = name[: -len(suffix)]
    return REGION_ES.get(name, name)


def from_record(rec: dict | None) -> Place:
    if not rec:
        return Place()
    country = (rec.get("country") or {}).get("iso_code")
    subs = rec.get("subdivisions") or []
    region = (subs[0].get("names") or {}).get("es") or (subs[0].get("names") or {}).get("en") if subs else None
    names = (rec.get("city") or {}).get("names") or {}
    city = names.get("es") or names.get("en")
    return Place(_clean(country, 2), _clean(_es(region)), _clean(_es(city)))


def locate(ip: str | None, headers) -> Place:
    src = get_settings().geo_source
    if src == "cloudflare":
        return Place(_clean(headers.get("cf-ipcountry"), 2), _clean(headers.get("cf-region")),
                     _clean(headers.get("cf-ipcity")))
    if src == "dbip" and ip:
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            return Place()
        if not addr.is_global:
            return Place()
        reader = _dbip_reader()
        if reader is None:
            return Place()
        try:
            return from_record(reader.get(ip))
        except (ValueError, KeyError):
            return Place()
    return Place()
