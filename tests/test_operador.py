"""Avisos al operador por caídas visibles que no cumplen la regla de alertas públicas."""
from datetime import timedelta

import pytest

from pulso import avisos
from pulso.config import get_settings
from pulso.db import create_all, session_scope, utcnow
from pulso.models import Incident, OperatorNotice, Service, ServiceState


@pytest.fixture
def operador(monkeypatch):
    create_all()
    cfg = get_settings()
    monkeypatch.setattr(cfg, "telegram_bot_token", "token-de-prueba")
    monkeypatch.setattr(cfg, "telegram_chat_id", "123")
    monkeypatch.setattr(cfg, "operator_alert_minutes", 10)
    enviados = []
    monkeypatch.setattr(avisos, "_send", lambda chat, texto: enviados.append((chat, texto)) or 200)
    return enviados


def _servicio(db, slug="demo-op") -> Service:
    svc = Service(slug=slug, name="Servicio Demo", category="Pruebas", country="CL", url="https://demo.example")
    db.add(svc)
    db.flush()
    return svc


def _caida(minutos: int, estado="caido", confirmada=False) -> int:
    now = utcnow()
    with session_scope() as db:
        svc = _servicio(db)
        db.add(ServiceState(service_id=svc.id, state=estado, since=now - timedelta(minutes=minutos), updated_at=now))
        inc = Incident(service_id=svc.id, started_at=now - timedelta(minutes=minutos), peak_state="caido",
                       summary="Servicio Demo: caído.", timeline=[],
                       alert_ready_at=now if confirmada else None)
        db.add(inc)
        db.flush()
        return inc.id


def test_avisa_una_vez_tras_diez_minutos(operador):
    _caida(12)
    with session_scope() as s:
        assert avisos._operador(s, utcnow()) == 1
    with session_scope() as s:
        assert avisos._operador(s, utcnow()) == 0  # no repite
    assert len(operador) == 1 and "lleva 12 min caído" in operador[0][1] and operador[0][0] == "123"


def test_no_avisa_antes_de_tiempo_ni_si_ya_esta_confirmada(operador):
    _caida(5)
    with session_scope() as s:
        assert avisos._operador(s, utcnow()) == 0
    with session_scope() as s:
        s.query(Incident).delete(); s.query(ServiceState).delete(); s.query(Service).filter_by(slug="demo-op").delete()
    _caida(30, confirmada=True)  # la alerta pública ya le llega al operador
    with session_scope() as s:
        assert avisos._operador(s, utcnow()) == 0
    assert operador == []


def test_avisa_la_vuelta_con_duracion(operador):
    iid = _caida(15)
    with session_scope() as s:
        avisos._operador(s, utcnow())
    with session_scope() as s:
        inc = s.get(Incident, iid)
        inc.recovered_at = inc.started_at + timedelta(minutes=14)
    with session_scope() as s:
        assert avisos._operador(s, utcnow()) == 1
        assert s.get(OperatorNotice, iid).closed_at is not None
    assert "volvió: estuvo caído 14 min" in operador[-1][1]


def test_apagado_con_cero(operador, monkeypatch):
    monkeypatch.setattr(get_settings(), "operator_alert_minutes", 0)
    _caida(40)
    with session_scope() as s:
        assert avisos._operador(s, utcnow()) == 0
