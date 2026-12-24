"""Sitio, API pública, reportes y API interna de las sondas."""
import hmac
import json
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from pulso import catalog
from pulso.checker import Blocked, _classify_status, detect_cdn, is_public_ip, resolve_public
from pulso.db import session_scope, utcnow
from pulso.models import Check, Dependency, Region, Report, Service, ServiceState
from pulso.sources import official
from pulso.web.app import app

ORIGIN = {"Origin": "http://testserver"}


@pytest.fixture
def client():
    with TestClient(app) as c:  # el arranque carga el catálogo
        yield c


def sig(region, token="solo-desarrollo"):
    return {"X-Pulso-Region": region, "X-Pulso-Firma": hmac.new(token.encode(), region.encode(), "sha256").hexdigest()}


# ------------------------------------------------------------------ catálogo
def test_catalogo_valido_y_cargado(client):
    items = catalog.parse("catalog")
    assert len(items) >= 70 and len({i["slug"] for i in items}) == len(items)
    with session_scope() as s:
        assert s.query(Service).count() == len(items)


def test_catalogo_rechaza_http_y_slugs_repetidos(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text('[[servicio]]\nslug="a"\nnombre="A"\nurl="http://a.cl/"\n', encoding="utf-8")
    with pytest.raises(catalog.CatalogError):
        catalog.parse(p)
    p.write_text('[[servicio]]\nslug="a"\nnombre="A"\nurl="https://a.cl/"\n[[servicio]]\nslug="a"\nnombre="B"\nurl="https://b.cl/"\n',
                 encoding="utf-8")
    with pytest.raises(catalog.CatalogError):
        catalog.parse(p)


# ------------------------------------------------------------------ páginas
def test_paginas_publicas(client):
    r = client.get("/")
    assert r.status_code == 200 and "¿Está caído?" in r.text and "BancoEstado" in r.text
    r = client.get("/s/bancoestado")
    assert r.status_code == 200 and "¿Está caído BancoEstado?" in r.text
    assert "Content-Security-Policy" in r.headers
    assert client.get("/s/no-existe").status_code == 404
    assert client.get("/incidentes").status_code == 200
    assert client.get("/metodologia").status_code == 200
    assert "/s/whatsapp" in client.get("/sitemap.xml").text
    assert "Disallow: /api/interno/" in client.get("/robots.txt").text


def test_busqueda_sin_acentos_y_alias(client):
    assert "ClaveÚnica" in client.get("/?q=claveunica").text
    assert "X (Twitter)" in client.get("/?q=twitter").text
    assert "isdown aún no vigila" in client.get("/?q=zzzz").text


def test_api_estado(client):
    d = client.get("/api/estado").json()
    assert any(x["slug"] == "whatsapp" and x["estado"] == "desconocido" for x in d["servicios"])
    assert client.get("/api/servicios/whatsapp").json()["nombre"] == "WhatsApp"


# ------------------------------------------------------------------ reportes
def test_reporte_ok_y_limite(client):
    r = client.post("/api/reportar/bancoestado", json={"tipo": "login"}, headers=ORIGIN)
    assert r.status_code == 200 and r.json()["ok"]
    r = client.post("/api/reportar/bancoestado", json={"tipo": "login"}, headers=ORIGIN)
    assert r.status_code == 429
    with session_scope() as s:
        rep = s.query(Report).one()
        assert len(rep.ip_hash) == 64 and "testclient" not in rep.ip_hash


def test_reporte_otro_origen_rechazado(client):
    assert client.post("/api/reportar/bancoestado", json={"tipo": "login"},
                       headers={"Origin": "https://malo.example"}).status_code == 403
    assert client.post("/api/reportar/bancoestado", json={"tipo": "login"}).status_code == 403


def test_reporte_trampa_y_tipo_invalido(client):
    r = client.post("/api/reportar/bancoestado", json={"tipo": "login", "sitio_web": "spam"}, headers=ORIGIN)
    assert r.status_code == 200
    with session_scope() as s:
        assert s.query(Report).count() == 0
    assert client.post("/api/reportar/bancoestado", json={"tipo": "xx"}, headers=ORIGIN).status_code == 422


def test_reporte_limite_por_hora(client):
    slugs = ["whatsapp", "instagram", "facebook", "x", "tiktok", "discord", "reddit", "google", "gmail", "outlook", "zoom"]
    codes = [client.post(f"/api/reportar/{s}", json={"tipo": "otro"}, headers=ORIGIN).status_code for s in slugs]
    assert codes[:10] == [200] * 10 and codes[10] == 429


# ------------------------------------------------------------------ API interna
def test_sonda_requiere_firma(client):
    assert client.get("/api/interno/objetivos").status_code == 422
    assert client.get("/api/interno/objetivos", headers=sig("santiago", "otra-clave")).status_code == 401
    r = client.get("/api/interno/objetivos", headers=sig("santiago"))
    assert r.status_code == 200 and all(t["url"].startswith("https://") for t in r.json())


def test_sonda_envia_resultados(client):
    targets = client.get("/api/interno/objetivos", headers=sig("santiago")).json()
    payload = [{"service_id": t["id"], "kind": "ok", "status_code": 200, "latency_ms": 120, "cdn": "cloudflare"}
               for t in targets[:5]] + [{"service_id": 999999, "kind": "ok"}, {"service_id": targets[0]["id"], "kind": "raro"}]
    r = client.post("/api/interno/resultados", json=payload, headers=sig("santiago"))
    assert r.json()["guardados"] == 5
    with session_scope() as s:
        assert s.query(Check).count() == 5
        assert s.query(Region).one().name == "santiago"
        assert s.query(Dependency).filter(Dependency.kind == "cdn").count() == 5


# ------------------------------------------------------------------ sonda (sin red)
@pytest.mark.parametrize("ip", ["127.0.0.1", "10.0.0.1", "192.168.1.1", "169.254.169.254", "100.64.0.1", "::1",
                                "::ffff:10.0.0.1", "fc00::1"])
def test_ip_no_publica(ip):
    assert not is_public_ip(ip)


def test_resolver_bloquea_privadas():
    with pytest.raises(Blocked):
        resolve_public("127.0.0.1")


def test_clasificacion_http():
    assert _classify_status(200) == "ok" and _classify_status(301) == "ok"
    assert _classify_status(403) == "bloqueado" and _classify_status(429) == "bloqueado"
    assert _classify_status(404) == "http_4xx" and _classify_status(503) == "http_5xx"


def test_detectar_cdn():
    import httpx
    assert detect_cdn(httpx.Headers({"cf-ray": "x"})) == "cloudflare"
    assert detect_cdn(httpx.Headers({"x-served-by": "cache-scl123"})) == "fastly"
    assert detect_cdn(httpx.Headers({"server": "AkamaiGHost"})) == "akamai"
    assert detect_cdn(httpx.Headers({"server": "nginx"})) is None


# ------------------------------------------------------------------ páginas oficiales (sin red)
def test_parse_statuspage():
    d = {"status": {"indicator": "major", "description": "Major Outage"},
         "components": [{"name": "API", "status": "major_outage"}, {"name": "Web", "status": "operational"}],
         "incidents": [{"name": "API caída", "status": "investigating", "impact": "major", "shortlink": "https://x"}]}
    r = official.parse_statuspage(d, "https://status.x")
    assert r["indicator"] == "major" and "API" in r["description"] and r["incidents"][0]["titulo"] == "API caída"
    m = official.parse_statuspage({"status": {"indicator": "none"}, "scheduled_maintenances": [{"status": "in_progress"}]}, "")
    assert m["indicator"] == "maintenance"


def test_parse_gcp_aws_azure():
    assert official.parse_gcp([{"end": "2026-01-01"}])["indicator"] == "none"
    assert official.parse_gcp([{"severity": "high", "external_desc": "x"}])["indicator"] == "major"
    raw = json.dumps([{"summary": "Mayor latencia", "status": "1"}]).encode("utf-16")
    assert official.parse_aws(raw)["indicator"] == "minor"
    assert official.parse_aws("[]".encode("utf-16"))["indicator"] == "none"
    rss = "<rss><channel><item><title>Problema en Brazil South</title><link>https://a</link></item></channel></rss>"
    assert official.parse_azure(rss)["indicator"] == "minor"
    assert official.parse_azure("<rss><channel></channel></rss>")["indicator"] == "none"


def test_cadena_incompleta_se_reintenta_y_vencido_no(monkeypatch):
    """Un certificado sin intermedio responde (y lo anota); uno vencido sigue siendo falla."""
    import httpx
    from pulso import checker

    calls = []

    class FakeClient:
        def __init__(self, verify=True, **kw):
            self.verify = verify
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def request(self, method, url, **kw):
            calls.append(self.verify)
            if self.verify:
                raise httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED] unable to get local issuer certificate")
            return httpx.Response(200)

    monkeypatch.setattr(checker, "resolve_public", lambda host: ["93.184.216.34"])
    monkeypatch.setattr(checker.httpx, "Client", FakeClient)
    r = checker.check_url("https://sitio.gob.cl/")
    assert r.kind == "ok" and "cadena incompleta" in r.detail and calls == [True, False]

    class Expired(FakeClient):
        def request(self, method, url, **kw):
            raise httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED] certificate has expired")

    monkeypatch.setattr(checker.httpx, "Client", Expired)
    r = checker.check_url("https://sitio.gob.cl/")
    assert r.kind == "tls" and r.detail == "certificado vencido"


