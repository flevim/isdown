"""Búsqueda predictiva y tolerante a errores.

Encuentra un servicio aunque el nombre no esté exacto: sin acentos ni mayúsculas, con palabras
incompletas ("banco est"), sin espacios ("mercadopago"), con letras de más, de menos o cambiadas
("whatsap", "bancoetado", "netflx") y por su dirección web ("bci.cl"). Busca en el nombre, el
identificador, los alias del catálogo y el dominio.

Puntaje (mayor es mejor):
  100 igual · 90 empieza igual · 80 una palabra empieza igual · 70 contenido
  60 todas las palabras buscadas aparecen · 35–55 parecido (errores de tipeo)
"""
from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher
from urllib.parse import urlparse

EXACTO = 60          # desde aquí el resultado contiene lo buscado; abajo es "parecido"
PARECIDO_MIN = 0.75  # similitud mínima para aceptar un error de tipeo

_TLD = {"com", "cl", "ar", "mx", "pe", "co", "br", "org", "net", "gob", "gov", "io", "app", "tv", "www"}


def normalizar(texto: str) -> str:
    t = unicodedata.normalize("NFKD", (texto or "").lower())
    t = "".join(c for c in t if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


def _dominio(url: str) -> str:
    host = (urlparse(url or "").hostname or "").lower()
    partes = [p for p in host.split(".") if p and p not in _TLD]
    return " ".join(partes)


def textos(nombre: str, slug: str, alias: list[str] | None, url: str) -> list[str]:
    """Formas normalizadas en las que se puede buscar un servicio."""
    out = [normalizar(nombre), normalizar(slug), _dominio(url)]
    out += [normalizar(a) for a in (alias or [])]
    return [t for t in dict.fromkeys(out) if t]


def _parecido(q: str, t: str) -> float:
    """Mejor similitud entre lo buscado y el texto completo, cada palabra o un trozo del mismo largo."""
    tc = t.replace(" ", "")
    cands = [tc, *t.split()]
    n = len(q)
    if len(tc) > n:
        cands += [tc[i:i + m] for m in (n - 1, n, n + 1) if m > 2 for i in range(0, len(tc) - m + 1)]
    return max((SequenceMatcher(None, q, c).ratio() for c in cands), default=0.0)


def puntaje(consulta: str, formas: list[str]) -> float:
    q = normalizar(consulta)
    if " " in q:  # "bci.cl" o "www.sii.cl": sin www ni terminación de dominio
        q = " ".join(w for w in q.split() if w not in _TLD) or q
    if not q:
        return 0.0
    qc = q.replace(" ", "")
    palabras = q.split()
    mejor = 0.0
    for t in formas:
        tc = t.replace(" ", "")
        if qc == tc:
            return 100.0
        if tc.startswith(qc):
            mejor = max(mejor, 90.0)
        elif any(w.startswith(qc) for w in t.split()):
            mejor = max(mejor, 80.0)
        elif qc in tc and len(qc) >= 3:
            mejor = max(mejor, 70.0)
        elif len(palabras) > 1 and all(any(w.startswith(p) or p in w for w in t.split()) for p in palabras):
            mejor = max(mejor, 60.0)
    if mejor or len(qc) < 3:
        return mejor
    sim = max(_parecido(qc, t) for t in formas)
    # Las consultas cortas necesitan más parecido para no traer cualquier cosa.
    minimo = PARECIDO_MIN if len(qc) >= 5 else 0.85
    return 35.0 + (sim - minimo) / (1 - minimo) * 20.0 if sim >= minimo else 0.0


def buscar(consulta: str, servicios: list, limite: int | None = None) -> list[tuple[float, object]]:
    """Ordena los servicios por relevancia. Si hay coincidencias que contienen lo buscado, no
    mezcla las "parecidas" (evita ruido); si no hay ninguna, devuelve las parecidas."""
    hits = []
    for s in servicios:
        p = puntaje(consulta, textos(s.name, s.slug, s.aliases, s.url))
        if p > 0:
            hits.append((p, s))
    if any(p >= EXACTO for p, _ in hits):
        hits = [h for h in hits if h[0] >= EXACTO]
    hits.sort(key=lambda h: (-h[0], len(h[1].name), h[1].name))
    return hits[:limite] if limite else hits
