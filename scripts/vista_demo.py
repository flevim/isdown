"""Datos de demostración para revisar la interfaz en local. Nunca usar contra producción.

Llena una base SQLite con mediciones sintéticas de dos sondas y deja que el motor real
(`status.run`) calcule los estados. Escenarios:

  normal     casi todo responde, unos pocos lentos
  incidente  además caídas confirmadas, problemas parciales, reportes y un aviso de pagos
  sin_datos  sondas en silencio: todo queda «sin datos suficientes»

Uso:
  PULSO_DATABASE_URL=sqlite:///./.vista.db python scripts/vista_demo.py incidente
"""
from __future__ import annotations

import hashlib
import os
import random
import sys
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)
url = os.environ.get("PULSO_DATABASE_URL", "")
if not url.startswith("sqlite"):
    sys.exit("vista_demo solo funciona con una base SQLite local (PULSO_DATABASE_URL=sqlite:///./.vista.db).")

from sqlalchemy import delete, insert, select  # noqa: E402

from pulso import catalog, status  # noqa: E402
from pulso.config import get_settings  # noqa: E402
from pulso.db import create_all, session_scope  # noqa: E402
from pulso.models import (Aggregate5m, Check, Dependency, Incident, PaymentStatus, Region, Report,  # noqa: E402
                          SchedulerRun, Service, ServiceState, utcnow)

ESCENARIO = sys.argv[1] if len(sys.argv) > 1 else "incidente"
REGIONES = ("santiago-vultr", "santiago-hogar")
CAIDOS = {"bancoestado", "claveunica", "whatsapp"}
PARCIALES = {"entel"}
LENTOS = {"sii", "falabella", "netflix", "mercado-libre"}
REGIONES_CL = ("Región Metropolitana de Santiago", "Valparaíso", "Biobío", "Antofagasta", "Los Lagos")
rnd = random.Random(7)


def falla(slug: str) -> bool:
    return ESCENARIO == "incidente" and slug in CAIDOS