def test_bucle_de_redirecciones_no_es_caida(monkeypatch):
    import httpx
    from pulso import checker

    class Loop:
        def __init__(self, **kw): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def request(self, method, url, **kw):
            return httpx.Response(307, headers={"location": "/"})

    monkeypatch.setattr(checker, "resolve_public", lambda host: ["93.184.216.34"])
    monkeypatch.setattr(checker.httpx, "Client", Loop)
    r = checker.check_url("https://ejemplo.com/")
    assert r.kind == "bloqueado" and not r.failed


def test_redireccion_https_a_http_del_mismo_dominio_se_mejora(monkeypatch):
    """Como el navegador: https://x/tc -> http://x/tc/ se sigue por https."""
    import httpx
    from pulso import checker

    seen = []

    class Site:
        def __init__(self, **kw): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def request(self, method, url, **kw):
            seen.append(url)
            if url.endswith("/tc"):
                return httpx.Response(302, headers={"location": "http://tramitacion.tcchile.cl/tc/"})
            if url.endswith("/tc/"):
                return httpx.Response(302, headers={"location": "http://tramitacion.tcchile.cl/tc/views/login.html"})
            return httpx.Response(200)

    monkeypatch.setattr(checker, "resolve_public", lambda host: ["93.184.216.34"])
    monkeypatch.setattr(checker.httpx, "Client", Site)
    r = checker.check_url("https://tramitacion.tcchile.cl/tc")
    assert r.kind == "ok" and r.status_code == 200
    assert all(u.startswith("https://") for u in seen) and len(seen) == 3


