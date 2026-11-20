"""Panel de administración, catálogo editable, ubicación de reportes y señales externas."""
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from pulso import alerta, catalog, geo, senales, status
from pulso.config import get_settings
from pulso.db import session_scope, utcnow
from pulso.models import Check, ExternalSignal, Region, Report, Service, ServiceState
from pulso.web import admin
from pulso.web.app import app

ORIGIN = {"Origin": "http://testserver"}
PASSWORD = "clave-de-prueba-larga"


@pytest.fixture
def panel(monkeypatch):
    monkeypatch.setattr(get_settings(), "admin_password_hash", admin.hash_password(PASSWORD))
    admin._attempts.clear()
    with TestClient(app) as c:
        yield c


def login(c):
    r = c.post("/admin/ingresar", content=f"clave={PASSWORD}", follow_redirects=False,
               headers={**ORIGIN, "Content-Type": "application/x-www-form-urlencoded"})
    assert r.status_code == 303
    page = c.get("/admin").text
    return page.split('name="csrf" value="')[1].split('"')[0]


def post(c, url, data):
    from urllib.parse import urlencode
    return c.post(url, content=urlencode(data), follow_redirects=False,
                  headers={**ORIGIN, "Content-Type": "application/x-www-form-urlencoded"})


# ------------------------------------------------------------------ panel
def test_panel_desactivado_sin_hash():
    with TestClient(app) as c:
        assert c.get("/admin").status_code == 404
        assert c.get("/admin/ingresar").status_code == 404


def test_hash_de_clave():
    h = admin.hash_password("una-clave-muy-larga")
    assert h.startswith("scrypt:") and "$" not in h and admin.verify_password("una-clave-muy-larga", h)
    assert not admin.verify_password("otra", h) and not admin.verify_password("x", "basura")


