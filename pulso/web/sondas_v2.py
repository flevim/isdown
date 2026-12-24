"""API interna v2 para sondas externas (Cloudflare Worker). Contrato en docs/fase1-confiabilidad.md.

El central es la autoridad: decide qué URL se miden y rechaza todo lo que esté fuera del alcance de la
sonda, lo repetido, lo viejo o lo mal firmado. Una sonda que no puede medir no produce caídas: sus
errores van en el latido, no como mediciones.
"""
from __future__ import annotations

import hmac
import logging
import time
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from starlette.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import failover, sondas
from ..checker import FAIL_KINDS
from ..config import get_settings
from ..db import aware, get_db, session_scope, utcnow
from ..models import Check, Dependency, ProbeBatch, ProbeNonce, ProbeState, Region, Service

log = logging.getLogger("pulso.sondas")
router = APIRouter(prefix="/api/interno/v2")
MAX_CUERPO = 64 * 1024
MAX_RESULTADOS = 100
NONCE_TTL = timedelta(minutes=15)
KINDS = {"ok", "bloqueado", "http_4xx", "http_5xx", "dns", "timeout", "conexion", "tls", "contenido",
         "mantenimiento", "otro"}
NO_STORE = {"Cache-Control": "no-store"}


class Resultado(BaseModel):
    service_id: int = Field(ge=1)
    kind: str = Field(max_length=20)
    status_code: int | None = Field(default=None, ge=100, le=599)
    latency_ms: int | None = Field(default=None, ge=0, le=120_000)
    detail: str = Field(default="", max_length=200)
    medido_en: datetime
    # Milisegundos desde la medición hasta el envío, medidos con un cronómetro monotónico. Si viene,
    # manda sobre medido_en: no depende del reloj de la sonda (que puede saltar, como en Docker Desktop).
    antiguedad_ms: int | None = Field(default=None, ge=0, le=3_600_000)
    cdn: str | None = Field(default=None, max_length=40, pattern=r"^[a-z0-9_-]+$")


class Lote(BaseModel):
    lote_id: str = Field(pattern=r"^[A-Za-z0-9_-]{8,64}$")
    medido_en: datetime
    resultados: list[Resultado] = Field(max_length=MAX_RESULTADOS)


class Latido(BaseModel):
    ejecucion: str = Field(pattern=r"^[A-Za-z0-9_-]{8,64}$")
    estado: str = Field(pattern=r"^(ok|parcial|error)$")
    revisados: int = Field(default=0, ge=0, le=1000)
    subsolicitudes: int = Field(default=0, ge=0, le=1000)
    duracion_ms: int = Field(default=0, ge=0, le=900_000)
    error: str = Field(default="", max_length=200)
    colo: str = Field(default="", max_length=8)
    # Resultado del autodiagnóstico de la sonda (DNS, salida TCP, disco). Si ok=false, no vota.
    autodiagnostico: dict | None = None


def _registrar_nonce(probe: str, nonce: str) -> None:
    """Anota el nonce (clave única): si ya existe, es un replay. Corre en el grupo de hilos con su
    propia transacción corta, nunca en el bucle de eventos (ver docs/estado.md, incidente 23-11-2026).
    Los nonces viejos los borra la tarea de retención, no cada petición."""
    try:
        with session_scope() as s:
            s.add(ProbeNonce(probe=probe, nonce=nonce, ts=utcnow()))
    except IntegrityError:
        raise HTTPException(401, "nonce repetido") from None


async def sonda_v2(request: Request) -> tuple[str, bytes]:
    """Verifica la firma v2 y devuelve (sonda, cuerpo). No registra cabeceras ni cuerpos.

    Deja en request.state.desfase el desfase de reloj de la sonda (hora del central − hora firmada),
    para corregir la hora de medición: el PC del operador va unos minutos adelantado."""
    cfg = get_settings()
    probe = request.headers.get("x-isdown-probe", "")
    ts = request.headers.get("x-isdown-ts", "")
    nonce = request.headers.get("x-isdown-nonce", "")
    recibida = request.headers.get("x-isdown-signature", "")
    secreto = cfg.probe_secrets.get(probe, "") if sondas.NOMBRE_RE.fullmatch(probe) else ""
    if not secreto or not ts.isdigit() or not sondas.NONCE_RE.fullmatch(nonce):
        raise HTTPException(401, "credenciales inválidas")
    desfase = time.time() - int(ts)
    if abs(desfase) > cfg.probe_max_skew_seconds:
        raise HTTPException(401, "hora fuera de rango")
    request.state.desfase = desfase
    cuerpo = await request.body()
    if len(cuerpo) > MAX_CUERPO:
        raise HTTPException(413, "cuerpo demasiado grande")
    ruta = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    esperada = sondas.firma(secreto, request.method, ruta, ts, nonce, cuerpo)
    if not hmac.compare_digest(esperada, recibida):
        raise HTTPException(401, "firma inválida")
    if sondas.modo(probe) == "desactivada":
        raise HTTPException(403, "sonda desactivada")
    await run_in_threadpool(_registrar_nonce, probe, nonce)
    return probe, cuerpo


def _estado(db: Session, probe: str) -> ProbeState:
    row = db.get(ProbeState, probe) or ProbeState(name=probe, heartbeat={}, rejected=0)
    db.add(row)
    return row


