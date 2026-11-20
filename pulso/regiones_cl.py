"""Las 16 regiones de Chile, de norte a sur, para el mapa esquemático de reportes.

La base DB-IP entrega el nombre de la región en inglés o español y con variantes
("Santiago Metropolitan", "Región de Valparaíso", "Bio Bio"); aquí se reconocen por palabras clave.
"""
from __future__ import annotations

from .buscar import normalizar

# (clave, nombre corto, palabras que la identifican)
REGIONES = [
    ("XV", "Arica y Parinacota", ("arica", "parinacota")),
    ("I", "Tarapacá", ("tarapaca",)),
    ("II", "Antofagasta", ("antofagasta",)),
    ("III", "Atacama", ("atacama",)),
    ("IV", "Coquimbo", ("coquimbo",)),
    ("V", "Valparaíso", ("valparaiso",)),
    ("RM", "Metropolitana", ("metropolitan", "santiago")),
    ("VI", "O'Higgins", ("higgins",)),
    ("VII", "Maule", ("maule",)),
    ("XVI", "Ñuble", ("nuble",)),
    ("VIII", "Biobío", ("biobio", "bio bio")),
    ("IX", "Araucanía", ("araucania",)),
    ("XIV", "Los Ríos", ("los rios",)),
    ("X", "Los Lagos", ("los lagos",)),
    ("XI", "Aysén", ("aysen", "aisen")),
    ("XII", "Magallanes", ("magallanes",)),
]


def clave(region: str | None) -> str | None:
    """Clave de la región de Chile a partir del nombre que entrega la geolocalización."""
    n = normalizar(region or "")
    if not n:
        return None
    for k, _, palabras in REGIONES:
        if any(p in n for p in palabras):
            return k
    return None


def mapa(conteos: dict[str | None, int]) -> dict:
    """Filas de norte a sur con su cantidad e intensidad (0–4) para colorear, más el total."""
    por_clave: dict[str, int] = {}
    sin_region = 0
    for region, n in conteos.items():
        k = clave(region)
        if k:
            por_clave[k] = por_clave.get(k, 0) + n
        else:
            sin_region += n
    maximo = max(por_clave.values(), default=0)
    filas = []
    for k, nombre, _ in REGIONES:
        n = por_clave.get(k, 0)
        nivel = 0 if not n else min(4, 1 + int(3 * n / maximo)) if maximo else 0
        filas.append({"clave": k, "nombre": nombre, "n": n, "nivel": nivel})
    return {"filas": filas, "total": sum(por_clave.values()), "sin_region": sin_region}
