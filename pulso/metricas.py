"""Métricas de la red de sondas: restricciones, latencia, cobertura efectiva, failover y breakers.

Se calculan desde lo que ya se guarda (Check, ServiceState, ProbeBreaker). Sin datos personales."""
from __future__ import annotations

import statistics
from collections import defaultdict
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import evidencia, sondas
from .db import utcnow
from .models import Check, ProbeBreaker, Service, ServiceState

TOP = 15


def calcular(s: Session, now: datetime | None = None, horas: int = 24) -> dict:
    now = now or utcnow()
    desde = now - timedelta(hours=horas)
    slugs = dict(s.execute(select(Service.id, Service.slug).where(Service.active.is_(True))).all())
    total: dict[tuple[int, str], int] = defaultdict(int)
    restringidas: dict[tuple[int, str], int] = defaultdict(int)
    lat: dict[str, list[int]] = defaultdict(list)
    for sid, region, kind, code, detalle, ms in s.execute(
            select(Check.service_id, Check.region, Check.kind, Check.status_code, Check.detail, Check.latency_ms)
            .where(Check.ts >= desde)).all():
        total[(sid, region)] += 1
        if evidencia.clasificar(kind, code, detalle).restringida:
            restringidas[(sid, region)] += 1
        elif kind == "ok" and ms is not None:
            lat[region].append(ms)
    por_par = sorted(({"servicio": slugs.get(sid, str(sid)), "sonda": reg, "mediciones": n, "restringidas": restringidas[(sid, reg)],
                       "tasa_restriccion": round(restringidas[(sid, reg)] / n, 4)}
                      for (sid, reg), n in total.items() if restringidas[(sid, reg)]),
                     key=lambda x: -x["restringidas"])[:TOP]
    por_sonda: dict[str, dict] = {}
    for (sid, reg), n in total.items():
        d = por_sonda.setdefault(reg, {"mediciones": 0, "restringidas": 0})
        d["mediciones"] += n
        d["restringidas"] += restringidas[(sid, reg)]
    for reg, d in por_sonda.items():
        d["tasa_restriccion"] = round(d["restringidas"] / d["mediciones"], 4) if d["mediciones"] else 0
        xs = sorted(lat.get(reg, []))
        d["latencia_ms"] = {"mediana": int(statistics.median(xs)) if xs else None,
                            "p95": xs[int(0.95 * (len(xs) - 1))] if xs else None}
    # Cobertura efectiva: servicios verificados por al menos 2 redes independientes que de verdad pudieron medirlos.
    niveles: dict[str, int] = defaultdict(int)
    sin_alcance: dict[str, int] = defaultdict(int)  # pares (servicio, red) sin alcance, por red
    for st in s.scalars(select(ServiceState).where(ServiceState.service_id.in_(list(slugs)))):
        niveles[evidencia.resumen(st.regions or {}, sondas.red)["nivel"]] += 1
        for reg in {sondas.red(r) for r, info in (st.regions or {}).items() if info.get("estado") == "sin_alcance"}:
            sin_alcance[reg] += 1
    n = len(slugs) or 1
    breakers = defaultdict(int)
    for row in s.scalars(select(ProbeBreaker)):
        breakers[row.state] += 1
    return {
        "generado": now.isoformat(), "ventana_horas": horas,
        "restricciones_por_sonda": por_sonda, "restricciones_por_servicio_y_sonda": por_par,
        "cobertura_efectiva": {"servicios": len(slugs), "niveles": dict(niveles),
                               "con_2_o_mas_redes": niveles["confirmado"] + niveles["incidente"],
                               "porcentaje": round(100 * (niveles["confirmado"] + niveles["incidente"]) / n, 1)},
        "redes_sin_alcance": {"pares_servicio_red": sum(sin_alcance.values()), "por_red": dict(sorted(sin_alcance.items()))},
        "failover": {"activaciones_totales": int(s.scalar(select(func.coalesce(func.sum(ProbeBreaker.failovers), 0))) or 0)},
        "circuit_breakers": {"CLOSED": breakers["CLOSED"], "OPEN": breakers["OPEN"], "HALF_OPEN": breakers["HALF_OPEN"],
                             "aperturas_totales": int(s.scalar(select(func.coalesce(func.sum(ProbeBreaker.opened_count), 0))) or 0)},
        # Mediciones con restricción que ya no se cuentan ni como caída ni como disponibilidad.
        "falsos_positivos_evitados": sum(d["restringidas"] for d in por_sonda.values()),
    }
