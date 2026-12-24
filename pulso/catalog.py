"""Catálogo de servicios: archivos TOML de semilla + ediciones del panel de administración.

* Se leen todos los `*.toml` de la carpeta del catálogo (o un archivo, si la ruta es un archivo).
* Un servicio nuevo del TOML se crea; uno existente se actualiza desde el TOML **solo si nadie lo
  editó en el panel** (`edited_by_admin`). Lo editado en el panel siempre manda.
* Un servicio que sale del TOML se desactiva (se conserva su historial), salvo que lo haya creado
  o editado el panel.
"""
from __future__ import annotations

import re
import tomllib
from pathlib import Path
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Service

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,79}$")
CATEGORIES = ["Infraestructura", "Mensajería y redes", "Correo y trabajo", "Inteligencia artificial", "Bancos", "Pagos",
              "Gobierno", "Justicia", "Municipios", "Telecomunicaciones", "Servicios básicos", "Salud y previsión", "Compras", "Transporte",
              "Envíos", "Entretenimiento", "Juegos", "Noticias", "Educación", "Viajes"]
COUNTRIES = ["CL", "AR", "MX", "PE", "CO", "BR", "global"]


class CatalogError(ValueError):
    pass


def validate(item: dict, where: str = "") -> dict:
    """Valida y normaliza un servicio (del TOML o del panel). Lanza CatalogError."""
    slug = (item.get("slug") or "").strip()
    if not SLUG_RE.match(slug):
        raise CatalogError(f"{where}slug inválido: {slug!r} (minúsculas, números y guiones)")
    name = (item.get("nombre") or "").strip()
    if not 2 <= len(name) <= 120:
        raise CatalogError(f"{slug}: el nombre debe tener entre 2 y 120 caracteres")
    url = (item.get("url") or "").strip()
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or "." not in parts.hostname or parts.username or parts.password \
            or parts.port not in (None, 443) or len(url) > 300:
        raise CatalogError(f"{slug}: la URL debe ser https://dominio/… sin credenciales ni puertos raros")
    sp = (item.get("estado_oficial") or "").strip() or None
    if sp and not (sp in ("gcp", "aws", "azure") or sp.startswith("statuspage:https://")):
        raise CatalogError(f"{slug}: estado_oficial no reconocido: {sp}")
    country = item.get("pais") or "global"
    if country not in COUNTRIES:
        raise CatalogError(f"{slug}: país no reconocido: {country}")
    category = item.get("categoria") or "Otros"
    asns = item.get("asn") or []
    if not isinstance(asns, list) or not all(isinstance(a, int) and 0 < a < 2 ** 32 for a in asns):
        raise CatalogError(f"{slug}: asn debe ser una lista de números")
    aliases = [a.strip().lower() for a in item.get("alias", []) if isinstance(a, str) and a.strip()][:20]
    provider = (item.get("proveedor") or "").strip() or None
    if provider and not SLUG_RE.match(provider):
        raise CatalogError(f"{slug}: clave de proveedor inválida")
    contenido = _validar_contenido(item.get("contenido"), slug)
    render = (item.get("render") or "http").strip().lower()
    if render not in ("http", "browser", "auto"):
        raise CatalogError(f"{slug}: render debe ser 'http', 'browser' o 'auto'")
    return {"slug": slug, "name": name, "category": category, "country": country, "url": url, "statuspage": sp,
            "provider_key": provider, "is_provider": category == "Infraestructura", "aliases": aliases,
            "asns": asns or None, "contenido": contenido, "render": render}


def _validar_contenido(valor, slug: str) -> dict | None:
    """Contenido esperado de la página final. Todo es opcional; una lista vacía no se guarda."""
    if valor is None:
        return None
    if not isinstance(valor, dict):
        raise CatalogError(f"{slug}: contenido debe ser una tabla")
    out: dict = {}
    for clave, maximo in (("debe_contener", 8), ("no_debe_contener", 8), ("mantenimiento", 6),
                          ("hosts_finales", 8)):
        lista = valor.get(clave) or []
        if not isinstance(lista, list) or not all(isinstance(x, str) and 1 <= len(x.strip()) <= 200 for x in lista):
            raise CatalogError(f"{slug}: contenido.{clave} debe ser una lista de textos de 1 a 200 caracteres")
        limpia = [x.strip() for x in lista if x.strip()][:maximo]
        if limpia:
            out[clave] = limpia
    minimo = valor.get("min_bytes")
    if minimo is not None:
        if not isinstance(minimo, int) or not 0 <= minimo <= 5_000_000:
            raise CatalogError(f"{slug}: contenido.min_bytes debe ser un entero entre 0 y 5000000")
        if minimo:
            out["min_bytes"] = minimo
    return out or None


def parse(path: str | Path) -> list[dict]:
    path = Path(path)
    files = sorted(path.glob("*.toml")) if path.is_dir() else [path]
    if not files:
        raise CatalogError(f"no hay archivos .toml en {path}")
    out, seen = [], set()
    for f in files:
        data = tomllib.loads(f.read_text(encoding="utf-8"))
        for i, item in enumerate(data.get("servicio", []), 1):
            it = validate(item, f"{f.name} #{i}: ")
            if it["slug"] in seen:
                raise CatalogError(f"{f.name}: slug repetido: {it['slug']}")
            seen.add(it["slug"])
            out.append(it)
    return out


def sync(s: Session, path: str | Path) -> dict:
    items = parse(path)
    existing = {x.slug: x for x in s.scalars(select(Service))}
    created = updated = kept = 0
    for it in items:
        svc = existing.pop(it["slug"], None)
        if svc is None:
            s.add(Service(**it, active=True))
            created += 1
        elif svc.edited_by_admin:
            kept += 1  # lo editado en el panel manda
        else:
            for k, v in it.items():
                setattr(svc, k, v)
            svc.active = True
            updated += 1
    deactivated = 0
    for svc in existing.values():
        if not svc.edited_by_admin and svc.active:
            svc.active = False
            deactivated += 1
    s.flush()
    return {"creados": created, "actualizados": updated, "editados_en_panel": kept, "desactivados": deactivated}
