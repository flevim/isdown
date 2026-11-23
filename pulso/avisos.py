"""Telegram para la salud de isdown y las suscripciones a incidentes confirmados."""
from __future__ import annotations

import logging
import re
from collections import defaultdict
from datetime import datetime, timedelta

import httpx
from sqlalchemy import delete, func, or_, select, text
from sqlalchemy.orm import Session

from .config import get_settings
from .db import aware, session_scope, utcnow
from .incidentes import duracion
from .models import Incident, SchedulerRun, Service, TelegramDelivery, TelegramFollow
from .pagos import PROVEEDORES

log = logging.getLogger(__name__)
MAX_FOLLOWS = 30
MAX_CHATS_PER_RUN = 5


def enabled() -> bool:
    cfg = get_settings()
    return bool(cfg.telegram_bot_token and cfg.telegram_chat_id)


def bot_username() -> str:
    cfg = get_settings()
    username = cfg.telegram_bot_username.strip().lstrip("@")
    return username if cfg.telegram_bot_token and re.fullmatch(r"[A-Za-z0-9_]{5,32}", username) else ""


def _api(method: str, payload: dict) -> httpx.Response:
    token = get_settings().telegram_bot_token
    return httpx.post(f"https://api.telegram.org/bot{token}/{method}", json=payload, timeout=4, trust_env=False)


def _send(chat: str, message: str) -> int:
    try:
        res = _api("sendMessage", {"chat_id": chat, "text": message, "disable_web_page_preview": True})
        res.raise_for_status()
        return 200
    except httpx.HTTPStatusError as exc:
        log.warning("Telegram rechazó un mensaje (HTTP %s)", exc.response.status_code)
        return exc.response.status_code
    except httpx.HTTPError as exc:
        log.warning("No se pudo enviar a Telegram: %s", type(exc).__name__)
        return 0


def enviar(texto: str) -> bool:
    return bool(enabled() and texto and _send(get_settings().telegram_chat_id, texto) == 200)


def _unsubscribe(s: Session, chat: str, service_id: int | None = None) -> None:
    follows = delete(TelegramFollow).where(TelegramFollow.chat_id == chat)
    deliveries = delete(TelegramDelivery).where(TelegramDelivery.chat_id == chat)
    if service_id is not None:
        follows = follows.where(TelegramFollow.service_id == service_id)
        deliveries = deliveries.where(TelegramDelivery.incident_id.in_(select(Incident.id).where(Incident.service_id == service_id)))
    s.execute(follows)
    if chat != get_settings().telegram_chat_id:
        s.execute(deliveries)


def _command(s: Session, chat: str, message: str, now: datetime, username: str) -> str | None:
    cmd, _, payload = message.strip().partition(" ")
    if cmd == "/parar":
        _unsubscribe(s, chat)
        return "Dejaste de seguir todos los servicios. Puedes volver a seguirlos desde isdown."
    if cmd == "/mis_servicios":
        follows = s.execute(select(Service.id, Service.name).join(TelegramFollow)
                            .where(TelegramFollow.chat_id == chat).order_by(Service.name)).all()
        if not follows:
            return "Aún no sigues servicios. Abre una ficha en isdown y elige «Seguir por Telegram»."
        links = [f"{name} · https://t.me/{username}?start=unfollow_{sid}" for sid, name in follows]
        return ("Para dejar de seguir un servicio, abre su enlace. Para cancelar todo, usa /parar.\n\n"
                + "\n".join(links))[:4000]
    if cmd != "/start":
        return None
    target = re.fullmatch(r"(follow|unfollow)_([1-9][0-9]{0,8})", payload.strip())
    if not target:
        return "Abre una ficha en isdown para seguir sus avisos. Usa /mis_servicios para verlos o /parar para cancelarlos."
    action, raw_id = target.groups()
    service_id = int(raw_id)
    svc = s.get(Service, service_id)
    if action == "unfollow":
        _unsubscribe(s, chat, service_id)
        return f"Dejaste de seguir {svc.name}." if svc else "La suscripción fue eliminada."
    if not svc or not svc.active:
        return "Ese servicio ya no está disponible en isdown."
    if s.get(TelegramFollow, (chat, service_id)) is None:
        count = s.scalar(select(func.count()).select_from(TelegramFollow).where(TelegramFollow.chat_id == chat))
        if count >= MAX_FOLLOWS:
            return f"Puedes seguir hasta {MAX_FOLLOWS} servicios. Usa /mis_servicios para editarlos."
        s.add(TelegramFollow(chat_id=chat, service_id=service_id, created_at=now))
    return f"Sigues a {svc.name}. Recibirás avisos de nuevos incidentes confirmados. Gestiona tus avisos con /mis_servicios."


