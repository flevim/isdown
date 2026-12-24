"""Telegram para la salud de isdown y las suscripciones a incidentes confirmados."""
from __future__ import annotations

import logging
import re
from collections import defaultdict
from datetime import datetime, timedelta

import httpx
from sqlalchemy import delete, func, or_, select, text
from sqlalchemy.orm import Session

from . import limites
from .config import get_settings
from .db import aware, session_scope, utcnow
from .incidentes import duracion
from .models import (Incident, OperatorNotice, OperatorPaymentNotice, PaymentStatus, SchedulerRun, Service, ServiceState, TelegramChat, TelegramDelivery,
                     TelegramFollow, TelegramLink)
from .pagos import PROVEEDORES

log = logging.getLogger(__name__)
MAX_FOLLOWS = 30
MAX_CHATS_PER_RUN = 5


def chat_autorizado(chat: str) -> bool:
    """El bot solo atiende al operador y a los chats de la lista, salvo que las alertas públicas estén encendidas.
    Que `public_alerts` esté apagado no basta con ocultar el botón de la web: cualquiera que conozca el
    nombre del bot podría escribirle y quedar suscrito."""
    cfg = get_settings()
    if cfg.public_alerts or (cfg.telegram_chat_id and chat == cfg.telegram_chat_id):
        return True
    return chat in {c.strip() for c in cfg.telegram_allowed_chats.split(",") if c.strip()}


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


AYUDA = ("Comandos: /mis_servicios para ver y quitar servicios, /pausar para silenciar los avisos, "
         "/reanudar para volver a recibirlos y /parar para cancelar todo.")


def _en_curso(s: Session, chat: str, service_ids: list[int], now: datetime) -> list[str]:
    """Incidentes confirmados ya abiertos al suscribirse: se informan como "en curso" (no como apertura) y
    se anotan como recibidos, para que este chat reciba su cierre y nunca una apertura duplicada."""
    filas = s.execute(select(Incident.id, Service.name).join(Service, Incident.service_id == Service.id).where(
        Incident.service_id.in_(service_ids), Incident.ended_at.is_(None), Incident.alert_ready_at.is_not(None))).all()
    for iid, _ in filas:
        if s.get(TelegramDelivery, (iid, chat)) is None:
            s.add(TelegramDelivery(incident_id=iid, chat_id=chat, opened_at=now))
    return sorted({name for _, name in filas})


def _seguir(s: Session, chat: str, service_ids: list[int], now: datetime) -> tuple[list[str], bool]:
    """Agrega seguimientos sin duplicar y respetando el máximo. Devuelve (nombres agregados, se llenó)."""
    ya = set(s.scalars(select(TelegramFollow.service_id).where(TelegramFollow.chat_id == chat)))
    agregados, lleno = [], False
    for svc in s.scalars(select(Service).where(Service.id.in_(service_ids), Service.active.is_(True)).order_by(Service.name)):
        if svc.id in ya:
            continue
        if len(ya) >= MAX_FOLLOWS:
            lleno = True
            break
        s.add(TelegramFollow(chat_id=chat, service_id=svc.id, created_at=now))
        ya.add(svc.id)
        agregados.append(svc.name)
    return agregados, lleno


def _vinculo(s: Session, chat: str, token: str, now: datetime) -> str:
    import hashlib

    fila = s.get(TelegramLink, hashlib.sha256(token.encode()).hexdigest())
    if fila is None or fila.used_at is not None or aware(fila.expires_at) < now:
        return "Ese enlace ya no es válido (vence a los 15 minutos y sirve una sola vez). Pide uno nuevo en isdown."
    fila.used_at = now
    agregados, lleno = _seguir(s, chat, list(fila.service_ids or []), now)
    pref = s.get(TelegramChat, chat)
    if pref and pref.paused_at:
        pref.paused_at = None
    from . import analitica

    analitica.registrar("alertas_vinculo_completado")
    if agregados:
        analitica.registrar("alertas_suscripcion", n=len(agregados))
    partes = [("Listo. Ahora sigues: " + ", ".join(agregados) + ".") if agregados else
              "Ya seguías esos servicios."]
    if lleno:
        partes.append(f"Llegaste al máximo de {MAX_FOLLOWS} servicios.")
    curso = _en_curso(s, chat, list(fila.service_ids or []), now)
    if curso:
        partes.append("Ahora mismo hay un incidente en curso en " + ", ".join(curso) +
                      ". Te avisaremos cuando se recupere; los nuevos incidentes llegarán como avisos.")
    partes.append("Recibirás avisos solo de incidentes confirmados (varias redes de acuerdo o aviso oficial). " + AYUDA)
    return "\n\n".join(partes)


