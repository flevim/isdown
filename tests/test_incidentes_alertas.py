from datetime import timedelta

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from pulso import avisos, pagos, status
from pulso.config import get_settings
from pulso.db import aware, session_scope, utcnow
from pulso.incidentes import duracion
from pulso.models import Check, Correction, Incident, OfficialStatus, PaymentStatus, Region, Report, Service, TelegramDelivery, TelegramFollow
from pulso.web.app import app


def nuevo_servicio(db, slug="prueba-operativa"):
    svc = Service(slug=slug, name="Comercio de prueba", url="https://example.com/", category="Pagos",
                  edited_by_admin=True)
    db.add(svc)
    db.flush()
    return svc


def medir(db, svc, sondas, fecha, respuesta):
    for sonda in sondas:
        sonda.last_seen_at = fecha
        db.add(Check(service_id=svc.id, region=sonda.name, ts=fecha, kind=respuesta))
    status.run(db, fecha)


def test_muestras_nuevas_redes_distintas_y_recuperacion_observada(monkeypatch):
    cfg = get_settings()
    monkeypatch.setattr(cfg, "alert_probe_networks", {"ce1": "misma", "ce2": "misma"})
    t0 = utcnow()
    with session_scope() as db:
        svc = nuevo_servicio(db)
        sondas = [Region(name=name) for name in ("ce1", "ce2")]
        db.add_all(sondas)
        medir(db, svc, sondas, t0 - timedelta(minutes=2), "ok")
        for minuto in range(-1, 6):
            medir(db, svc, sondas, t0 + timedelta(minutes=minuto), "timeout")
        inc = db.scalar(select(Incident))
        assert aware(inc.started_at) == t0 and inc.alert_ready_at is None
        monkeypatch.setattr(cfg, "alert_probe_networks", {})
        medir(db, svc, sondas, t0 + timedelta(minutes=6), "timeout")
        assert aware(inc.alert_ready_at) == t0 + timedelta(minutes=6)
        for minuto in range(7, 17):
            medir(db, svc, sondas, t0 + timedelta(minutes=minuto), "ok")
        # La recuperación se anuncia recién con 3 mediciones correctas por red (t0+9), no con la primera.
        assert aware(inc.recovered_at) == t0 + timedelta(minutes=9)
        assert aware(inc.ended_at) == t0 + timedelta(minutes=14)
        assert duracion(inc) == "9 min"


def test_corte_breve_permanece_en_historial_sin_habilitar_aviso():
    t0 = utcnow()
    with session_scope() as db:
        svc = nuevo_servicio(db)
        sondas = [Region(name=name) for name in ("a", "b")]
        db.add_all(sondas)
        medir(db, svc, sondas, t0 - timedelta(minutes=2), "ok")
        for minuto in (-1, 0, 1):
            medir(db, svc, sondas, t0 + timedelta(minutes=minuto), "timeout")
        for minuto in range(2, 11):
            medir(db, svc, sondas, t0 + timedelta(minutes=minuto), "ok")
        inc = db.scalar(select(Incident))
        # 3 OK (t0+4) y luego 5 min de cierre: el corte breve no habilita aviso.
        assert inc.ended_at and inc.alert_ready_at is None and duracion(inc) == "4 min"