@router.get("/objetivos")
def objetivos(fragmento: int = 0, auth: tuple[str, bytes] = Depends(sonda_v2), db: Session = Depends(get_db)):
    probe, _ = auth
    cfg = get_settings()
    lote = failover.objetivos(db, probe, sondas.lote(db, probe, fragmento))
    return JSONResponse({
        "lote": [{"id": svc.id, "slug": svc.slug, "url": svc.url,
                  "hosts": sondas.hosts_objetivo(svc.url, svc.contenido), "contenido": svc.contenido,
                  "render": svc.render or "http"}
                 for svc in lote],
        "limite_subsolicitudes": sondas.limite_subsolicitudes(probe), "concurrencia": sondas.concurrencia(probe),
        "timeout_ms": int(min(cfg.check_timeout_seconds, 8) * 1000), "plazo_ms": sondas.plazo_ms(probe),
    }, headers=NO_STORE)


def _parse(modelo, cuerpo: bytes):
    try:
        return modelo.model_validate_json(cuerpo)
    except ValidationError:
        raise HTTPException(422, "cuerpo inválido") from None


@router.post("/resultados")
def resultados(request: Request, auth: tuple[str, bytes] = Depends(sonda_v2), db: Session = Depends(get_db)):
    probe, cuerpo = auth
    data = _parse(Lote, cuerpo)
    cfg = get_settings()
    now = utcnow()
    if db.get(ProbeBatch, (probe, data.lote_id)) is not None:
        return JSONResponse({"guardados": 0, "rechazados": 0, "duplicado": True}, headers=NO_STORE)
    if sondas.tiene_alcance(probe) or probe in cfg.probe_exclude:
        permitidos = sondas.alcance_ids(db, con_respaldo=True).get(probe, set())
    else:  # sonda de catálogo completo
        permitidos = set(db.scalars(select(Service.id).where(Service.active.is_(True))))
    # Hora de medición corregida por el desfase del reloj de la sonda (medido en la firma).
    ajuste = timedelta(seconds=getattr(request.state, "desfase", 0.0))
    cdn_actual = {d.service_id: d for d in db.scalars(select(Dependency).where(Dependency.kind == "cdn"))}
    max_edad = timedelta(seconds=cfg.probe_max_age_seconds)
    guardados = rechazados = 0
    motivos: dict[str, int] = {}
    vistos: set[int] = set()
    for r in data.resultados:
        medido = now - timedelta(milliseconds=r.antiguedad_ms) if r.antiguedad_ms is not None else aware(r.medido_en) + ajuste
        edad = now - medido
        motivo = ("fuera_de_alcance" if r.service_id not in permitidos else "tipo_invalido" if r.kind not in KINDS
                  else "repetido" if r.service_id in vistos else "antiguo" if edad > max_edad
                  else "futuro" if edad < -timedelta(seconds=60) else None)
        if motivo:
            rechazados += 1
            motivos[motivo] = motivos.get(motivo, 0) + 1
            continue
        vistos.add(r.service_id)
        db.add(Check(service_id=r.service_id, region=probe, ts=min(medido, now), kind=r.kind,
                     status_code=r.status_code, latency_ms=r.latency_ms if r.kind not in FAIL_KINDS else None,
                     detail=r.detail[:200]))
        guardados += 1
        failover.registrar_resultado(db, r.service_id, probe, r.kind, r.status_code, r.detail, now)
        if r.cdn:  # la sonda detecta la red de entrega por las cabeceras (igual que el protocolo antiguo)
            d = cdn_actual.get(r.service_id)
            if d is None:
                db.add(Dependency(service_id=r.service_id, kind="cdn", provider_key=r.cdn, detail="cabeceras HTTP",
                                  updated_at=now))
            elif d.provider_key != r.cdn:
                d.provider_key, d.updated_at = r.cdn, now
    db.add(ProbeBatch(probe=probe, batch_id=data.lote_id, received_at=now, saved=guardados, rejected=rechazados))
    st = _estado(db, probe)
    st.rejected = (st.rejected or 0) + rechazados
    if guardados:
        st.last_results_at = now
        # Solo las mediciones válidas mantienen viva a la sonda para el motor (un latido no basta).
        reg = db.get(Region, probe) or Region(name=probe)
        reg.last_seen_at = now
        db.add(reg)
    try:
        db.flush()
    except IntegrityError:  # el mismo lote llegó dos veces al mismo tiempo
        db.rollback()
        return JSONResponse({"guardados": 0, "rechazados": 0, "duplicado": True}, headers=NO_STORE)
    if rechazados:
        log.warning("sonda %s: %d mediciones rechazadas en el lote: %s", probe, rechazados, motivos)
    return JSONResponse({"guardados": guardados, "rechazados": rechazados, "duplicado": False, "motivos": motivos},
                        headers=NO_STORE)


@router.post("/latido")
def latido(request: Request, auth: tuple[str, bytes] = Depends(sonda_v2), db: Session = Depends(get_db)):
    probe, cuerpo = auth
    data = _parse(Latido, cuerpo)
    st = _estado(db, probe)
    st.last_heartbeat_at = utcnow()
    st.heartbeat = {**data.model_dump(), "desfase_reloj_s": round(getattr(request.state, "desfase", 0.0))}
    return JSONResponse({"ok": True}, headers=NO_STORE)