def test_panel_requiere_ingreso(panel):
    r = panel.get("/admin", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/admin/ingresar"
    assert "noindex" in panel.get("/admin/ingresar").text
    assert "Disallow: /admin" in panel.get("/robots.txt").text


def test_clave_incorrecta_y_limite(panel):
    codes = [post(panel, "/admin/ingresar", {"clave": "mala"}).status_code for _ in range(6)]
    assert codes[:5] == [401] * 5 and codes[5] == 429


def test_ingreso_desde_otro_origen_rechazado(panel):
    r = panel.post("/admin/ingresar", content=f"clave={PASSWORD}",
                   headers={"Origin": "https://malo.example", "Content-Type": "application/x-www-form-urlencoded"})
    assert r.status_code == 403


def test_crear_y_editar_servicio(panel):
    csrf = login(panel)
    data = {"csrf": csrf, "slug": "mi-banco", "nombre": "Mi Banco", "categoria": "Bancos", "pais": "CL",
            "url": "https://www.mibanco.example.cl/", "alias": "mb, banco mio", "asn": "", "activo": "1"}
    assert post(panel, "/admin/servicios/nuevo", data).status_code == 303
    with session_scope() as s:
        svc = s.query(Service).filter_by(slug="mi-banco").one()
        assert svc.edited_by_admin and svc.aliases == ["mb", "banco mio"]
        sid = svc.id
    data.update(nombre="Mi Banco Renovado", asn="7418, 27651")
    assert post(panel, f"/admin/servicios/{sid}", data).status_code == 303
    with session_scope() as s:
        svc = s.get(Service, sid)
        assert svc.name == "Mi Banco Renovado" and svc.asns == [7418, 27651]
    assert "Mi Banco Renovado" in panel.get("/s/mi-banco").text


def test_panel_valida_y_exige_csrf(panel):
    csrf = login(panel)
    base = {"csrf": csrf, "slug": "x-malo", "nombre": "X", "categoria": "Bancos", "pais": "CL", "activo": "1"}
    r = post(panel, "/admin/servicios/nuevo", {**base, "nombre": "Malo", "url": "http://inseguro.cl/"})
    assert r.status_code == 422 and "https" in r.text
    r = post(panel, "/admin/servicios/nuevo", {**base, "nombre": "Malo", "url": "https://ok.cl/", "slug": "Con Espacios"})
    assert r.status_code == 422
    r = post(panel, "/admin/servicios/nuevo", {**base, "nombre": "Malo", "url": "https://ok.cl/", "csrf": "otro"})
    assert r.status_code == 403


def test_catalogo_no_pisa_ediciones_del_panel(panel, tmp_path):
    csrf = login(panel)
    with session_scope() as s:
        sid = s.query(Service).filter_by(slug="bancoestado").one().id
    post(panel, f"/admin/servicios/{sid}", {"csrf": csrf, "nombre": "BancoEstado (editado)", "categoria": "Bancos",
                                             "pais": "CL", "url": "https://www.bancoestado.cl/", "activo": "1"})
    with session_scope() as s:
        res = catalog.sync(s, "catalog")
        assert res["editados_en_panel"] == 1
        assert s.get(Service, sid).name == "BancoEstado (editado)"


# ------------------------------------------------------------------ ubicación
def test_lugar_desde_registro_mmdb():
    rec = {"country": {"iso_code": "CL"}, "subdivisions": [{"names": {"en": "Valparaíso"}}],
           "city": {"names": {"en": "Viña del Mar"}}}
    p = geo.from_record(rec)
    assert (p.country, p.region, p.city) == ("CL", "Valparaíso", "Viña del Mar")
    assert p.label == "Viña del Mar, Valparaíso"
    assert geo.from_record(None) == geo.Place()


def test_lugar_desde_cabeceras_cloudflare(monkeypatch):
    monkeypatch.setattr(get_settings(), "geo_source", "cloudflare")
    p = geo.locate("1.2.3.4", {"cf-ipcountry": "CL", "cf-region": "Valpara%C3%ADso", "cf-ipcity": "Valparaíso"})
    assert p.country == "CL" and p.region == "Valparaíso"
    monkeypatch.setattr(get_settings(), "geo_source", "ninguna")
    assert geo.locate("1.2.3.4", {"cf-ipcountry": "CL"}) == geo.Place()


def test_reporte_guarda_lugar_y_no_la_ip(monkeypatch):
    monkeypatch.setattr(get_settings(), "geo_source", "cloudflare")
    with TestClient(app) as c:
        r = c.post("/api/reportar/bancoestado", json={"tipo": "login"},
                   headers={**ORIGIN, "cf-ipcountry": "CL", "cf-region": "Valpara%C3%ADso", "cf-ipcity": "Valpara%C3%ADso"})
        assert r.status_code == 200
        with session_scope() as s:
            rep = s.query(Report).one()
            assert (rep.country, rep.region) == ("CL", "Valparaíso")
            assert "testclient" not in str(rep.__dict__)
        html = c.get("/s/bancoestado").text
        assert "Dónde reportan" in html and "Valparaíso" in html


def _svc(s, slug, asns=None):
    svc = Service(slug=slug, name=slug.title(), category="Telecomunicaciones", country="CL",
                  url=f"https://{slug}.example/", asns=asns)
    s.add(svc)
    s.flush()
    s.add(Check(service_id=svc.id, region="santiago", ts=utcnow() - timedelta(seconds=30), kind="ok",
                status_code=200, latency_ms=200))
    return svc


def test_reportes_concentrados_sugieren_problema_local():
    with session_scope() as s:
        s.add(Region(name="santiago", last_seen_at=utcnow()))
        svc = _svc(s, "movistar")
        for i in range(8):
            s.add(Report(service_id=svc.id, kind="no_carga", ip_hash=f"h{i}", country="CL",
                         region="Valparaíso", city="Valparaíso" if i < 7 else None))
        for i in range(2):
            s.add(Report(service_id=svc.id, kind="no_carga", ip_hash=f"x{i}", country="CL", region="Metropolitana"))
        status.run(s)
        st = s.get(ServiceState, svc.id)
        assert st.state == "problemas"
        assert any("podría ser un problema local" in r and "Valparaíso" in r for r in st.reasons)


# ------------------------------------------------------------------ señales externas
IODA_SAMPLE = {"data": [
    {"location": "asn/7418", "start": 1795000000, "duration": 600, "location_name": "TELEFONICA CHILE",
     "datasource": "bgp", "method": "median"},
    {"location": "country/CL", "start": 1795000000, "duration": 300, "location_name": "Chile",
     "datasource": "ping-slash24", "method": "median"},
]}

RADAR_SAMPLE = {"result": {"annotations": [
    {"id": "abc", "startDate": "2026-11-18T10:00:00Z", "endDate": None, "locations": ["AR"], "asns": [7303],
     "asnsDetails": [{"asn": 7303, "name": "Telecom Argentina"}], "outage": {"outageCause": "POWER_OUTAGE"},
     "description": "Corte de energía"},
    {"id": "def", "startDate": "2026-11-18T10:00:00Z", "locations": ["US"], "asns": []},
]}}


def test_parse_ioda():
    from datetime import datetime, timezone
    items = senales.parse_ioda(IODA_SAMPLE, datetime.fromtimestamp(1795000000 + 650, tz=timezone.utc))
    asn = next(i for i in items if i["scope"] == "asn")
    pais = next(i for i in items if i["scope"] == "pais")
    assert asn["code"] == "7418" and asn["ended_at"] is None  # terminó hace < 15 min: sigue en curso
    assert pais["code"] == "CL" and pais["country"] == "CL"


def test_parse_radar_filtra_paises():
    items = senales.parse_radar(RADAR_SAMPLE, {"AR", "CL"})
    assert len(items) == 1 and items[0]["code"] == "7303" and items[0]["name"] == "Telecom Argentina"


def test_senal_de_red_pone_al_operador_con_problemas():
    with session_scope() as s:
        s.add(Region(name="santiago", last_seen_at=utcnow()))
        svc = _svc(s, "movistar-x", asns=[7418])
        s.add(ExternalSignal(source="ioda", external_id="asn/7418@1", scope="asn", code="7418", name="TELEFONICA",
                             started_at=utcnow() - timedelta(minutes=20)))
        status.run(s)
        st = s.get(ServiceState, svc.id)
        assert st.state == "problemas" and any("IODA" in r and "AS7418" in r for r in st.reasons)


def test_senal_de_pais_aparece_en_la_franja():
    with session_scope() as s:
        s.add(ExternalSignal(source="cloudflare_radar", external_id="x:CL", scope="pais", code="CL", name="Chile",
                             country="CL", started_at=utcnow() - timedelta(minutes=10)))
    with session_scope() as s:
        a = alerta.calcular(s)
    assert a["texto"] == "Caída de internet detectada en Chile (Cloudflare Radar)"
    with TestClient(app) as c:
        assert "Cloudflare Radar" in c.get("/incidentes").text


def test_senales_desactivadas_por_defecto():
    assert senales.enabled() is False


def test_panel_lee_y_borra_textos_de_otro(panel):
    csrf = login(panel)
    panel.post("/api/reportar/bancoestado", json={"tipo": "otro", "texto": "La app pide actualizar sin parar"},
               headers=ORIGIN)
    page = panel.get("/admin/reportes").text
    assert "La app pide actualizar sin parar" in page and "noindex" in page
    from pulso.db import session_scope
    from pulso.models import Report
    with session_scope() as s:
        rid = s.query(Report).one().id
    assert post(panel, f"/admin/reportes/{rid}/borrar", {"csrf": csrf}).status_code == 303
    assert "La app pide actualizar sin parar" not in panel.get("/admin/reportes").text
    with session_scope() as s:
        assert s.query(Report).count() == 1  # el reporte sigue contando
    assert post(panel, f"/admin/reportes/{rid}/borrar", {"csrf": "malo"}).status_code == 403


def test_textos_de_otro_requieren_sesion(panel):
    r = panel.get("/admin/reportes", follow_redirects=False)
    assert r.status_code == 303
