"""Tareas periódicas del servidor central.

    python -m pulso.scheduler

* cada 30 s  : recalcular estados e incidentes (status.run)
* cada 2 min : leer páginas de estado oficiales
* cada 5 min : agregar revisiones en bloques de 5 minutos
* cada 6 h   : actualizar el mapa de dependencias (DNS y alojamiento)
* cada 1 h   : borrar datos antiguos
"""
from __future__ import annotations

import logging
import signal
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from urllib.parse import urlsplit

from sqlalchemy import delete, func, select

from . import catalog, status
from .config import get_settings
from .db import aware, create_all, session_scope, utcnow
from .models import Aggregate5m, Check, Dependency, OfficialStatus, Report, SchedulerRun, Service
from .sources import deps, official

log = logging.getLogger("pulso.programador")
_stop = False


def _mark(name: str, result: dict) -> None:
    with session_scope() as s:
        row = s.get(SchedulerRun, name) or SchedulerRun(name=name)
        row.last_run_at, row.last_result = utcnow(), result
        s.add(row)


def task_status() -> dict:
    with session_scope() as s:
        res = status.run(s)
    eventos = res.pop("eventos", [])
    if eventos:  # se avisa después de guardar, fuera de la transacción
        from . import avisos

        avisos.avisar_eventos(eventos)
        res["avisos"] = len(eventos)
    return res


def task_official() -> dict:
    with session_scope() as s:
        items = [(svc.id, svc.statuspage) for svc in s.scalars(select(Service).where(
            Service.active.is_(True), Service.statuspage.is_not(None)))]

    def one(item):
        sid, spec = item
        try:
            return sid, official.fetch(spec), ""
        except Exception as exc:
            return sid, None, f"{type(exc).__name__}: {exc}"[:300]

    with ThreadPoolExecutor(max_workers=6) as ex:
        results = list(ex.map(one, items))
    now = utcnow()
    with session_scope() as s:
        for sid, data, err in results:
            row = s.get(OfficialStatus, sid) or OfficialStatus(service_id=sid)
            s.add(row)
            row.error = err
            if data:
                row.indicator, row.description, row.incidents = data["indicator"], data["description"], data["incidents"]
                row.fetched_at = now
    return {"leidas": sum(1 for r in results if r[1]), "errores": sum(1 for r in results if r[2])}


def _bucket(ts: datetime) -> datetime:
    return ts.replace(minute=ts.minute - ts.minute % 5, second=0, microsecond=0)


def task_aggregate() -> dict:
    """Agrega los bloques de 5 min completos desde el último agregado (máx. 48 h atrás)."""
    now = utcnow()
    end = _bucket(now)
    with session_scope() as s:
        row = s.get(SchedulerRun, "agregado_hasta")
        start = aware(datetime.fromisoformat(row.last_result["hasta"])) if row and row.last_result.get("hasta") \
            else end - timedelta(hours=2)
        start = max(start, end - timedelta(hours=48))
        if start >= end:
            return {"bloques": 0}
        acc: dict[tuple, list] = defaultdict(lambda: [0, 0, []])
        for c in s.scalars(select(Check).where(Check.ts >= start, Check.ts < end)):
            a = acc[(c.service_id, c.region, _bucket(aware(c.ts)))]
            a[0] += 1
            if c.kind in status.FAIL_KINDS:
                a[1] += 1
            elif c.latency_ms is not None and c.kind == "ok":
                a[2].append(c.latency_ms)
        for (sid, reg, b), (n, f, lats) in acc.items():
            ag = s.get(Aggregate5m, (sid, reg, b)) or Aggregate5m(service_id=sid, region=reg, bucket=b)
            s.add(ag)
            ag.checks, ag.fails = n, f
            ag.latency_ms = sorted(lats)[len(lats) // 2] if lats else None
        row = row or SchedulerRun(name="agregado_hasta")
        row.last_run_at, row.last_result = now, {"hasta": end.isoformat()}
        s.add(row)
    return {"bloques": len(acc)}


def task_dependencies() -> dict:
    with session_scope() as s:
        svcs = [(svc.id, urlsplit(svc.url).hostname) for svc in s.scalars(select(Service).where(Service.active.is_(True)))]

    def one(item):
        sid, host = item
        found = []
        ns = deps.nameservers(host)
        p = deps.dns_provider(ns)
        if p:
            found.append(("dns", p, ", ".join(ns[:3])))
        try:
            import socket
            ip = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)[0][4][0]
            asn, name = deps.ip_asn(ip)
            hp = deps.provider_for_asn(asn)
            if hp:
                found.append(("hosting", hp, f"AS{asn} {name}"))
        except OSError:
            pass
        return sid, found

    with ThreadPoolExecutor(max_workers=8) as ex:
        results = list(ex.map(one, svcs))
    now = utcnow()
    with session_scope() as s:
        for sid, found in results:
            s.execute(delete(Dependency).where(Dependency.service_id == sid, Dependency.kind.in_(("dns", "hosting"))))
            for kind, prov, detail in found:
                s.add(Dependency(service_id=sid, kind=kind, provider_key=prov, detail=detail, updated_at=now))
    return {"servicios": len(results), "dependencias": sum(len(f) for _, f in results)}


