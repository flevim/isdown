"""RUM anónimo y clasificación del navegador sintético (sin abrir un Chromium real)."""
from fastapi.testclient import TestClient
from sqlalchemy import select

from pulso import navegador, rum
from pulso.db import session_scope, utcnow
from pulso.models import RumSample
from pulso.web.app import app


def test_navegador_clasifica_contenido_y_reto():
    ok = navegador.evaluar(navegador.Pagina(200, "https://www.banco.cl/", {}, "<h1>Banco</h1>", "Banco"),
                           {"debe_contener": ["Banco"]})
    assert ok.kind == "ok"
    reto = navegador.evaluar(navegador.Pagina(200, "https://www.banco.cl/", {"cf-mitigated": "challenge"},
                                              "ok", ""), None)
    assert reto.kind == "bloqueado"
    malo = navegador.evaluar(navegador.Pagina(200, "https://www.banco.cl/", {}, "<title>Error</title>", ""),
                             {"debe_contener": ["Banco"]})
    assert malo.kind == "contenido"
    mant = navegador.evaluar(navegador.Pagina(200, "https://www.banco.cl/", {}, "<h1>Mantenimiento</h1>", ""),
                             {"mantenimiento": ["Mantenimiento"]})
    assert mant.kind == "mantenimiento"


def test_rum_acepta_muestra_y_la_agrega():
    with TestClient(app) as c:
        for ms in (100, 200, 300):
            r = c.post("/api/rum", json={"site": "isdown", "route": "/s/banco?x=1", "ttfb_ms": ms,
                                         "lcp_ms": ms * 2, "cls": 0.01, "errores": 0, "recursos_fallidos": 1})
            assert r.status_code == 204
        datos = c.get("/api/rum/resumen", params={"site": "isdown", "horas": 24}).json()
    assert datos["muestras"] == 3
    ruta = next(x for x in datos["rutas"] if x["ruta"] == "/s/banco")
    assert ruta["muestras"] == 3 and ruta["recursos_fallidos"] == 3


def test_rum_rechaza_sitio_no_autorizado_y_cuerpo_invalido():
    with TestClient(app) as c:
        assert c.post("/api/rum", json={"site": "otro", "route": "/"}).status_code == 403
        assert c.post("/api/rum", data="no es json", headers={"Content-Type": "application/json"}).status_code == 422


def test_catalogo_acepta_render_browser():
    from pulso import catalog

    item = catalog.validate({"slug": "sitio-js", "nombre": "Sitio JS", "url": "https://sitio.example/",
                             "render": "browser"})
    assert item["render"] == "browser"


def test_catalogo_acepta_render_auto():
    from pulso import catalog

    item = catalog.validate({"slug": "sitio-auto", "nombre": "Sitio Auto", "url": "https://sitio.example/",
                             "render": "auto"})
    assert item["render"] == "auto"


def test_auto_usa_navegador_solo_cuando_el_http_esta_bloqueado(monkeypatch):
    from pulso import checker

    llamadas = []
    monkeypatch.setattr(checker, "_check", lambda *a, **k: checker.Result(kind="bloqueado", status_code=403,
                                                                         detail="HTTP 403: reto"))
    monkeypatch.setattr(navegador, "disponible", lambda: True)
    monkeypatch.setattr(navegador, "revisar", lambda *a, **k: llamadas.append(1) or checker.Result(
        kind="ok", status_code=200, detail="HTTP 200 (navegador)"))
    r = checker.check_url("https://sitio.example/", render="auto")
    assert r.kind == "ok" and llamadas == [1]

    monkeypatch.setattr(checker, "_check", lambda *a, **k: checker.Result(kind="ok", status_code=200,
                                                                         detail="HTTP 200"))
    r = checker.check_url("https://sitio.example/", render="auto")
    assert r.kind == "ok" and llamadas == [1]  # no vuelve a abrir el navegador si el HTTP funciona


def test_rum_no_guarda_url_completa_ni_datos_personales():
    with session_scope() as s:
        rum.guardar(s, site="isdown", route="/s/banco?correo=a@b.cl", ttfb_ms=100, lcp_ms=200,
                    inp_ms=None, cls=0, errores=0, recursos_fallidos=0, dispositivo="movil",
                    conexion="4g", now=utcnow())
    with session_scope() as s:
        fila = s.scalar(select(RumSample))
        assert fila.route == "/s/banco"
        assert not hasattr(fila, "ip") and not hasattr(fila, "user_agent")
