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

import httpx
from sqlalchemy import delete, func, select, text

from . import avisos, catalog, pagos, piloto_pagos, status
from .config import get_settings
from .db import aware, create_all, session_scope, utcnow
from .models import (Aggregate5m, Check, Correction, Dependency, Incident, OfficialStatus, PaymentStatus,
                     EventoDiario, ProbeBatch, ProbeNonce, Report, RumSample, SchedulerRun, Service,
                     TelegramDelivery, TelegramLink)
from .sources import deps, noticias, official

log = logging.getLogger("pulso.programador")
_stop = False


def _mark(name: str, result: dict) -> None:
    with session_scope() as s:
        row = s.get(SchedulerRun, name) or SchedulerRun(name=name)
        row.last_run_at, row.last_result = utcnow(), result
        s.add(row)


def _mark_error(name: str, exc: Exception, duration_ms: int) -> None:
    """Deja el último error a la vista de /api/salud/detalle, sin mover la hora del último éxito."""
    try:
        with session_scope() as s:
            row = s.get(SchedulerRun, f"{name}:error") or SchedulerRun(name=f"{name}:error")
            row.last_run_at = utcnow()
            row.last_result = {"error": f"{type(exc).__name__}: {exc}"[:300], "duracion_ms": duration_ms}
            s.add(row)
    except Exception:  # si la base está caída, basta con el log
        log.warning("no se pudo registrar el error de %s", name)


def task_status() -> dict:
    with session_scope() as s:
        # Un solo cálculo a la vez: dos programadores (por ejemplo, durante un despliegue) podrían
        # abrir el mismo incidente dos veces.
        if s.get_bind().dialect.name == "postgresql" and not s.scalar(text("SELECT pg_try_advisory_xact_lock(7943282)")):
            return {"omitido": "otro programador está calculando"}
        return status.run(s)


def task_official() -> dict:
    with session_scope() as s:
        items = [(svc.id, svc.statuspage) for svc in s.scalars(select(Service).where(
            Service.active.is_(True), Service.statuspage.is_not(None), Service.slug.not_in(pagos.PROVEEDORES)))]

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


def task_payments() -> dict:
    with session_scope() as s:
        servicios = s.execute(select(Service.id, Service.slug).where(
            Service.active.is_(True), Service.slug.in_(pagos.PROVEEDORES))).all()

    def leer(servicio):
        sid, slug = servicio
        base = pagos.PROVEEDORES[slug]["url"]
        try:
            componentes, activos = pagos.lectura(slug, official.statuspage_json(base, "summary"))
        except (ValueError, TypeError, AttributeError, KeyError, httpx.HTTPError) as exc:
            log.warning("Fuente de pagos %s: %s", slug, type(exc).__name__)
            return None
        consultada = utcnow()
        try:
            historial = pagos.avisos(slug, official.statuspage_json(base, "incidents")["incidents"], pagos.CERRADOS)
        except (ValueError, TypeError, AttributeError, KeyError, httpx.HTTPError) as exc:
            log.warning("Historial de pagos %s: %s", slug, type(exc).__name__)
            historial = []
        return sid, slug, consultada, componentes, activos, historial

    with ThreadPoolExecutor(max_workers=3) as ex:
        lecturas = [resultado for resultado in ex.map(leer, servicios) if resultado is not None]
    with session_scope() as s:
        for sid, slug, consultada, componentes, activos, historial in lecturas:
            fila = s.get(PaymentStatus, sid) or PaymentStatus(service_id=sid)
            recientes = {aviso["id"]: aviso for aviso in (fila.recent or []) + historial}
            for aviso in activos:
                recientes.pop(aviso["id"], None)
                if slug == piloto_pagos.PASARELA:
                    piloto_pagos.anotar_aviso(s, sid, aviso, consultada)
            fila.fetched_at, fila.components, fila.active = consultada, componentes, activos
            fila.recent = pagos.ordenar_avisos(recientes.values())[:12]
            s.add(fila)
    return {"leidas": len(lecturas), "errores": len(servicios) - len(lecturas)}


def task_pilot_payments() -> dict:
    with session_scope() as s:
        return {"senales": piloto_pagos.registrar_senales(s, utcnow())}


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
        corrections = s.execute(delete(Correction).where(Correction.ts < now - timedelta(days=cfg.reports_days))).rowcount
        s.execute(delete(ProbeBatch).where(ProbeBatch.received_at < now - timedelta(hours=cfg.raw_checks_hours)))
        s.execute(delete(TelegramLink).where(TelegramLink.created_at < now - timedelta(days=1)))
        s.execute(delete(EventoDiario).where(EventoDiario.dia < (now - timedelta(days=400)).strftime("%Y-%m-%d")))
        s.execute(delete(RumSample).where(RumSample.ts < now - timedelta(days=cfg.rum_days)))
        s.execute(delete(ProbeNonce).where(ProbeNonce.ts < now - timedelta(minutes=15)))
        s.execute(delete(TelegramDelivery).where(TelegramDelivery.incident_id.in_(
            select(Incident.id).where(Incident.ended_at < now - timedelta(days=2)))))
    return {"revisiones": a, "agregados": b, "reportes": c, "correcciones": corrections}


