"""Recepción y diagnóstico privado de conteos de producción de Webpay Plus."""
from __future__ import annotations

import csv
import hashlib
import hmac
import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from itertools import chain
from statistics import median
from typing import Annotated, Literal, TextIO

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as insert_pg
from sqlalchemy.dialects.sqlite import insert as insert_sqlite
from sqlalchemy.orm import Session

from .avisos_tempranos import DIAS_REFERENCIA, MIN_VENTANAS, VENTANA, contar_reportes, referencias_horarias
from .db import aware, utcnow
from .models import PaymentNoticeObservation, PilotPaymentSignal, PilotPaymentWindow, PilotStore, Service
from .pagos import ACTIVOS

INTERVALO = timedelta(minutes=5)
MIN_INTENTOS = 20
PASARELA = "transbank"
ETAPAS = {"crear": "Crear transacción", "confirmar": "Confirmar resultado"}
ETAPA_REPORTE = {"crear": "abrir_pasarela", "confirmar": "sin_confirmacion"}
COLUMNAS = ("inicio", "etapa", "ambiente", "intentos", "errores_tecnicos", "rechazos", "pendientes", "revision")
ID_TIENDA = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?")
CREDENCIAL = re.compile(r"[A-Za-z0-9_-]{43}")
Conteo = Annotated[int, Field(strict=True, ge=0, le=1_000_000)]


class Medicion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    inicio: AwareDatetime
    etapa: Literal["crear", "confirmar"]
    ambiente: Literal["produccion"]
    intentos: Conteo
    errores_tecnicos: Conteo
    rechazos: Conteo
    pendientes: Conteo
    revision: Annotated[int, Field(strict=True, ge=1, le=1_000_000)] = 1

    @field_validator("inicio", mode="before")
    @classmethod
    def fecha_explicita(cls, valor):
        if not isinstance(valor, (str, datetime)):
            raise ValueError("Usa una fecha ISO 8601 con zona horaria")
        return valor

    @model_validator(mode="after")
    def validar_medicion(self):
        self.inicio = self.inicio.astimezone(timezone.utc)
        if self.inicio.minute % 5 or self.inicio.second or self.inicio.microsecond:
            raise ValueError("El inicio debe coincidir con un bloque de cinco minutos")
        if self.errores_tecnicos + self.rechazos + self.pendientes > self.intentos:
            raise ValueError("Los resultados deben ser excluyentes y caber en el número de intentos")
        return self


def preparar_tienda(slug: str, integracion: str) -> PilotStore:
    integracion = " ".join(integracion.split()).casefold()
    if not ID_TIENDA.fullmatch(slug) or not 2 <= len(integracion) <= 100:
        raise ValueError("Usa un identificador de tienda en minúsculas y el nombre canónico de su integración")
    return PilotStore(slug=slug, integration=integracion)


def hash_credencial(credencial: str) -> str:
    if not CREDENCIAL.fullmatch(credencial):
        raise ValueError("La credencial debe generarse con secrets.token_urlsafe(32)")
    return hashlib.sha256(credencial.encode()).hexdigest()


def autorizar(tienda: PilotStore | None, authorization: str) -> bool:
    esquema, _, credencial = authorization.partition(" ")
    return bool(tienda and tienda.token_hash and esquema.lower() == "bearer" and CREDENCIAL.fullmatch(credencial)
                and hmac.compare_digest(tienda.token_hash, hash_credencial(credencial)))