def test_recuperacion_parcial_no_cierra_incidente():
    t0 = utcnow()
    with session_scope() as db:
        svc = nuevo_servicio(db)
        sondas = [Region(name=name) for name in ("centro", "residencial")]
        db.add_all(sondas)
        medir(db, svc, sondas, t0 - timedelta(minutes=2), "ok")
        for minuto in range(-1, 6):
            medir(db, svc, sondas, t0 + timedelta(minutes=minuto), "timeout")
        inc = db.scalar(select(Incident))
        assert inc.alert_ready_at is not None
        for minuto in range(6, 14):
            fecha = t0 + timedelta(minutes=minuto)
            sondas[1].last_seen_at = fecha
            db.add(Check(service_id=svc.id, region=sondas[1].name, ts=fecha, kind="timeout"))
            medir(db, svc, sondas[:1], fecha, "ok")
            assert svc.state.state == "problemas"
        assert inc.recovered_at is None and inc.ended_at is None and inc.alert_checked_at is None

        for minuto in range(14, 22):
            fecha = t0 + timedelta(minutes=minuto)
            # La red residencial sigue reportando (y fallando); no es falta de datos.
            sondas[1].last_seen_at = fecha
            db.add(Check(service_id=svc.id, region=sondas[1].name, ts=fecha, kind="timeout"))
            medir(db, svc, sondas[:1], fecha, "ok")
            assert svc.state.state == "problemas"
        assert inc.recovered_at is None and inc.ended_at is None

        for minuto in range(22, 31):
            medir(db, svc, sondas, t0 + timedelta(minutes=minuto), "ok")
        # Tres OK desde ambas redes recién en t0+24; el cierre espera 5 min más.
        assert aware(inc.recovered_at) == t0 + timedelta(minutes=24)
        assert aware(inc.ended_at) == t0 + timedelta(minutes=29)


def test_fuente_antigua_no_califica_y_una_fresca_califica_de_inmediato():
    now = utcnow()
    with session_scope() as db:
        svc = nuevo_servicio(db)
        source = OfficialStatus(service_id=svc.id, indicator="major", fetched_at=now - timedelta(minutes=9))
        db.add(source)
        assert status.run(db, now)["incidentes_abiertos"] == 0
        source.fetched_at = now
        assert status.run(db, now)["incidentes_abiertos"] == 1
        inc = db.scalar(select(Incident))
        assert aware(inc.alert_ready_at) == now
        source.indicator = "none"
        for minutes in (2, 4, 6, 8):
            source.fetched_at = now + timedelta(minutes=minutes)
            status.run(db, source.fetched_at)
        assert inc.ended_at and duracion(inc) == "2 min"


def test_pagos_exige_falla_mayor_en_componente_principal():
    now = utcnow()
    with session_scope() as db:
        svc = nuevo_servicio(db, "khipu")
        principal = pagos.PROVEEDORES[svc.slug]["principal"]
        source = PaymentStatus(service_id=svc.id, fetched_at=now, active=[], recent=[],
                               components={principal: "operational", "3zyz95fh5c97": "major_outage"})
        db.add(source)
        assert status.run(db, now)["incidentes_abiertos"] == 0
        source.components = {principal: "major_outage"}
        status.run(db, now)
        inc = db.scalar(select(Incident))
        assert inc.scope == "pagos" and aware(inc.alert_ready_at) == now
        source.components = {principal: "operational"}
        source.fetched_at = now + timedelta(minutes=2)
        status.run(db, source.fetched_at)
        status.run(db, now + timedelta(minutes=7))  # sigue siendo la misma lectura
        assert inc.ended_at is None
        source.fetched_at = now + timedelta(minutes=8)
        status.run(db, source.fetched_at)
        assert inc.ended_at and duracion(inc) == "2 min"


