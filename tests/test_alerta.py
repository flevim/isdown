"""Franja de alerta global, buscador en la barra y barra inferior."""
import pytest
from fastapi.testclient import TestClient

from pulso import alerta
from pulso.db import session_scope
from pulso.models import Service, ServiceState
from pulso.web.app import app


@pytest.fixture
def client():
    with TestClient(app) as c:  # carga el catálogo
        yield c


def set_state(slug, state, cause=None):
    with session_scope() as s:
        svc = s.query(Service).filter_by(slug=slug).one()
        st = s.get(ServiceState, svc.id) or ServiceState(service_id=svc.id)
        st.state, st.cause_provider = state, cause
        s.add(st)


def test_sin_problemas_no_hay_franja(client):
    set_state("bancoestado", "problemas")  # uno solo no alcanza
    with session_scope() as s:
        assert alerta.calcular(s) is None
    r = client.get("/")
    assert 'id="alerta-global"' in r.text and "hidden" in r.text.split('id="alerta-global"')[1][:80]


def test_causa_comun_genera_franja_con_enlace_al_proveedor(client):
    for slug in ("x", "discord", "falabella"):
        set_state(slug, "caido", cause="cloudflare")
    with session_scope() as s:
        a = alerta.calcular(s)
    assert a["texto"] == "Cloudflare con problemas: 3 servicios afectados" and a["url"] == "/s/cloudflare"
    for page in ("/", "/s/bancoestado", "/incidentes", "/metodologia"):
        html = client.get(page).text
        assert "Cloudflare con problemas: 3 servicios afectados" in html, page
    assert client.get("/api/estado").json()["alerta_global"]["afectados"] == 3


def test_proveedor_caido_genera_franja(client):
    set_state("aws", "caido")
    with session_scope() as s:
        assert alerta.calcular(s)["url"] == "/s/aws"


def test_proveedor_solo_con_problemas_no_alarma(client):
    set_state("aws", "problemas")
    with session_scope() as s:
        assert alerta.calcular(s) is None


def test_muchos_servicios_sin_causa(client):
    for slug in ("bancoestado", "transbank", "sii", "entel", "wom"):
        set_state(slug, "problemas")
    with session_scope() as s:
        a = alerta.calcular(s)
    assert a["texto"] == "5 servicios con problemas en este momento" and a["url"] == "/"


def test_buscador_en_barra_solo_en_paginas_internas(client):
    assert 'id="q-top"' not in client.get("/").text
    html = client.get("/s/bancoestado").text
    assert 'id="q-top"' in html and 'action="/servicios"' in html


def test_barra_inferior_apunta_al_buscador_de_cada_pagina(client):
    assert 'data-focus="q"' in client.get("/").text
    assert 'data-focus="q-top"' in client.get("/s/bancoestado").text