def leer_csv(archivo: TextIO) -> list[Medicion]:
    encabezado = archivo.readline()
    separador = ";" if ";" in encabezado else ","
    lector = csv.DictReader(chain([encabezado], archivo), delimiter=separador, strict=True)
    if lector.fieldnames is None or len(lector.fieldnames) != len(COLUMNAS) or set(lector.fieldnames) != set(COLUMNAS):
        raise ValueError("Usa estas columnas CSV: " + ",".join(COLUMNAS))
    mediciones = []
    for fila in lector:
        if len(mediciones) >= 10_000:
            raise ValueError("Divide el CSV en archivos de hasta 10.000 filas")
        try:
            for campo in COLUMNAS[3:]:
                fila[campo] = int(fila[campo])
            mediciones.append(Medicion.model_validate(fila))
        except (ValidationError, ValueError, TypeError) as exc:
            raise ValueError(f"Fila {lector.line_num}: revisa las columnas, la fecha y los conteos") from exc
    return mediciones


def _insert(db: Session, modelo):
    constructor = insert_pg if db.get_bind().dialect.name == "postgresql" else insert_sqlite
    return constructor(modelo)


def guardar(db: Session, tienda: PilotStore, mediciones: list[Medicion], ahora: datetime | None = None) -> dict:
    ahora = ahora or utcnow()
    claves = {(m.inicio, m.etapa) for m in mediciones}
    if not mediciones or len(claves) != len(mediciones):
        raise ValueError("Envía al menos un bloque y una sola fila por inicio y etapa")
    if any(m.inicio + INTERVALO > ahora for m in mediciones):
        raise ValueError("Los bloques deben haber terminado antes del envío")
    guardadas = 0
    # El orden fijo evita tomar bloqueos en distinto orden al procesar lotes simultáneos.
    for m in sorted(mediciones, key=lambda dato: (dato.inicio, dato.etapa)):
        valores = {"attempts": m.intentos, "technical_errors": m.errores_tecnicos, "declined": m.rechazos,
                   "pending": m.pendientes, "revision": m.revision}
        stmt = _insert(db, PilotPaymentWindow).values(store_slug=tienda.slug, started_at=m.inicio, stage=m.etapa, **valores)
        stmt = stmt.on_conflict_do_update(
            index_elements=["store_slug", "started_at", "stage"], set_=valores,
            where=PilotPaymentWindow.revision < stmt.excluded.revision,
        ).returning(PilotPaymentWindow.revision)
        if db.scalar(stmt) is not None:
            guardadas += 1
            continue
        anterior = db.get(PilotPaymentWindow, (tienda.slug, m.inicio, m.etapa), populate_existing=True)
        if anterior.revision == m.revision and any(getattr(anterior, k) != v for k, v in valores.items()):
            raise ValueError("La misma revisión contiene datos distintos. Aumenta la revisión al corregir un bloque")
    return {"recibidas": len(mediciones), "guardadas": guardadas}


def anotar_aviso(db: Session, sid: int, aviso: dict, visto: datetime) -> None:
    if not aviso["relevante"] or aviso["mantencion"] or aviso["estado"] not in ACTIVOS:
        return
    publicado = datetime.fromisoformat(aviso["publicado"]) if aviso.get("publicado") else None
    stmt = _insert(db, PaymentNoticeObservation).values(
        service_id=sid, external_id=aviso["id"], published_at=publicado, first_seen_at=visto,
        title=aviso["titulo"], url=aviso["url"],
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=["service_id", "external_id"], set_={"published_at": stmt.excluded.published_at},
        where=PaymentNoticeObservation.published_at.is_(None) & stmt.excluded.published_at.is_not(None),
    )
    db.execute(stmt)


def fin_de_bloque(fecha: datetime) -> datetime:
    fecha = fecha.astimezone(timezone.utc)
    return fecha.replace(minute=fecha.minute - fecha.minute % 5, second=0, microsecond=0)


def _totales(bloques: dict, fin: datetime) -> dict | None:
    filas = [bloques.get(fin - INTERVALO * i) for i in (1, 2, 3)]
    if any(fila is None for fila in filas):
        return None
    intentos = sum(f.attempts for f in filas)
    errores = sum(f.technical_errors for f in filas)
    return {"intentos": intentos, "errores": errores, "rechazos": sum(f.declined for f in filas),
            "pendientes": sum(f.pending for f in filas), "tasa": errores / intentos if intentos else None}


