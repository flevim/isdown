"""Sitio de prueba para el simulacro de caída. Responde según un modo que se cambia por HTTP.

    uvicorn pulso.objetivo:app --host 0.0.0.0 --port 8080

Modos: ok (200), error (503), lento (8 s y luego 200), sin_respuesta (40 s de espera, más que el
tiempo límite de la sonda). Cambiar el modo exige el token de las sondas (PULSO_CHECKER_TOKEN).
Solo existe en el perfil "simulacro" de docker-compose; no se publica.
"""
from __future__ import annotations

import asyncio
import hmac

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import PlainTextResponse

from .config import get_settings

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
MODOS = {"ok", "error", "lento", "sin_respuesta"}
_estado = {"modo": "ok"}


@app.post("/_modo/{modo}")
def cambiar(modo: str, x_pulso_token: str = Header(default="")):
    if not hmac.compare_digest(x_pulso_token, get_settings().checker_token):
        raise HTTPException(401, "token inválido")
    if modo not in MODOS:
        raise HTTPException(422, f"modo desconocido; use {sorted(MODOS)}")
    _estado["modo"] = modo
    return {"modo": modo}


@app.api_route("/", methods=["GET", "HEAD"])
async def raiz():
    modo = _estado["modo"]
    if modo == "error":
        return PlainTextResponse("simulacro: error del servidor", status_code=503)
    if modo == "lento":
        await asyncio.sleep(8)
    if modo == "sin_respuesta":
        await asyncio.sleep(40)
    return PlainTextResponse("simulacro: funcionando")