def test_telegram_alta_baja_y_cierre_solo_a_quien_recibio_la_apertura(monkeypatch):
    now = utcnow()
    cfg = get_settings()
    monkeypatch.setattr(cfg, "telegram_bot_token", "123:prueba")
    monkeypatch.setattr(cfg, "telegram_bot_username", "EjemploPulsoBot")
    monkeypatch.setattr(cfg, "telegram_chat_id", "99")
    monkeypatch.setattr(cfg, "public_alerts", True)  # el flujo de suscriptores públicos solo existe con las alertas públicas encendidas
    monkeypatch.setattr(avisos, "utcnow", lambda: now)
    with session_scope() as db:
        sid = nuevo_servicio(db).id

    sent, updates = [], []

    def update(uid, chat, cmd, kind="private"):
        updates.append({"update_id": uid, "message": {"chat": {"id": chat, "type": kind}, "text": cmd}})

    def send(method, payload):
        request = httpx.Request("POST", "https://bot.example/")
        if method == "getUpdates":
            return httpx.Response(200, json={"result": [u for u in updates if u["update_id"] >= payload["offset"]]}, request=request)
        sent.append((payload["chat_id"], payload["text"]))
        return httpx.Response(200, request=request)

    monkeypatch.setattr(avisos, "_api", send)
    update(1, 42, f"/start follow_{sid}")
    update(2, 43, f"/start follow_{sid}", "group")
    assert avisos.task_telegram() == {"avisos": 0}
    with session_scope() as db:
        assert db.get(TelegramFollow, ("42", sid)) and not db.get(TelegramFollow, ("43", sid))
        inc = Incident(service_id=sid, started_at=now, peak_state="caido", alert_ready_at=now, alert_checked_at=now)
        db.add(inc)
        db.flush()
        iid = inc.id
    assert avisos.task_telegram() == {"avisos": 2}
    assert avisos.task_telegram() == {"avisos": 0}
    update(3, 42, f"/start unfollow_{sid}")
    update(4, 44, f"/start follow_{sid}")
    now += timedelta(minutes=8)
    with session_scope() as db:
        inc = db.get(Incident, iid)
        inc.recovered_at, inc.ended_at = now - timedelta(minutes=5), now
    assert avisos.task_telegram() == {"avisos": 1}
    assert [chat for chat, msg in sent if "recuperación confirmada" in msg] == ["99"]
    assert f"/incidentes/{iid}" in sent[-1][1] and "3 min" in sent[-1][1]
    with session_scope() as db:
        assert db.get(TelegramDelivery, (iid, "99")).closed_at
        assert not db.get(TelegramFollow, ("42", sid))


def test_enlace_publico_duracion_anterior_y_correcciones_privadas(monkeypatch):
    cfg = get_settings()
    monkeypatch.setattr(cfg, "telegram_bot_token", "123:prueba")
    monkeypatch.setattr(cfg, "telegram_bot_username", "EjemploPulsoBot")
    monkeypatch.setattr(cfg, "public_alerts", True)  # el botón público exige la bandera de lanzamiento
    now = utcnow()
    with session_scope() as db:
        svc = nuevo_servicio(db)
        inc = Incident(service_id=svc.id, started_at=now - timedelta(minutes=8), ended_at=now, peak_state="caido",
                       timeline=[{"tipo": "recupera", "ts": (now - timedelta(minutes=5)).isoformat(),
                                  "texto": "Volvió a responder", "estado": "operativo"}])
        db.add(inc)
        db.flush()
        iid, sid, slug = inc.id, svc.id, svc.slug
    with TestClient(app) as client:
        page = client.get(f"/s/{slug}")
        assert f"https://t.me/EjemploPulsoBot?start=follow_{sid}" in page.text
        detail = client.get(f"/incidentes/{iid}")
        assert detail.status_code == 200 and "Cierre confirmado" in detail.text
        assert "<dd>3 min</dd>" in detail.text and "Compartir incidente" in detail.text
        assert client.get(f"/og/incidentes/{iid}.png").headers["content-type"] == "image/png"
        url = f"/corregir?incidente={iid}"
        assert client.post(url, data={"texto": "No fue una caída"}).status_code == 403
        result = client.post(url, headers={"Origin": "http://testserver"},
                             data={"texto": "No fue una caída. Datos: correo@example.com"})
        assert result.status_code == 200 and "Recibimos tu corrección" in result.text
        assert "No fue una caída" not in client.get(f"/incidentes/{iid}").text
    with session_scope() as db:
        correction = db.scalar(select(Correction))
        assert correction.incident_id == iid and correction.service_id == sid
        assert "correo@example.com" not in correction.text
        assert db.scalar(select(func.count()).select_from(Report)) == 0