def main() -> None:
    create_all()
    now = utcnow()
    with session_scope() as s:
        catalog.sync(s, get_settings().catalog_path)
    with session_scope() as s:
        for tabla in (Check, Aggregate5m, Report, Incident, ServiceState, PaymentStatus, Region, Dependency, SchedulerRun):
            s.execute(delete(tabla))
        servicios = list(s.scalars(select(Service).where(Service.active.is_(True))))
        if ESCENARIO == "sin_datos":
            return
        for r in REGIONES:
            s.add(Region(name=r, last_seen_at=now, country="CL"))
        agregados: list[dict] = []
        for svc in servicios:
            base = rnd.randint(90, 420)
            lento = svc.slug in LENTOS
            # 24 h de agregados de 5 min: historial de disponibilidad y latencia
            for i in range(288):
                bucket = (now - timedelta(minutes=5 * (288 - i))).replace(second=0, microsecond=0)
                bucket = bucket.replace(minute=bucket.minute - bucket.minute % 5)
                corte = falla(svc.slug) and i > 270 or (i in range(140, 146) and svc.slug in CAIDOS)
                for r in REGIONES:
                    agregados.append(dict(service_id=svc.id, region=r, bucket=bucket, checks=5,
                                          fails=5 if corte else (1 if rnd.random() < 0.01 else 0),
                                          latency_ms=base * rnd.uniform(.85, 1.2)))
            # últimos 12 minutos de mediciones por sonda
            for m in range(12, 0, -1):
                for r in REGIONES:
                    ts = now - timedelta(minutes=m, seconds=rnd.randint(0, 20))
                    if falla(svc.slug):
                        s.add(Check(service_id=svc.id, region=r, ts=ts, kind="timeout", detail="sin respuesta en 15 s"))
                    elif ESCENARIO == "incidente" and svc.slug in PARCIALES and r == REGIONES[0]:
                        s.add(Check(service_id=svc.id, region=r, ts=ts, kind="http_5xx", status_code=503))
                    else:
                        lat = int((3600 if lento else base) * rnd.uniform(.8, 1.25))
                        s.add(Check(service_id=svc.id, region=r, ts=ts, kind="ok", status_code=200, latency_ms=lat))
        s.execute(insert(Aggregate5m), agregados)
        if ESCENARIO == "incidente":
            por_slug = {x.slug: x for x in servicios}
            for slug, n in (("bancoestado", 46), ("whatsapp", 31), ("claveunica", 12), ("entel", 9), ("transbank", 4)):
                if slug not in por_slug:
                    continue
                for k in range(n):
                    s.add(Report(service_id=por_slug[slug].id, ts=now - timedelta(minutes=rnd.randint(1, 9 if slug == "entel" else 55)),
                                 kind=rnd.choice(["no_carga", "login", "pagos", "app"]),
                                 ip_hash=hashlib.sha256(f"{slug}{k}".encode()).hexdigest(), country="CL",
                                 region=rnd.choice(REGIONES_CL), city=None))
        # Dependencias ilustrativas (solo demostración): en producción las detecta el motor por DNS.
        por_slug = {x.slug: x for x in servicios}
        for slug, proveedor, tipo in (("khipu", "aws", "hosting"), ("mercado-pago", "aws", "hosting"),
                                      ("claveunica", "cloudflare", "cdn"), ("santander-chile", "cloudflare", "cdn")):
            if slug in por_slug:
                s.add(Dependency(service_id=por_slug[slug].id, kind=tipo, provider_key=proveedor, detail="demostración"))
        _pagos(s, now)
    with session_scope() as s:
        for _ in range(3):  # el motor usa el mismo flujo de evaluación de producción
            resultado = status.run(s, now)
        s.add(SchedulerRun(name="estado", last_run_at=now, last_result=resultado))
    if ESCENARIO == "incidente":  # un servicio que ya volvió: así se ve el estado «Volvió»
        with session_scope() as s:
            svc = s.scalar(select(Service).where(Service.slug == "instagram"))
            if svc is not None:
                inicio, vuelta = now - timedelta(minutes=54), now - timedelta(minutes=9)
                s.add(Incident(service_id=svc.id, started_at=inicio, recovered_at=vuelta, ended_at=now - timedelta(minutes=2),
                               peak_state="caido", summary="Instagram: caído. No respondía desde santiago-vultr ni santiago-hogar (demostración).",
                               timeline=[{"ts": inicio.isoformat(), "estado": "caido", "texto": "No responde desde santiago-vultr y santiago-hogar."},
                                         {"ts": vuelta.isoformat(), "estado": "operativo", "tipo": "recupera", "texto": "Volvió a responder."}]))


def _pagos(s, now) -> None:
    from pulso.pagos import PROVEEDORES

    for slug, prov in PROVEEDORES.items():
        svc = s.scalar(select(Service).where(Service.slug == slug))
        if svc is None:
            continue
        comps = {c: "operational" for c in prov["funciones"]}
        activos = []
        if ESCENARIO == "incidente" and slug == "mercado-pago":
            comps["tdsv6blpx0fs"] = "degraded_performance"
            comps[prov["principal"]] = "degraded_performance"
            activos = [{"id": "demo1", "titulo": "Demoras en avisos de confirmación de pago (demostración)",
                        "estado": "identified", "url": prov["url"], "desde": (now - timedelta(minutes=40)).isoformat(),
                        "actualizado": (now - timedelta(minutes=10)).isoformat(), "relevante": True,
                        "mantencion": False, "alcance": "Chile", "funciones": ["Avisos de confirmación de pago"],
                        "componentes": ["tdsv6blpx0fs"]}]
        s.add(PaymentStatus(service_id=svc.id, fetched_at=now, components=comps, active=activos, recent=[]))


if __name__ == "__main__":
    main()
    print(f"Escenario «{ESCENARIO}» listo.")
