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


# ---------- pagos: problemas parciales que informa el proveedor ----------
from pulso.models import OperatorPaymentNotice, PaymentStatus  # noqa: E402
from pulso.pagos import PROVEEDORES  # noqa: E402


def _pago(slug="mercado-pago", componentes=None, activos=None, hace_min=1) -> int:
    prov = PROVEEDORES[slug]
    with session_scope() as db:
        svc = db.query(Service).filter_by(slug=slug).one_or_none() or _servicio(db, slug)
        fila = db.get(PaymentStatus, svc.id)
        comps = {c: "operational" for c in prov["funciones"]}
        comps.update(componentes or {})
        if fila is None:
            fila = PaymentStatus(service_id=svc.id, fetched_at=utcnow(), components=comps, active=[], recent=[])
            db.add(fila)
        fila.components, fila.active, fila.fetched_at = comps, activos or [], utcnow() - timedelta(minutes=hace_min)
        return svc.id


def _aviso_mp():
    ahora = utcnow()
    return [{"id": "inc1", "titulo": "Demoras en avisos de confirmación de pago", "estado": "identified",
             "url": "https://status.mercadopago.com", "desde": (ahora - timedelta(minutes=30)).isoformat(),
             "actualizado": (ahora - timedelta(minutes=5)).isoformat(), "relevante": True, "mantencion": False,
             "alcance": "Chile", "funciones": ["Avisos de confirmación de pago"], "componentes": ["tdsv6blpx0fs"]}]


@pytest.fixture(autouse=True)
def _sin_memoria():
    avisos._PAGOS_VISTOS.clear()


def _dos_lecturas(**kw):
    """El aviso exige que el problema siga en una lectura posterior de la página oficial."""
    _pago(hace_min=3, **kw)
    with session_scope() as s:
        assert avisos._operador_pagos(s, utcnow()) == 0
    _pago(hace_min=1, **kw)


def test_pagos_espera_una_segunda_lectura(operador):
    _pago(componentes={"tdsv6blpx0fs": "degraded_performance"}, activos=_aviso_mp(), hace_min=3)
    with session_scope() as s:
        assert avisos._operador_pagos(s, utcnow()) == 0
    _pago(activos=[], hace_min=1)  # el proveedor lo cerró antes de la segunda lectura
    with session_scope() as s:
        assert avisos._operador_pagos(s, utcnow()) == 0
    assert operador == []


def test_pagos_avisa_problema_parcial_una_vez_y_su_fin(operador):
    _dos_lecturas(componentes={"tdsv6blpx0fs": "degraded_performance"}, activos=_aviso_mp())
    with session_scope() as s:
        assert avisos._operador_pagos(s, utcnow()) == 1
    with session_scope() as s:
        assert avisos._operador_pagos(s, utcnow()) == 0  # no repite
    assert "🟡 Pagos:" in operador[0][1] and "Demoras en avisos de confirmación de pago" in operador[0][1]
    _pago(activos=[])  # el proveedor ya no informa nada
    with session_scope() as s:
        assert avisos._operador_pagos(s, utcnow()) == 1
        assert s.query(OperatorPaymentNotice).one().closed_at is not None
    assert "ya no informa" in operador[-1][1]


def test_pagos_degradacion_sin_aviso_oficial(operador):
    _dos_lecturas(slug="transbank", componentes={PROVEEDORES["transbank"]["principal"]: "partial_outage"})
    with session_scope() as s:
        assert avisos._operador_pagos(s, utcnow()) == 1
    assert "Webpay Plus" in operador[0][1]


def test_pagos_no_avisa_con_fuente_vieja_ni_interrupcion_mayor(operador):
    _pago(componentes={"tdsv6blpx0fs": "degraded_performance"}, activos=_aviso_mp(), hace_min=30)
    _pago(slug="khipu", componentes={PROVEEDORES["khipu"]["principal"]: "major_outage"})
    with session_scope() as s:
        assert avisos._operador_pagos(s, utcnow()) == 0
    assert operador == []