def task_signals() -> dict:
    from . import senales

    if not senales.enabled():
        return {"desactivadas": True}
    with session_scope() as s:
        return senales.task(s)


def task_news() -> dict:
    with session_scope() as s:
        registro = s.get(SchedulerRun, noticias.REGISTRO)
        previas = registro.last_result if registro else {}
    cobertura, resumen = noticias.consultar(previas, utcnow())
    _mark(noticias.REGISTRO, cobertura)
    return resumen


def task_vigia() -> dict:
    """Avisa por Telegram cuando Pulso deja de recibir datos y cuando se recupera (una vez cada vez)."""
    from . import salud

    with session_scope() as s:
        r = salud.revisar(s)
        prev = s.get(SchedulerRun, "vigia")
        estaba_mal = bool(prev and prev.last_result.get("mal"))
        antes = set((prev.last_result.get("sospechosas") or []) if prev else [])
        motor = s.get(SchedulerRun, "estado")
        sospechosas = dict((motor.last_result or {}).get("sospechosas") or {}) if motor else {}
        respaldo = salud.respaldo_externo()
        avisado_respaldo = bool(prev and prev.last_result.get("respaldo_viejo"))
    if not r["ok"] and not estaba_mal:
        avisos.enviar("🟠 isdown: " + " y ".join(r["problemas"]) + ". Los estados públicos pueden estar desactualizados.")
    elif r["ok"] and estaba_mal:
        avisos.enviar("🟢 isdown volvió a recibir datos de las sondas: " + ", ".join(r["sondas_activas"]))
    for nueva in sorted(set(sospechosas) - antes):
        avisos.enviar(f"🟠 isdown: la sonda {nueva} quedó sospechosa y no vota: {sospechosas[nueva]}.")
    for vuelta in sorted(antes - set(sospechosas)):
        avisos.enviar(f"🟢 isdown: la sonda {vuelta} volvió a coincidir con las demás y vuelve a votar.")
    viejo = bool(respaldo and respaldo["viejo"])
    if viejo and not avisado_respaldo:
        avisos.enviar(f"🟠 isdown: la última copia externa del respaldo tiene {respaldo['edad_horas']} h.")
    return {"mal": not r["ok"], "sondas": r["sondas_activas"], "sospechosas": sorted(sospechosas),
            "respaldo_viejo": viejo}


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
    ("pagos", 120, task_payments),
    ("piloto-pagos", 60, task_pilot_payments),
    ("senales", 600, task_signals),
    ("noticias", 300, task_news),
    ("agregados", 300, task_aggregate),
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
    background = [("dependencias", 6 * 3600, task_dependencies)]
    if avisos.enabled() or avisos.bot_username():
        background.append(("telegram", 15, avisos.task_telegram))
    with ThreadPoolExecutor(max_workers=len(background)) as workers:
        pending = {}
        while not _stop:
            for name, every, fn in background:
                if name in pending and pending[name].done():
                    try:
                        res = pending.pop(name).result()
                        if name != "telegram":
                            _mark(name, res)
                        if name != "telegram" or res.get("avisos"):
                            log.info("%s: %s", name, res)
                    except Exception:
                        log.exception("tarea %s falló", name)
                if name not in pending and time.monotonic() - last.get(name, -1e9) >= every:
                    last[name] = time.monotonic()
                    pending[name] = workers.submit(fn)
            for name, every, fn in TASKS:
                if time.monotonic() - last.get(name, -1e9) < every:
                    continue
                last[name] = time.monotonic()
                t0 = time.monotonic()
                try:
                    res = fn()
                    res = {**res, "duracion_ms": int((time.monotonic() - t0) * 1000)} if isinstance(res, dict) else res
                    _mark(name, res)
                    if (name not in {"estado", "piloto-pagos"} or res.get("senales")
                            or res.get("incidentes_abiertos") or res.get("incidentes_cerrados")):
                        log.info("%s: %s", name, res)
                except Exception as exc:
                    log.exception("tarea %s falló", name)
                    _mark_error(name, exc, int((time.monotonic() - t0) * 1000))
            time.sleep(2)


if __name__ == "__main__":
    main()