def _command(s: Session, chat: str, message: str, now: datetime, username: str) -> str | None:
    cmd, _, payload = message.strip().partition(" ")
    if cmd == "/pausar":
        pref = s.get(TelegramChat, chat) or TelegramChat(chat_id=chat)
        pref.paused_at = pref.paused_at or now
        s.add(pref)
        from . import analitica
        analitica.registrar("alertas_pausa")
        return "Avisos en pausa. Tus servicios siguen guardados. Usa /reanudar para volver a recibirlos."
    if cmd == "/reanudar":
        pref = s.get(TelegramChat, chat)
        if pref:
            pref.paused_at = None
        return "Avisos reanudados. Te avisaremos de nuevos incidentes confirmados."
    if cmd == "/parar":
        from . import analitica
        analitica.registrar("alertas_baja")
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
    vinculo = re.fullmatch(r"v_([A-Za-z0-9_-]{20,60})", payload.strip())
    if vinculo:
        return _vinculo(s, chat, vinculo.group(1), now)
    if not target:
        return "Abre una ficha en isdown para seguir sus avisos. " + AYUDA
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
            if not chat_autorizado(chat_id):
                log.info("Mensaje de Telegram ignorado: chat no autorizado")
            elif not limites.TELEGRAM.permitir(f"tg:{chat_id}")[0]:
                log.info("Mensaje de Telegram ignorado: demasiados comandos de un mismo chat")
            else:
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
    pausados = set(s.scalars(select(TelegramChat.chat_id).where(TelegramChat.paused_at.is_not(None)))) if incidents else set()
    for inc, svc in incidents:
        chats = {chat for chat, followed in follows.get(svc.id, {}).items()
                 if followed <= aware(inc.alert_ready_at) and chat not in pausados and chat_autorizado(chat)}
        if inc.ended_at is not None:
            # El cierre llega a quien recibió la apertura (o el aviso de "en curso" al suscribirse),
            # aunque se haya suscrito después de confirmarse el incidente.
            chats |= {chat for (iid, chat), row in deliveries.items()
                      if iid == inc.id and row.opened_at and not row.closed_at and chat not in pausados
                      and chat_autorizado(chat)}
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


MAX_OPERADOR_POR_CICLO = 5


