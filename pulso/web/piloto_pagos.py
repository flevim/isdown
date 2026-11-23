"""Entrada autenticada de métricas agregadas de tiendas del piloto."""
from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.concurrency import run_in_threadpool

from .. import piloto_pagos as piloto
from ..db import session_scope
from ..models import PilotStore

router = APIRouter(prefix="/api/piloto/pagos", include_in_schema=False)
MAX_CUERPO = 64_000


class Lote(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mediciones: Annotated[list[piloto.Medicion], Field(min_length=1, max_length=200)]


def _guardar_lote(slug: str, authorization: str, contenido: bytes) -> dict:
    with session_scope() as db:
        tienda = db.get(PilotStore, slug)
        if not piloto.autorizar(tienda, authorization):
            raise HTTPException(401, "Credencial de tienda inválida", headers={"WWW-Authenticate": "Bearer"})
        try:
            lote = Lote.model_validate_json(contenido)
        except ValidationError as exc:
            raise HTTPException(422, "Revisa el formato de las mediciones de producción") from exc
        try:
            return piloto.guardar(db, tienda, lote.mediciones)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc


@router.post("/{slug}")
async def recibir(request: Request, slug: str, authorization: Annotated[str, Header()] = "") -> dict:
    if not piloto.ID_TIENDA.fullmatch(slug) or len(authorization) != 50:
        raise HTTPException(401, "Credencial de tienda inválida", headers={"WWW-Authenticate": "Bearer"})
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise HTTPException(415, "Usa application/json")
    contenido = bytearray()
    async for parte in request.stream():
        if len(contenido) + len(parte) > MAX_CUERPO:
            raise HTTPException(413, "Divide las mediciones en lotes más pequeños")
        contenido.extend(parte)
    return await run_in_threadpool(_guardar_lote, slug, authorization, bytes(contenido))
