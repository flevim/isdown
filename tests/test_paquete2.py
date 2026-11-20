"""Paquete 2: opciones de reporte por servicio, «Otro» con texto, mapa de Chile, efecto dominó y titulares."""
import pytest
from fastapi.testclient import TestClient

from pulso import regiones_cl, reportes
from pulso.db import session_scope
from pulso.models import Dependency, Report, Service, ServiceState
from pulso.web.app import app, titular_portada, titular_servicio

ORIGIN = {"Origin": "http://testserver"}


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def test_opciones_por_servicio_y_categoria():
    assert "historias" in reportes.opciones("instagram", "Mensajería y redes")
    assert "transferencias" in reportes.opciones("bancoestado", "Bancos")
    assert reportes.opciones("cualquiera", "Categoría nueva")[-1] == "otro"
    assert all(k in reportes.ETIQUETAS for cat in reportes.POR_CATEGORIA.values() for k in cat)


def test_pagina_muestra_opciones_propias(client):
    html = client.get("/s/instagram").text
    assert "No cargan las historias" in html and "data-mostrar-otro" in html
    assert "No puedo transferir" in client.get("/s/bancoestado").text


def test_tipo_de_otro_servicio_se_rechaza(client):
    assert client.post("/api/reportar/bancoestado", json={"tipo": "historias"}, headers=ORIGIN).status_code == 422
    assert client.post("/api/reportar/instagram", json={"tipo": "historias"}, headers=ORIGIN).status_code == 200


def test_otro_guarda_texto_limpio_y_no_se_publica(client):
    texto = "Falla el comprobante, escríbanme a ana@correo.cl o al +56 9 1234 5678"
    assert client.post("/api/reportar/bancoestado", json={"tipo": "otro", "texto": texto}, headers=ORIGIN).status_code == 200
    with session_scope() as s:
        rep = s.query(Report).one()
        assert "ana@correo.cl" not in rep.texto and "5678" not in rep.texto and "Falla el comprobante" in rep.texto
    assert "Falla el comprobante" not in client.get("/s/bancoestado").text  # nunca en el sitio público
    assert "Falla el comprobante" not in client.get("/api/servicios/bancoestado").text


def test_texto_solo_con_otro(client):
    client.post("/api/reportar/bancoestado", json={"tipo": "login", "texto": "hola"}, headers=ORIGIN)
    with session_scope() as s:
        assert s.query(Report).one().texto is None


def test_regiones_de_chile():
    assert regiones_cl.clave("Santiago Metropolitan") == "RM"
    assert regiones_cl.clave("Región de Valparaíso") == "V"
    assert regiones_cl.clave("Bio Bio") == "VIII"
    assert regiones_cl.clave("Los Lagos Region") == "X" and regiones_cl.clave("Los Rios") == "XIV"
    assert regiones_cl.clave("Mendoza") is None
    m = regiones_cl.mapa({"Santiago Metropolitan": 10, "Valparaiso": 2, None: 1})
    assert m["total"] == 12 and m["sin_region"] == 1 and len(m["filas"]) == 16
    rm = next(f for f in m["filas"] if f["clave"] == "RM")
    assert rm["nivel"] == 4 and m["filas"][0]["clave"] == "XV"  # de norte a sur


def test_mapa_en_portada_y_servicio(client):
    client.post("/api/reportar/bancoestado", json={"tipo": "login"}, headers=ORIGIN)
    with session_scope() as s:
        s.query(Report).update({"country": "CL", "region": "Santiago Metropolitan"})
    assert "cl-map__row--4" in client.get("/").text
    assert "Dónde reportan en Chile" in client.get("/s/bancoestado").text


def test_efecto_domino(client):
    with session_scope() as s:
        github = s.query(Service).filter_by(slug="github").one()
        s.add(Dependency(service_id=github.id, kind="cdn", provider_key="cloudflare"))
        s.merge(ServiceState(service_id=github.id, state="caido"))
    html = client.get("/s/cloudflare").text
    assert "Efecto dominó" in html and "Con problemas ahora (1)" in html and "/s/github" in html


def test_titulares():
    assert titular_servicio("SII", "operativo", None) == "SII funciona con normalidad"
    assert titular_servicio("SII", "caido", None) == "SII está caído"
    t, b = titular_portada([], {"operativo": 400}, 407)
    assert t == "Todo funciona con normalidad" and "407" in b