def _operador(s: Session, now: datetime) -> int:
    """Caídas visibles en la página que no llegaron a la regla de alertas públicas: solo al operador.

    Se avisa una vez cuando el servicio lleva `operator_alert_minutes` caído y otra cuando vuelve.
    Si la caída luego se confirma, el aviso público ya llega al operador y aquí no se repite el cierre."""
    cfg = get_settings()
    chat = cfg.telegram_chat_id
    if not chat or cfg.operator_alert_minutes <= 0:
        return 0
    base = cfg.public_url.rstrip("/")
    limite = now - timedelta(minutes=cfg.operator_alert_minutes)
    enviados = 0
    # Aperturas: incidente abierto, el servicio sigue «caído», sin confirmar y sin aviso previo.
    abiertos = s.execute(
        select(Incident, Service, ServiceState).join(Service, Service.id == Incident.service_id)
        .join(ServiceState, ServiceState.service_id == Incident.service_id)
        .outerjoin(OperatorNotice, OperatorNotice.incident_id == Incident.id)
        .where(Incident.ended_at.is_(None), Incident.recovered_at.is_(None), Incident.alert_ready_at.is_(None),
               Incident.started_at <= limite, Incident.scope.is_(None), Service.active.is_(True),
               ServiceState.state == "caido", ServiceState.updated_at >= now - timedelta(minutes=5),
               OperatorNotice.incident_id.is_(None))
        .order_by(Incident.started_at).limit(MAX_OPERADOR_POR_CICLO)).all()
    for inc, svc, _st in abiertos:
        minutos = int((now - aware(inc.started_at)).total_seconds() // 60)
        texto = (f"🟠 {svc.name} lleva {minutos} min caído en isdown (sin confirmar para alertas públicas)\n"
                 f"{(inc.summary or '')[:240]}\n{base}/s/{svc.slug}")
        if _send(chat, texto) != 200:
            break
        s.add(OperatorNotice(incident_id=inc.id, opened_at=now))
        enviados += 1
    # Cierres: el servicio volvió (o el incidente se cerró) y no se confirmó después.
    pendientes = s.execute(
        select(OperatorNotice, Incident, Service).join(Incident, Incident.id == OperatorNotice.incident_id)
        .join(Service, Service.id == Incident.service_id)
        .where(OperatorNotice.closed_at.is_(None), OperatorNotice.opened_at.is_not(None),
               or_(Incident.recovered_at.is_not(None), Incident.ended_at.is_not(None)))
        .limit(MAX_OPERADOR_POR_CICLO)).all()
    for aviso, inc, svc in pendientes:
        if inc.alert_ready_at is None:
            dura = duracion(inc)
            detalle = "" if dura.startswith("Sin") else f": estuvo caído {dura.lower()}"
            texto = f"🟢 {svc.name} volvió{detalle}\n{base}/s/{svc.slug}"
            if _send(chat, texto) != 200:
                break
            enviados += 1
        aviso.closed_at = now
    return enviados


def _problemas_de_pago(fuente: PaymentStatus | None, slug: str, now: datetime) -> dict[str, str] | None:
    """{clave: texto} de lo que el proveedor informa como problema ahora. None si la fuente no está al día
    (sin lectura reciente no se afirma nada: ni apertura ni cierre)."""
    from .pagos import ficha

    f = ficha(slug, fuente, now)
    if not f["vigente"]:
        return None
    if f["tono"] != "problemas":
        return {}
    # La interrupción mayor del componente principal ya abre una alerta confirmada (nivel 1).
    if (fuente.components or {}).get(f["principal"]) == "major_outage":
        return {}
    aviso = f["aviso_principal"]
    if aviso:
        clave = f"aviso:{aviso['id']}"
        detalle = f"{aviso['titulo']}" + (f" ({aviso['alcance']})" if aviso.get("alcance") else "")
    else:
        funcion = next((x for x in f["funciones"] if x["codigo"] in ("degraded_performance", "partial_outage")), None)
        clave = f"funcion:{funcion['nombre'] if funcion else 'principal'}"
        detalle = f"{funcion['nombre']}: {funcion['estado'].lower()}" if funcion else ""
    return {clave: f["titular"] + (f"\n{detalle}" if detalle else "")}


# Primera lectura en que apareció cada problema de pagos: {(slug, clave): fetched_at}. Se avisa recién
# cuando sigue en una lectura posterior, así un aviso que el proveedor abre y cierra de inmediato, o una
# lectura vieja tras un reinicio, no genera un par apertura/cierre. Vive en memoria: el programador es
# un solo proceso y, si se reinicia, solo se demora una lectura.
_PAGOS_VISTOS: dict[tuple[str, str], datetime] = {}


def _operador_pagos(s: Session, now: datetime) -> int:
    """Problemas parciales o degradación que informa un proveedor de pagos: solo al operador.
    Un aviso por problema del proveedor (confirmado en dos lecturas) y otro cuando deja de informarlo."""
    from .pagos import PROVEEDORES as PAGOS

    cfg = get_settings()
    chat = cfg.telegram_chat_id
    if not chat or cfg.operator_alert_minutes <= 0:
        return 0
    base = cfg.public_url.rstrip("/")
    fuentes = dict(s.execute(select(Service.slug, PaymentStatus).join(PaymentStatus, PaymentStatus.service_id == Service.id)
                             .where(Service.slug.in_(PAGOS))).all())
    abiertos = {(n.slug, n.clave): n for n in s.scalars(select(OperatorPaymentNotice).where(OperatorPaymentNotice.closed_at.is_(None)))}
    enviados = 0
    for slug, prov in PAGOS.items():
        actuales = _problemas_de_pago(fuentes.get(slug), slug, now)
        if actuales is None:
            continue
        leida = aware(fuentes[slug].fetched_at)
        for llave in [k for k in _PAGOS_VISTOS if k[0] == slug and k[1] not in actuales]:
            del _PAGOS_VISTOS[llave]  # ya no aparece: si vuelve, se cuenta desde cero
        for clave, texto in actuales.items():
            if (slug, clave) in abiertos or s.get(OperatorPaymentNotice, (slug, clave)) is not None:
                continue
            primera = _PAGOS_VISTOS.setdefault((slug, clave), leida)
            if primera == leida:
                continue  # visto en una sola lectura: se espera la siguiente
            mensaje = f"🟡 Pagos: {texto}\nInformado por {prov['fuente']} en su página oficial.\n{base}/s/{slug}"
            if _send(chat, mensaje) != 200:
                return enviados
            s.add(OperatorPaymentNotice(slug=slug, clave=clave, texto=texto[:300], opened_at=now))
            enviados += 1
        for (n_slug, clave), aviso in abiertos.items():
            if n_slug == slug and clave not in actuales:
                if _send(chat, f"🟢 Pagos: {prov['nombre']} ya no informa ese problema ({clave.split(':', 1)[1]})\n{base}/s/{slug}") != 200:
                    return enviados
                aviso.closed_at = now
                enviados += 1
    return enviados


def task_telegram() -> dict:
    username = bot_username()
    if not (username or enabled()):
        return {"avisos": 0}
    now = utcnow()
    with session_scope() as s:
        if s.get_bind().dialect.name == "postgresql" and not s.scalar(text("SELECT pg_try_advisory_xact_lock(7943281)")):
            return {"avisos": 0}
        replies = _poll(s, now, username) if username else {}
        avisos = _deliver(s, now, replies, username)
        operador = (_operador(s, now) + _operador_pagos(s, now)) if enabled() else 0
        return {"avisos": avisos, **({"operador": operador} if operador else {})}