def _diagnostico(filas: list[dict]) -> str:
    afectadas = [f for f in filas if f["estado"] == "anomalia"]
    if len(afectadas) >= 2:
        return ("Señal compartida entre integraciones distintas" if len({f["integracion"] for f in afectadas}) > 1
                else "Varias tiendas con la misma integración")
    if afectadas:
        return ("Señal concentrada en una tienda" if any(f["estado"] == "esperado" for f in filas)
                else "Señal en una tienda con comparación insuficiente")
    return "Sin señal técnica en las tiendas comparables" if any(f["estado"] == "esperado" for f in filas) else "Cobertura insuficiente"


def diagnosticar(db: Session, fin: datetime, referencia: datetime | None = None) -> list[dict]:
    fin = fin_de_bloque(fin)
    referencia = fin_de_bloque(referencia) if referencia else None
    tiendas = list(db.scalars(select(PilotStore).order_by(PilotStore.slug)))
    if not tiendas:
        return []
    referencias = referencias_horarias(fin, fin - timedelta(days=DIAS_REFERENCIA) - VENTANA)
    fechas = [fin, *referencias]
    if referencia is not None:
        fechas.append(referencia)
    inicios = {fecha - INTERVALO * i for fecha in fechas for i in (1, 2, 3)}
    bloques: dict = defaultdict(dict)
    for fila in db.scalars(select(PilotPaymentWindow).where(PilotPaymentWindow.started_at.in_(inicios))):
        bloques[fila.store_slug, fila.stage][aware(fila.started_at)] = fila
    servicio = db.scalar(select(Service.id).where(Service.slug == PASARELA))
    reportes = contar_reportes(db, (servicio,), fin) if servicio is not None else {}
    salida = []
    for etapa, nombre in ETAPAS.items():
        filas = []
        for tienda in tiendas:
            mediciones = bloques[tienda.slug, etapa]
            actual = _totales(mediciones, fin)
            normales = [x["tasa"] for fecha in referencias if (x := _totales(mediciones, fecha))
                         and x["intentos"] >= MIN_INTENTOS]
            normal = median(normales) if len(normales) >= MIN_VENTANAS else None
            estado = "sin_datos" if actual is None else "pocos_intentos" if actual["intentos"] < MIN_INTENTOS else "sin_historial"
            if estado == "sin_historial" and normal is not None:
                umbral = max(0.05, 2 * normal, normal + 0.03)
                estado = "anomalia" if actual["errores"] >= 3 and actual["tasa"] >= umbral else "esperado"
            filas.append({"tienda": tienda.slug, "integracion": tienda.integration, "actual": actual,
                          "referencia": _totales(mediciones, referencia) if referencia else None,
                          "normal": normal, "ventanas": len(normales), "estado": estado})
        salida.append({"etapa": etapa, "nombre": nombre, "tiendas": filas, "diagnostico": _diagnostico(filas),
                       "reportes": reportes.get((servicio, ETAPA_REPORTE[etapa]), 0)})
    return salida


def registrar_senales(db: Session, ahora: datetime) -> int:
    # Deja un minuto para que las tiendas envíen el último bloque completo.
    fin = fin_de_bloque(ahora - timedelta(minutes=1))
    nuevas = 0
    for etapa in diagnosticar(db, fin):
        tiendas = sum(f["estado"] == "anomalia" for f in etapa["tiendas"])
        if not tiendas:
            continue
        stmt = _insert(db, PilotPaymentSignal).values(ended_at=fin, stage=etapa["etapa"], detected_at=ahora,
                                                      diagnosis=etapa["diagnostico"], stores=tiendas)
        stmt = stmt.on_conflict_do_nothing(index_elements=["ended_at", "stage"]).returning(PilotPaymentSignal.stage)
        nuevas += db.scalar(stmt) is not None
    return nuevas