def test_servicio_muestra_fuente_logo_y_actualizar(client):
    html = client.get("/s/github").text
    assert "Actualizar" in html and "data-actualizar" in html
    assert "Sitio revisado:" in html and 'href="https://github.com' in html
    assert "Página de estado oficial:" in html and "githubstatus.com" in html
    assert "wordmark__mark" in html and "/static/favicon.svg" in html
    assert "data-actualizado" in client.get("/").text


def test_api_buscar_tolera_errores(client):
    r = client.get("/api/buscar", params={"q": "githb"}).json()["resultados"]
    assert r and r[0]["slug"] == "github" and r[0]["aproximado"] is True
    assert client.get("/api/buscar", params={"q": "g"}).json()["resultados"] == []
    assert client.get("/api/buscar", params={"q": "github"}).json()["resultados"][0]["aproximado"] is False


def test_portada_busca_aproximado(client):
    html = client.get("/?q=githb").text
    assert "Quizás buscabas" in html and "/s/github" in html


def test_404_sugiere_parecidos(client):
    r = client.get("/s/githb")
    assert r.status_code == 404 and "Quizás buscabas" in r.text and "/s/github" in r.text


def test_portada_ahora_y_lista_en_servicios(client):
    html = client.get("/").text
    for texto in ("Fallando ahora", "Mi radar", "Explorar los", "Widgets para tu sitio", "Ver el directorio con filtros"):
        assert texto in html
    # La portada trae solo un índice por categoría; el directorio completo con filtros vive en /servicios.
    assert 'href="/servicios#cat-bancos"' in html and 'data-directorio-resto' not in html and "data-filtro-pais" not in html
    assert "Más reportados en la última hora" not in html  # sin reportes, esa sección no aparece
    lista = client.get("/servicios").text
    assert "Todos los servicios" in lista and "/s/github" in lista
    assert 'id="cat-bancos"' in lista and 'aria-label="Filtrar por país"' in lista and 'name="estado"' in lista and 'data-vista-previa="4"' in lista
    busqueda = client.get("/servicios?q=whatsapp").text
    assert "/s/whatsapp" in busqueda and "data-directorio-resto" not in busqueda


