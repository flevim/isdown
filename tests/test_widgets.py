"""Familia de widgets embebibles: tipos, personalización, seguridad y aviso de checkout."""
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from pulso import limites
from pulso.db import session_scope, utcnow
from pulso.models import PaymentStatus, Service, ServiceState
from pulso.pagos import PROVEEDORES
from pulso.web.app import app


@pytest.fixture
def c():
    limites.CACHE._datos.clear() if hasattr(limites.CACHE, "_datos") else None
    with TestClient(app) as cliente:
        yield cliente


def _estado(slug, state, minutos=30):
    with session_scope() as db:
        svc = db.query(Service).filter_by(slug=slug).one()
        db.add(ServiceState(service_id=svc.id, state=state, since=utcnow() - timedelta(minutes=minutos), updated_at=utcnow()))


def _pago(slug, estado_principal="operational", activos=None):
    prov = PROVEEDORES[slug]
    with session_scope() as db:
        svc = db.query(Service).filter_by(slug=slug).one()
        comps = {c_: "operational" for c_ in prov["funciones"]}
        comps[prov["principal"]] = estado_principal
        db.add(PaymentStatus(service_id=svc.id, fetched_at=utcnow(), components=comps, active=activos or [], recent=[]))


def test_senal_con_personalizacion(c):
    r = c.get("/embed/github?v=senal&tema=claro&fondo=transparente&esquinas=redondas&tamano=l&letra=sistema&marco=linea&acento=0f9d6b")
    assert r.status_code == 200
    for clase in ("w--senal", "w--claro", "w--transparente", "w--esq-redondas", "w--t-l", "w--letra-sistema", "w--marco-linea"):
        assert clase in r.text
    assert "/embed/acento.css?c=0f9d6b" in r.text and "w__corte" in r.text
    assert "font-src 'self'" in r.headers["content-security-policy"] and "script-src" not in r.headers["content-security-policy"]


def test_widget_antiguo_sigue_igual(c):
    r = c.get("/embed/transbank?v=tarjeta&tema=oscuro")
    assert r.status_code == 200 and "w--tarjeta" in r.text and "w--oscuro" in r.text


@pytest.mark.parametrize("ruta", ["/embed/github?acento=zzz", "/embed/github?tema=rosa", "/embed/github?sin=todo",
                                  "/embed/radar?servicios=", "/embed/radar?servicios=" + ",".join(f"s{i}" for i in range(9)),
                                  "/embed/aviso?servicios=github", "/embed/aviso?vacio=nada", "/embed/github?v=gigante"])
def test_parametros_invalidos(c, ruta):
    assert c.get(ruta).status_code == 400


def test_acento_css_no_inyecta(c):
    r = c.get("/embed/acento.css?c=0f9d6b")
    assert r.headers["content-type"].startswith("text/css") and "--acento: #0f9d6b" in r.text
    assert "--acento-tinta: #ffffff" in r.text
    claro = c.get("/embed/acento.css?c=ffe066").text
    assert "--acento-tinta: #0d1117" in claro
    malo = c.get("/embed/acento.css?c=red;}body{display:none").text
    assert "#3b74ff" in malo and "display" not in malo


def test_radar_cuenta_y_lista_lo_que_falla(c):
    _estado("github", "caido")
    _estado("whatsapp", "operativo")
    r = c.get("/embed/radar?servicios=github,whatsapp&titulo=Nuestro%20stack")
    assert r.status_code == 200 and "Nuestro stack" in r.text and "w__red" in r.text
    assert "w__nodo--down" in r.text and "GitHub" in r.text


def test_radar_sin_servicios_validos(c):
    assert c.get("/embed/radar?servicios=no-existe").status_code == 404


def test_pagos_por_etapa(c):
    _pago("transbank")
    _pago("mercado-pago", "degraded_performance")
    r = c.get("/embed/pagos")
    assert r.status_code == 200 and "w__carril" in r.text
    assert "w__etapa--warn" in r.text and "Mercado Pago" in r.text


def test_aviso_vacio_y_con_problema(c):
    _pago("transbank")
    vacio = c.get("/embed/aviso?servicios=transbank").text
    assert "w--vacio-oculto" in vacio and "w__aviso-titulo" not in vacio
    linea = c.get("/embed/aviso?servicios=transbank&vacio=linea").text
    assert "Pagos sin incidencias informadas" in linea
    _pago("khipu", "partial_outage")
    con = c.get("/embed/aviso?servicios=khipu").text
    assert "w__aviso-titulo" in con and "Khipu" in con and "w--tono-warn" in con
    assert "No se te cobrará" not in con  # nunca promesas que isdown no puede cumplir


def test_generador(c):
    html = c.get("/widgets").text
    for marca in ("data-generador", "/embed/transbank", "Copiar código", 'value="radar"', 'value="aviso"', "data-w-acento"):
        assert marca in html
