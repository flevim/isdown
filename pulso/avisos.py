"""Avisos al operador por Telegram (gratis): incidentes que se abren, empeoran o se cierran, y
problemas del propio Pulso (sondas sin reportar).

Configuración (.env):
    PULSO_TELEGRAM_BOT_TOKEN=123456:ABC...   (lo entrega @BotFather)
    PULSO_TELEGRAM_CHAT_ID=987654321         (tu chat con el bot; ver docs/publicar.md)
Sin esas variables no se envía nada.
"""
from __future__ import annotations

import logging

import httpx

from .config import get_settings
from .status import LABELS

log = logging.getLogger(__name__)
MAX_POR_MENSAJE = 15


def enabled() -> bool:
    cfg = get_settings()
    return bool(cfg.telegram_bot_token and cfg.telegram_chat_id)


def formatear(eventos: list[dict], base_url: str) -> str:
    lineas = []
    for e in eventos[:MAX_POR_MENSAJE]:
        url = f"{base_url.rstrip('/')}/s/{e['slug']}"
        if e["tipo"] == "abierto":
            lineas.append(f"🔴 {e['servicio']}: {LABELS.get(e['estado'], e['estado'])}\n{e.get('texto', '')}\n{url}")
        elif e["tipo"] == "empeora":
            lineas.append(f"⚠️ {e['servicio']} empeoró: {LABELS.get(e['estado'], e['estado'])}\n{url}")
        elif e["tipo"] == "cerrado":
            lineas.append(f"✅ {e['servicio']} volvió a funcionar (incidente de {e.get('minutos', 0)} min)\n{url}")
        else:
            lineas.append(e.get("texto", ""))
    if len(eventos) > MAX_POR_MENSAJE:
        lineas.append(f"… y {len(eventos) - MAX_POR_MENSAJE} más. Ver {base_url.rstrip('/')}/incidentes")
    return "\n\n".join(lineas)[:4000]  # límite de Telegram: 4096 caracteres


def enviar(texto: str) -> bool:
    cfg = get_settings()
    if not enabled() or not texto:
        return False
    try:
        r = httpx.post(f"https://api.telegram.org/bot{cfg.telegram_bot_token}/sendMessage",
                       json={"chat_id": cfg.telegram_chat_id, "text": texto, "disable_web_page_preview": True},
                       timeout=15, trust_env=False)
        r.raise_for_status()
        return True
    except httpx.HTTPError as exc:  # no detener el programador por un aviso fallido
        log.warning("no se pudo enviar el aviso de Telegram: %s", type(exc).__name__)
        return False


def avisar_eventos(eventos: list[dict]) -> bool:
    if not eventos:
        return False
    return enviar(formatear(eventos, get_settings().public_url))
