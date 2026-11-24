"""Experiencia de la ficha y la portada: nombres públicos de sondas, estado «Volvió» y acción principal."""
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from pulso.db import session_scope, utcnow
from pulso.models import Incident, Region, Service, ServiceState
from pulso.web import app as web
from pulso.web.app import app, texto_publico, titular_servicio, ubicacion_publica, volvio


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def _estado(slug: str, state: str, since_min: int = 30, regions=None) -> int:
    with session_scope() as db:
        svc = db.query(Service).filter_by(slug=slug).one()
        db.add(ServiceState(service_id=svc.id, state=state, since=utcnow() - timedelta(minutes=since_min),
                            updated_at=utcnow(), regions=regions or {}, reasons=["Motivo de prueba."]))
        return svc.id


def test_nombres_publicos_de_las_sondas():
    assert ubicacion_publica("santiago") == "centro de datos de Santiago"
    assert ubicacion_publica("santiago-hogar") == "red residencial de Santiago"
    assert ubicacion_publica("cloudflare") == "red de Cloudflare"


def test_texto_publico_reemplaza_solo_nombres_de_sondas(client):
    with session_scope() as db:
        db.add(Region(name="santiago-hogar", last_seen_at=utcnow(), country="CL"))
    web._REGIONES_CACHE["t"] = None
    texto = texto_publico("No responde desde 2 ubicaciones (santiago-hogar). Región Metropolitana de Santiago.")
    assert "red residencial de Santiago" in texto and "santiago-hogar" not in texto
    assert "Región Metropolitana de Santiago" in texto


def test_titular_recien_detectado():
    assert titular_servicio("X", "caido", utcnow()) == "X está caído (recién detectado)"
    assert titular_servicio("X", "caido", utcnow() - timedelta(minutes=12)) == "X está caído desde hace 12 min"


def test_volvio_solo_si_funciona_y_es_reciente():
    ahora = utcnow()
    inc = Incident(service_id=1, started_at=ahora - timedelta(minutes=50), recovered_at=ahora - timedelta(minutes=8),
                   peak_state="caido", timeline=[])
    v = volvio(inc, "operativo", ahora)
    assert v and v["reciente"] and v["duracion"] == "42 min"
    assert volvio(inc, "caido", ahora) is None
    viejo = Incident(service_id=1, started_at=ahora - timedelta(hours=9), recovered_at=ahora - timedelta(hours=7),
                     peak_state="caido", timeline=[])
    assert volvio(viejo, "operativo", ahora) is None


def test_ficha_caida_prioriza_reportar(client):
    _estado("github", "caido")
    html = client.get("/s/github").text
    assert "Me pasa a mí, reportar" in html and 'href="#reportar"' in html
    assert html.index("Me pasa a mí, reportar") < html.index("Agregar a mi radar")


def test_ficha_que_volvio(client):
    sid = _estado("github", "operativo", since_min=8)
    with session_scope() as db:
        db.add(Incident(service_id=sid, started_at=utcnow() - timedelta(minutes=50),
                        recovered_at=utcnow() - timedelta(minutes=8), ended_at=utcnow() - timedelta(minutes=2),
                        peak_state="caido", timeline=[]))
    html = client.get("/s/github").text
    assert "volvió a funcionar" in html and "Estuvo caído 42 min" in html
    assert "Me pasa a mí, reportar" not in html
    portada = client.get("/").text
    assert "Volvieron hace poco" in portada and 'data-hace' in portada
