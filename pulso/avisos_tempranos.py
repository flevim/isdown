"""Ensayo de señales tempranas de pagos a partir de reportes de Chile."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from math import ceil
from statistics import median, quantiles
from zoneinfo import ZoneInfo

from sqlalchemy import distinct, func, select
from sqlalchemy.orm import Session

from .db import utcnow
from .models import Report, Service
from .pagos import PROVEEDORES
from .reportes import ETIQUETAS

CHILE = ZoneInfo("America/Santiago")
VENTANA = timedelta(minutes=15)
DIAS_REFERENCIA = 28
MIN_VENTANAS = 8
ETAPAS = ("abrir_pasarela", "error_al_pagar", "sin_confirmacion")


def referencias_horarias(ahora: datetime, cobertura_desde: datetime) -> list[datetime]:
    local = ahora.astimezone(CHILE)
    fin_de_semana = local.weekday() >= 5
    referencias = []
    for dias in range(1, DIAS_REFERENCIA + 1):
        comparable = local - timedelta(days=dias)
        if (comparable.weekday() >= 5) != fin_de_semana:
            continue
        fin = comparable.astimezone(timezone.utc)
        # Omite horas locales que no existieron durante un cambio de horario.
        if fin.astimezone(CHILE).replace(tzinfo=None) != comparable.replace(tzinfo=None):
            continue
        if fin - VENTANA >= cobertura_desde:
            referencias.append(fin)
    return referencias


def contar_reportes(db: Session, servicios: tuple[int, ...], fin: datetime) -> dict[tuple[int, str], int]:
    inicio = fin - VENTANA
    medianoche_utc = fin.replace(hour=0, minute=0, second=0, microsecond=0)
    ventanas = [(inicio, fin)]
    if inicio < medianoche_utc < fin:
        # La huella de conexión cambia a medianoche UTC. Tomar el máximo evita sumar la misma conexión dos veces.
        ventanas = [(inicio, medianoche_utc), (medianoche_utc, fin)]
    conteos: dict[tuple[int, str], int] = {}
    for desde, hasta in ventanas:
        consulta = select(Report.service_id, Report.kind, func.count(distinct(Report.ip_hash))).where(
            Report.service_id.in_(servicios), Report.kind.in_(ETAPAS), Report.country == "CL",
            Report.ts >= desde, Report.ts < hasta,
        ).group_by(Report.service_id, Report.kind)
        for servicio, etapa, n in db.execute(consulta):
            clave = servicio, etapa
            conteos[clave] = max(conteos.get(clave, 0), n)
    return conteos


def ensayo(db: Session, desde: date, ahora: datetime | None = None, retencion_dias: int = 30) -> dict:
    """Evalúa el último cuarto de hora sin guardar ni publicar candidatos."""
    ahora = (ahora or utcnow()).astimezone(timezone.utc)
    cobertura = max(datetime.combine(desde, time.min, tzinfo=CHILE).astimezone(timezone.utc),
                    ahora - timedelta(days=retencion_dias))
    referencias = referencias_horarias(ahora, cobertura)
    servicios = dict(db.execute(select(Service.id, Service.slug).where(
        Service.active.is_(True), Service.slug.in_(PROVEEDORES),
    )).all())
    datos = {"evaluado": ahora.isoformat(), "ventana_minutos": 15, "ventanas_de_referencia": len(referencias),
             "minimo_de_ventanas": MIN_VENTANAS, "etapas": []}
    if not servicios:
        return datos

    ids = tuple(servicios)
    recientes = contar_reportes(db, ids, ahora)
    base_suficiente = len(referencias) >= MIN_VENTANAS
    historial = [contar_reportes(db, ids, fin) for fin in referencias] if base_suficiente else []
    for servicio, slug in sorted(servicios.items(), key=lambda fila: fila[1]):
        for etapa in ETAPAS:
            clave = servicio, etapa
            n = recientes.get(clave, 0)
            detalle = {"pasarela": slug, "etapa": etapa, "descripcion": ETIQUETAS[etapa],
                       "conexiones_recientes": n, "estado": "historial_insuficiente"}
            if base_suficiente:
                distribucion = [ventana.get(clave, 0) for ventana in historial]
                normal = median(distribucion)
                p90 = quantiles(distribucion, n=10, method="inclusive")[8]
                umbral = ceil(max(3, 2 * normal + 1, p90 + 2))
                detalle.update(mediana=normal, percentil_90=round(p90, 2), umbral=umbral,
                               estado="candidato" if n >= umbral else "dentro_de_lo_esperado")
            datos["etapas"].append(detalle)
    return datos
