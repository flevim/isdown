"""Datos del grafo de red de la portada («Network Observatory»).

Solo usa lo que el motor ya calculó: estados, latencias por ubicación y dependencias detectadas
(DNS, CDN, alojamiento). No mide nada, no inventa enlaces entre servicios y no agrega consultas
pesadas: una lectura de la tabla `dependencies` filtrada por los nodos visibles.
"""
from __future__ import annotations

import math
from statistics import median

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import aware
from ..models import Dependency, Service, ServiceState
from ..sources.deps import PROVIDER_ALIASES

# Anillo interior: pagos y bancos de Chile. Anillo exterior: infraestructura, mensajería,
# telecomunicaciones y gobierno. Si un servicio no existe en el catálogo, simplemente no se dibuja.
INTERIOR = ("transbank", "mercado-pago", "khipu", "bancoestado", "santander-chile")
EXTERIOR = ("aws", "cloudflare", "google-cloud", "whatsapp", "entel", "movistar-chile", "claveunica", "sii")
NOMBRE_CORTO = {"transbank": "Webpay", "aws": "AWS", "sii": "SII", "santander-chile": "Santander",
                "movistar-chile": "Movistar", "mercado-pago": "Mercado Pago", "google-cloud": "Google Cloud"}
MAX_NODOS = 16  # con muchas fallas el grafo crece hasta aquí; el resto se cuenta y se lista en el feed
CENTRO, R_INT, R_EXT = 320, 138, 230
ORDEN_ESTADO = ("operativo", "mantenimiento", "degradado", "problemas", "caido", "desconocido")


def _corto(svc: Service) -> str:
    if svc.slug in NOMBRE_CORTO:
        return NOMBRE_CORTO[svc.slug]
    nombre = svc.name.split(" (")[0]
    return nombre if len(nombre) <= 16 else nombre[:15].rstrip() + "…"


def observacion(st: ServiceState | None, estado: str) -> dict:
    """Las mismas métricas para el HTML inicial y su refresco, sin consultas extra."""
    regiones = (st.regions or {}) if st and estado != "desconocido" else {}
    latencias = [r["latencia_ms"] for r in regiones.values() if r.get("latencia_ms") is not None]
    return {
        "latencia": round(median(latencias)) if latencias else None,
        "evaluado": aware(st.updated_at).isoformat() if st and estado != "desconocido" else "",
        "ubicaciones": sum(reg.get("estado") not in (None, "desconocido", "restringido", "sin_alcance") for reg in regiones.values()),
    }


def _posiciones(n: int, radio: int, giro: float) -> list[tuple[float, float, float]]:
    out = []
    for i in range(n):
        ang = giro + 2 * math.pi * i / max(n, 1)
        out.append((round(CENTRO + radio * math.cos(ang), 1), round(CENTRO + radio * math.sin(ang), 1), ang))
    return out


def red_portada(db: Session, rows: list[tuple[Service, ServiceState | None]], estado, fallando_slugs: list[str]) -> dict:
    """`estado(st)` es la función de la app que considera la frescura del motor."""
    por_slug = {svc.slug: (svc, st) for svc, st in rows}
    # Lo que falla tiene prioridad: siempre entra al grafo, aunque no sea uno de los fijos.
    # Primero ocupa el lugar de un fijo del anillo exterior que funciona; si fallan muchos,
    # el anillo crece hasta MAX_NODOS y el resto se cuenta aparte.
    fallan = [s for s in dict.fromkeys(fallando_slugs) if s in por_slug]
    interior = [s for s in INTERIOR if s in por_slug]
    fijos = [s for s in EXTERIOR if s in por_slug]
    extras = [s for s in fallan if s not in interior and s not in fijos]
    fijos_fallando = [s for s in fijos if s in fallan]
    cupo = max(len(fijos), min(MAX_NODOS - len(interior), len(extras) + len(fijos_fallando)))
    elegidos = set((fijos_fallando + extras + [s for s in fijos if s not in fallan])[:cupo])
    exterior = [s for s in fijos if s in elegidos] + [s for s in extras if s in elegidos]
    fuera = sum(s not in elegidos for s in extras)
    nodos = []
    for anillo, slugs, radio, giro in (("interior", interior, R_INT, -math.pi / 2),
                                      ("exterior", exterior, R_EXT, -math.pi / 2 + math.pi / max(len(exterior), 1))):
        for slug, (x, y, ang) in zip(slugs, _posiciones(len(slugs), radio, giro)):
            svc, st = por_slug[slug]
            e = estado(st)
            # etiqueta afuera del nodo, alineada según el lado del círculo
            ly = y + 31 if math.sin(ang) >= 0 else y - 22
            lx, ancla = x, "middle"
            if x < 132:
                lx, ancla = x - 9, "start"
            elif x > 508:
                lx, ancla = x + 9, "end"
            nodos.append({
                "slug": slug, "nombre": svc.name, "corto": _corto(svc), "categoria": svc.category,
                "estado": e, "anillo": anillo, "x": x, "y": y, "lx": round(lx, 1), "ly": round(ly, 1),
                "ancla": ancla, "reportes": st.reports_recent if st and e != "desconocido" else None,
                **observacion(st, e),
            })
    # Dependencias reales detectadas entre nodos visibles: servicio → proveedor (p. ej. «usa Cloudflare»).
    visibles = {n["slug"]: n for n in nodos}
    proveedores = {}
    for slug, n in visibles.items():
        svc = por_slug[slug][0]
        if svc.is_provider and svc.provider_key:
            for k in (svc.provider_key, *PROVIDER_ALIASES.get(svc.provider_key, [])):
                proveedores[k] = slug
    enlaces = []
    if proveedores:
        ids = {por_slug[s][0].id: s for s in visibles}
        vistos = set()
        for d in db.scalars(select(Dependency).where(Dependency.service_id.in_(ids), Dependency.provider_key.in_(proveedores))):
            desde, hacia = ids[d.service_id], proveedores[d.provider_key]
            if desde != hacia and (desde, hacia) not in vistos:
                vistos.add((desde, hacia))
                a, b = visibles[desde], visibles[hacia]
                enlaces.append({"desde": desde, "hacia": hacia, "tipo": d.kind,
                                "x1": a["x"], "y1": a["y"], "x2": b["x"], "y2": b["y"]})
    # Anillo del núcleo: la proporción real de los servicios en cada estado.
    total = len(rows) or 1
    conteo = {e: 0 for e in ORDEN_ESTADO}
    for _, st in rows:
        conteo[estado(st)] = conteo.get(estado(st), 0) + 1
    circ = 2 * math.pi * 52
    arcos, acumulado = [], 0.0
    for e in ORDEN_ESTADO:
        largo = circ * conteo[e] / total
        arcos.append({"estado": e, "n": conteo[e], "largo": round(max(largo - 1.5, 0), 2), "inicio": round(-acumulado, 2)})
        acumulado += largo
    return {"nodos": nodos, "enlaces": enlaces, "arcos": arcos, "circ": round(circ, 2), "total": len(rows),
            "centro": CENTRO, "r_int": R_INT, "r_ext": R_EXT, "fuera": fuera,
            "priorizados": [s for s in extras if s in elegidos]}