def task_retention() -> dict:
    cfg = get_settings()
    now = utcnow()
    with session_scope() as s:
        a = s.execute(delete(Check).where(Check.ts < now - timedelta(hours=cfg.raw_checks_hours))).rowcount
        b = s.execute(delete(Aggregate5m).where(Aggregate5m.bucket < now - timedelta(days=cfg.aggregates_days))).rowcount
        c = s.execute(delete(Report).where(Report.ts < now - timedelta(days=cfg.reports_days))).rowcount
    return {"revisiones": a, "agregados": b, "reportes": c}


def task_signals() -> dict:
    from . import senales

    if not senales.enabled():
        return {"desactivadas": True}
    with session_scope() as s:
        return senales.task(s)


def task_vigia() -> dict:
    """Avisa por Telegram cuando Pulso deja de recibir datos y cuando se recupera (una vez cada vez)."""
    from . import avisos, salud

    with session_scope() as s:
        r = salud.revisar(s)
        prev = s.get(SchedulerRun, "vigia")
        estaba_mal = bool(prev and prev.last_result.get("mal"))
    if not r["ok"] and not estaba_mal:
        avisos.enviar("🟠 isdown: " + " y ".join(r["problemas"]) + ". Los estados públicos pueden estar desactualizados.")
    elif r["ok"] and estaba_mal:
        avisos.enviar("🟢 isdown volvió a recibir datos de las sondas: " + ", ".join(r["sondas_activas"]))
    return {"mal": not r["ok"], "sondas": r["sondas_activas"]}


def task_geoip() -> dict:
    """Actualiza la base DB-IP una vez al mes (solo si la ubicación de reportes usa DB-IP)."""
    from . import geoip

    if get_settings().geo_source != "dbip":
        return {"omitida": True}
    if not geoip.necesita_actualizar():
        return {"al_dia": True}
    return {"descargada": str(geoip.descargar())}


TASKS = [
    ("estado", 30, task_status),
    ("vigia", 60, task_vigia),
    ("oficiales", 120, task_official),
    ("senales", 600, task_signals),
    ("agregados", 300, task_aggregate),
    ("dependencias", 6 * 3600, task_dependencies),
    ("retencion", 3600, task_retention),
    ("geoip", 24 * 3600, task_geoip),
]


def main() -> None:
    global _stop
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    create_all()
    cfg = get_settings()
    for attempt in range(5):  # la web puede estar cargando el catálogo al mismo tiempo
        try:
            with session_scope() as s:
                log.info("catálogo: %s", catalog.sync(s, cfg.catalog_path))
            break
        except Exception as exc:
            log.warning("reintentando carga del catálogo: %s", type(exc).__name__)
            time.sleep(2)

    def _sig(*_):
        global _stop
        _stop = True

    signal.signal(signal.SIGINT, _sig)
    signal.signal(signal.SIGTERM, _sig)
    last: dict[str, float] = {}
    while not _stop:
        for name, every, fn in TASKS:
            if time.monotonic() - last.get(name, -1e9) < every:
                continue
            last[name] = time.monotonic()
            try:
                res = fn()
                _mark(name, res)
                if name != "estado" or res.get("incidentes_abiertos") or res.get("incidentes_cerrados"):
                    log.info("%s: %s", name, res)
            except Exception:
                log.exception("tarea %s falló", name)
        time.sleep(2)


if __name__ == "__main__":
    main()