def _poll(s: Session, now: datetime, username: str) -> dict[str, str]:
    bot_id = get_settings().telegram_bot_token.partition(":")[0]
    name = f"telegram-cursor-{bot_id[:20]}"
    cursor = s.get(SchedulerRun, name) or SchedulerRun(name=name, last_result={})
    try:
        res = _api("getUpdates", {"offset": cursor.last_result.get("offset", 0), "limit": 15,
                                  "timeout": 0, "allowed_updates": ["message"]})
        res.raise_for_status()
        updates = res.json()["result"]
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        log.warning("No se pudieron leer los comandos de Telegram: %s", type(exc).__name__)
        return {}
    responses = {}
    for update in updates:
        message = update.get("message", {})
        chat = message.get("chat", {})
        if chat.get("type") == "private" and chat.get("id") and isinstance(message.get("text"), str):
            chat_id = str(chat["id"])
            reply = _command(s, chat_id, message["text"], now, username)
            if reply:
                responses[chat_id] = reply
        cursor.last_result = {"offset": update["update_id"] + 1}
    if updates:
        cursor.last_run_at = now
        s.add(cursor)
    return responses


def _line(inc: Incident, svc: Service, closing: bool) -> str:
    base = get_settings().public_url.rstrip("/")
    if inc.scope == "pagos":
        name = PROVEEDORES.get(svc.slug, {}).get("nombre", svc.name)
    elif inc.alert_source == "oficial":
        name = svc.name
    else:
        name = f"Sitio web de {svc.name}"
    title = f"✅ {name}: recuperación confirmada · {duracion(inc).lower()} de incidencia observada" if closing else (
        f"🔴 {name}: interrupción confirmada\n{(inc.summary or '')[:300]}")
    return f"{title}\n{base}/incidentes/{inc.id}"


def _deliver(s: Session, now: datetime, responses: dict[str, str], username: str) -> int:
    cfg = get_settings()
    operator = cfg.telegram_chat_id
    recent = now - timedelta(minutes=3)
    incidents = s.execute(select(Incident, Service).join(Service).where(
        or_(Incident.alert_checked_at >= recent, Incident.ended_at >= now - timedelta(days=1)),
        Incident.alert_ready_at.is_not(None)).order_by(Incident.alert_ready_at, Incident.id)).all()
    services = {svc.id for _, svc in incidents}
    follows = defaultdict(dict)
    if username and services:
        for row in s.scalars(select(TelegramFollow).where(TelegramFollow.service_id.in_(services))):
            follows[row.service_id][row.chat_id] = aware(row.created_at)
    notices = defaultdict(list)
    deliveries = {(row.incident_id, row.chat_id): row for row in s.scalars(select(TelegramDelivery).where(
        TelegramDelivery.incident_id.in_([inc.id for inc, _ in incidents])))} if incidents else {}
    for inc, svc in incidents:
        chats = {chat for chat, followed in follows.get(svc.id, {}).items() if followed <= aware(inc.alert_ready_at)}
        if operator:
            chats.add(operator)
        for chat in sorted(chats):
            if len(notices[chat]) >= 4:
                continue
            row = deliveries.get((inc.id, chat))
            if row and row.retry_at and aware(row.retry_at) > now:
                continue
            closing = inc.ended_at is not None
            if closing:
                if not row or not row.opened_at or row.closed_at:
                    continue
            elif not svc.active or not inc.alert_checked_at or aware(inc.alert_checked_at) < recent or (row and row.opened_at):
                continue
            notices[chat].append((inc, svc, row, closing))

    sent = 0
    chats = dict.fromkeys((*responses, *(chat for chat, items in notices.items() if items)))
    for chat in list(chats)[:MAX_CHATS_PER_RUN + len(responses)]:
        items = notices.get(chat, [])
        lines = [responses[chat]] if chat in responses else []
        if not lines:  # una sola respuesta por chat en este ciclo
            lines = [_line(inc, svc, closing) for inc, svc, _, closing in items]
        code = _send(chat, "\n\n".join(lines))
        if code == 403 and chat != operator:
            _unsubscribe(s, chat)
            continue
        if code == 429 and chat in responses:
            break
        if chat in responses:
            continue
        for inc, _, row, closing in items:
            row = row or TelegramDelivery(incident_id=inc.id, chat_id=chat)
            if code == 200:
                if closing:
                    row.closed_at = now
                else:
                    row.opened_at = now
                row.retry_at = None
                sent += 1
            else:
                row.retry_at = now + timedelta(minutes=2)
            s.add(row)
        if code == 429:
            break
    return sent


def task_telegram() -> dict:
    username = bot_username()
    if not (username or enabled()):
        return {"avisos": 0}
    now = utcnow()
    with session_scope() as s:
        if s.get_bind().dialect.name == "postgresql" and not s.scalar(text("SELECT pg_try_advisory_xact_lock(7943281)")):
            return {"avisos": 0}
        replies = _poll(s, now, username) if username else {}
        return {"avisos": _deliver(s, now, replies, username)}