def test_busqueda_antigua_redirige_a_servicios(client):
    r = client.get("/?q=github", follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"] == "/servicios?q=github"


def test_directorio_combina_busqueda_y_estado_vigente(client):
    with session_scope() as db:
        for slug, momento in (("github", utcnow()), ("whatsapp", utcnow() - timedelta(days=1))):
            servicio = db.query(Service).filter_by(slug=slug).one()
            db.add(ServiceState(service_id=servicio.id, state="caido", updated_at=momento))

    caidos = client.get("/servicios", params={"estado": "caido"}).text
    assert 'data-slug="github"' in caidos and 'data-slug="whatsapp"' not in caidos
    assert 'value="caido" selected' in caidos

    coincidencia = client.get("/servicios", params={"q": "github", "estado": "caido"}).text
    assert 'data-slug="github"' in coincidencia and 'value="github"' in coincidencia
    sin_datos = client.get("/servicios", params={"q": "whatsapp", "estado": "desconocido"}).text
    assert 'row-desconocido" data-slug="whatsapp"' in sin_datos


def test_servicio_con_fijar_compartir_y_solo_a_mi(client):
    r = client.get("/s/github")
    for marca in ("data-fijar", "data-compartir", "data-solo", "¿Es solo a mí?", 'property="og:image"', "/og/github.png"):
        assert marca in r.text
    assert "connect-src 'self' https:" in r.headers["content-security-policy"]
    assert "connect-src 'self';" in client.get("/").headers["content-security-policy"]  # solo en servicios


def test_imagen_para_compartir(client):
    r = client.get("/og/github.png")
    assert r.status_code == 200 and r.headers["content-type"] == "image/png" and r.content[:4] == b"\x89PNG"
    assert client.get("/og/isdown.png").status_code == 200
    assert client.get("/og/no-existe.png").status_code == 404


def test_meta_refresh_se_sigue_y_la_falla_dice_el_destino(monkeypatch):
    """tcchile.cl responde 200 con una página de paso que manda a www1...: hay que medir el destino."""
    import contextlib

    import httpx
    from pulso import checker

    checker._sin_meta.clear()
    paso = b'<meta http-equiv="refresh" content="0; url =\n    https://www1.tribunal.example" />'

    class FakeClient:
        def __init__(self, **kw):
            pass
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def request(self, method, url, headers=None, **kw):
            if headers["Host"] == "www1.tribunal.example":
                raise httpx.ConnectTimeout("lento")
            return httpx.Response(200, headers={"content-type": "text/html"})
        @contextlib.contextmanager
        def stream(self, method, url, headers=None, **kw):
            yield httpx.Response(200, headers={"content-type": "text/html"}, content=paso)

    monkeypatch.setattr(checker, "resolve_public", lambda host: ["93.184.216.34"])
    monkeypatch.setattr(checker.httpx, "Client", FakeClient)
    r = checker.check_url("https://www.tc.example/")
    assert r.kind == "timeout" and r.final_host == "www1.tribunal.example"
    assert r.detail.endswith("en www1.tribunal.example")


def test_meta_refresh_parser():
    from pulso.checker import meta_refresh
    assert meta_refresh(b'<meta http-equiv="refresh" content="0; url = https://a.example" />') == "https://a.example"
    assert meta_refresh(b"<META CONTENT='3;URL=/inicio' HTTP-EQUIV='Refresh'>") == "/inicio"
    assert meta_refresh(b'<meta http-equiv="refresh" content="300">') is None  # recarga periódica, no redirección
    assert meta_refresh(b'<meta http-equiv="refresh" content="60; url=/otra">') is None  # demasiado lenta
    assert meta_refresh(b"<html><body>hola</body></html>") is None


def test_meta_refresh_en_noscript_se_ignora():
    from pulso.checker import meta_refresh
    assert meta_refresh(b'<noscript><meta http-equiv="refresh" content="0;URL=/?_fb_noscript=1" /></noscript>') is None
    assert meta_refresh(b'<head><noscript><meta http-equiv="refresh" content="0; url=/nojs">') is None  # sin cerrar
    assert meta_refresh(b'<meta http-equiv="refresh" content="0; url=/a?x=1&amp;y=2">') == "/a?x=1&y=2"


@pytest.mark.parametrize("cuerpo,esperado", [
    (b'<title>Website Temporarily Unavailable</title><img src="http://g-ecx.images-amazon.com/images/G/01/website/errors/503/generic.png">',
     "bloqueado"),
    (b"<html><title>503 Service Unavailable</title><hr>nginx</html>", "http_5xx"),
])
def test_pagina_anti_robots_no_es_caida(monkeypatch, cuerpo, esperado):
    """Prime Video responde 503 con la página de Amazon a robots y 200 a navegadores: no es una caída."""
    import contextlib

    import httpx
    from pulso import checker

    class FakeClient:
        def __init__(self, **kw):
            pass
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def request(self, method, url, **kw):
            return httpx.Response(405)
        @contextlib.contextmanager
        def stream(self, method, url, **kw):
            yield httpx.Response(503, headers={"content-type": "text/html"}, content=cuerpo)

    monkeypatch.setattr(checker, "resolve_public", lambda host: ["93.184.216.34"])
    monkeypatch.setattr(checker.httpx, "Client", FakeClient)
    r = checker.check_url("https://www.video.example/")
    assert r.kind == esperado and not (esperado == "bloqueado" and r.failed)


# ------------------------------------------------------------------ sondas vetadas por servicio
def test_la_red_de_casa_no_mide_ni_acepta_resultados_de_un_servicio_vetado(client, monkeypatch):
    from pulso.config import get_settings
    monkeypatch.setattr(get_settings(), "probe_exclude", {"santiago-hogar": ["fiscalia"]})
    with session_scope() as s:
        tc = s.query(Service).filter_by(slug="fiscalia").one().id
        otro = s.query(Service).filter_by(slug="bancoestado").one().id
    h = sig("santiago-hogar")
    ids = {x["id"] for x in client.get("/api/interno/objetivos", headers=h).json()}
    assert otro in ids and tc not in ids
    # Otra sonda sigue midiendo el Tribunal.
    assert tc in {x["id"] for x in client.get("/api/interno/objetivos", headers=sig("santiago")).json()}
    cuerpo = [{"service_id": tc, "kind": "ok", "status_code": 200}, {"service_id": otro, "kind": "ok", "status_code": 200}]
    assert client.post("/api/interno/resultados", json=cuerpo, headers=h).json()["guardados"] == 1
    with session_scope() as s:
        assert s.query(Check).filter_by(service_id=tc, region="santiago-hogar").count() == 0


def test_estado_ignora_a_la_sonda_vetada(client, monkeypatch):
    from pulso.config import get_settings
    from pulso import sondas
    monkeypatch.setattr(get_settings(), "probe_exclude", {"santiago-hogar": ["fiscalia"]})
    assert not sondas.mide("santiago-hogar", "fiscalia") and sondas.mide("santiago", "fiscalia")
    with session_scope() as s:
        tc = s.query(Service).filter_by(slug="fiscalia").one().id
        alcance = sondas.alcance_ids(s)
    assert tc not in alcance["santiago-hogar"] and len(alcance["santiago-hogar"]) > 100


def test_redireccion_solo_para_head_no_da_por_caido_al_sitio(monkeypatch):
    """Getnet manda los HEAD a una página «fuera de línea» (503) pero atiende bien los GET: manda el GET."""
    import contextlib

    import httpx
    from pulso import checker

    class Site:
        def __init__(self, **kw): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def request(self, method, url, **kw):
            if url.endswith("/fueradelinea/"):
                return httpx.Response(503)
            return httpx.Response(302, headers={"location": "https://www.getnet.cl/fueradelinea/"})
        @contextlib.contextmanager
        def stream(self, method, url, **kw):
            yield httpx.Response(503 if url.endswith("/fueradelinea/") else 200, content=b"<html>ok</html>")

    monkeypatch.setattr(checker, "resolve_public", lambda host: ["93.184.216.34"])
    monkeypatch.setattr(checker.httpx, "Client", Site)
    r = checker.check_url("https://www.getnet.cl/")
    assert r.kind == "ok" and r.status_code == 200


def test_servidor_que_corta_el_head_pero_atiende_el_get_no_esta_caido(monkeypatch):
    """Oficina Judicial Virtual: ante un HEAD cierra la conexión sin responder; el GET devuelve 200."""
    import contextlib

    import httpx
    from pulso import checker

    class Site:
        def __init__(self, **kw): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def request(self, method, url, **kw):
            raise httpx.RemoteProtocolError("Server disconnected without sending a response.")
        @contextlib.contextmanager
        def stream(self, method, url, **kw):
            yield httpx.Response(200, content=b"<html>ok</html>")

    monkeypatch.setattr(checker, "resolve_public", lambda host: ["93.184.216.34"])
    monkeypatch.setattr(checker.httpx, "Client", Site)
    r = checker.check_url("https://oficinajudicialvirtual.pjud.cl/")
    assert r.kind == "ok" and r.status_code == 200

    class Caido(Site):
        @contextlib.contextmanager
        def stream(self, method, url, **kw):
            raise httpx.RemoteProtocolError("Server disconnected without sending a response.")
            yield

    monkeypatch.setattr(checker.httpx, "Client", Caido)
    assert checker.check_url("https://oficinajudicialvirtual.pjud.cl/").kind == "otro"  # si el GET también falla, sigue siendo falla
