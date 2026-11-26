"""Experiencia de la ficha y la portada: nombres públicos de sondas, estado «Volvió» y acción principal."""
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from pulso.db import session_scope, utcnow
from pulso.models import Aggregate5m, Check, Incident, Region, Service, ServiceState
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
    assert volvio(inc, "operativo", ahora) is None
    inc.ended_at = ahora - timedelta(minutes=2)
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
    assert "Recuperados en las últimas 2 horas" in portada and "data-hace" in portada


def test_ficha_muestra_el_timeout_del_destino_y_el_200_de_otra_red(client):
    sid = _estado("tribunal-constitucional", "problemas")
    now = utcnow()
    bucket = now.replace(minute=now.minute - now.minute % 5, second=0, microsecond=0) - timedelta(minutes=5)
    with session_scope() as db:
        db.add_all([
            Region(name="santiago", last_seen_at=now),
            Region(name="santiago-hogar", last_seen_at=now),
            Check(service_id=sid, region="santiago", ts=now, kind="ok", status_code=200, latency_ms=2844),
            Check(service_id=sid, region="santiago-hogar", ts=now, kind="timeout",
                  detail="sin respuesta en 10 s (conexión) en www1.tribunalconstitucional.cl"),
            Aggregate5m(service_id=sid, region="santiago-hogar", bucket=bucket, checks=3, fails=3),
        ])
    html = client.get("/s/tribunal-constitucional").text
    assert "Con problemas" in html
    assert "Tiempo de espera agotado al conectar (10 s) en www1.tribunalconstitucional.cl" in html
    assert "HTTP 200" in html and "2844 ms" in html
    assert "red residencial de Santiago" in html and "centro de datos de Santiago" in html
    assert "hubo un tramo con al menos la mitad de las mediciones fallidas" in html
    assert "Caída detectada a las" not in html and "Sin respuesta desde las" not in html


def test_ficha_indica_recuperacion_en_verificacion_mientras_el_incidente_sigue_abierto(client):
    sid = _estado("github", "operativo", since_min=2)
    now = utcnow()
    with session_scope() as db:
        db.add(Incident(service_id=sid, started_at=now - timedelta(minutes=30),
                        recovered_at=now - timedelta(minutes=2), peak_state="caido"))
    html = client.get("/s/github").text
    assert "Confirmando la recuperación" in html and "volvió a funcionar" not in html
    assert client.get("/api/estado?ficha=github").json()["confirmando"] is True
    with session_scope() as db:
        db.query(Incident).filter_by(service_id=sid).one().ended_at = now
    assert client.get("/api/estado?ficha=github").json()["confirmando"] is False


def test_red_prioriza_lo_que_falla(client):
    from pulso.web.red import EXTERIOR, INTERIOR, MAX_NODOS
    with session_scope() as db:
        otros = [s for (s,) in db.query(Service.slug).order_by(Service.slug)
                 if s not in INTERIOR and s not in EXTERIOR][:14]
    _estado(otros[0], "caido")
    html = client.get("/").text
    assert f'row-caido" data-slug="{otros[0]}" data-nodo' in html
    for slug in otros[1:]:
        _estado(slug, "problemas")
    html = client.get("/").text
    assert html.count("data-nodo") <= MAX_NODOS
    assert f'data-slug="{otros[0]}" data-nodo' in html  # el caído sigue primero
    assert "más en la lista de fallas" in html


def test_estado_de_la_ficha_no_es_gigante():
    css = open("pulso/web/static/ficha-observatorio.css", encoding="utf-8").read()
    regla = css.split(".ficha .ficha__veredicto .st {", 1)[1].split("}", 1)[0]
    assert "--text-statement" not in regla and "2.5rem" in regla


def test_ubicaciones_posibles_respetan_el_alcance(monkeypatch):
    from pulso import sondas
    from pulso.config import get_settings
    monkeypatch.setitem(get_settings().probe_scopes, "cloudflare", ["bancoestado"])
    assert sondas.mide("cloudflare", "bancoestado") and not sondas.mide("cloudflare", "whatsapp")
    assert sondas.mide("santiago", "whatsapp")  # sin alcance declarado: mide todo


def test_recuperados_ignora_microcortes(client):
    sid = _estado("github", "operativo", since_min=3)
    with session_scope() as db:
        db.add(Incident(service_id=sid, started_at=utcnow() - timedelta(minutes=4),
                        recovered_at=utcnow() - timedelta(minutes=3), peak_state="caido", timeline=[]))
    assert "Recuperados en las últimas 2 horas" not in client.get("/").text


def test_linea_de_tiempo_destaca_lo_mas_reciente(client):
    sid = _estado("github", "caido", since_min=12)
    ahora = utcnow()
    with session_scope() as db:
        db.add(Incident(service_id=sid, started_at=ahora - timedelta(minutes=12), peak_state="caido",
                        timeline=[{"ts": (ahora - timedelta(minutes=12)).isoformat(), "estado": "problemas", "texto": "Empezó."},
                                  {"ts": (ahora - timedelta(minutes=6)).isoformat(), "estado": "caido", "texto": "Confirmado."}]))
    html = client.get("/s/github").text
    assert html.count("timeline__item--actual") == 1 and "timeline__item--caido timeline__item--actual" in html
    assert "Lo más reciente." in html


def test_linea_de_tiempo_vieja_queda_igual(client):
    sid = _estado("github", "operativo", since_min=600)
    viejo = utcnow() - timedelta(hours=20)
    with session_scope() as db:
        db.add(Incident(service_id=sid, started_at=viejo, ended_at=viejo + timedelta(minutes=30), peak_state="caido",
                        recovered_at=viejo + timedelta(minutes=25),
                        timeline=[{"ts": viejo.isoformat(), "estado": "caido", "texto": "Empezó."}]))
    html = client.get("/s/github").text
    assert "timeline__item--actual" not in html and "Lo más reciente" not in html


def test_pagos_destaca_el_aviso_mas_reciente(client):
    from pulso.models import PaymentStatus
    from pulso.pagos import PROVEEDORES
    prov = PROVEEDORES["mercado-pago"]
    ahora = utcnow()

    def aviso(i, hace_min):
        t = (ahora - timedelta(minutes=hace_min)).isoformat()
        return {"id": f"a{i}", "titulo": f"Aviso {i}", "estado": "identified", "url": prov["url"], "desde": t,
                "actualizado": t, "relevante": True, "mantencion": False, "alcance": "Chile",
                "funciones": ["Avisos de confirmación de pago"], "componentes": ["tdsv6blpx0fs"],
                "novedades": [{"fecha": t, "estado": "En investigación", "texto": f"Texto {i}"}]}
    with session_scope() as db:
        svc = db.query(Service).filter_by(slug="mercado-pago").one()
        comps = {c: "operational" for c in prov["funciones"]}
        db.add(PaymentStatus(service_id=svc.id, fetched_at=ahora, components=comps,
                             active=[aviso(1, 20), aviso(2, 300)], recent=[]))
    html = client.get("/s/mercado-pago").text
    assert html.count("pago-aviso--actual") == 1 and 'pago-aviso--actual pago-aviso--problemas" id="aviso-a1"' in html
    portada_pagos = client.get("/pagos/chile").text
    assert portada_pagos.count("pago-alertas__actual--problemas") == 1


@pytest.mark.parametrize("estado,clase", [("degraded_performance", "pagos-portada--problemas"),
                                          ("major_outage", "pagos-portada--grave")])
def test_pagos_con_problemas_se_destacan(client, estado, clase):
    from pulso.models import PaymentStatus
    from pulso.pagos import PROVEEDORES
    prov = PROVEEDORES["transbank"]
    with session_scope() as db:
        svc = db.query(Service).filter_by(slug="transbank").one()
        comps = {c: "operational" for c in prov["funciones"]}
        comps[prov["principal"]] = estado
        db.add(PaymentStatus(service_id=svc.id, fetched_at=utcnow(), components=comps, active=[], recent=[]))
    portada = client.get("/").text
    assert clase in portada and "Problemas en pagos ahora" in portada
    tarjeta = "pago-proveedor--grave" if estado == "major_outage" else "pago-proveedor--problemas"
    assert tarjeta in client.get("/pagos/chile").text


def test_pagos_sin_problemas_quedan_igual(client):
    portada = client.get("/").text
    assert "pagos-portada--" not in portada and "Estado de pagos en Chile" in portada


def test_barra_superior_muestra_lo_importante(client):
    html = client.get("/").text
    for enlace in ('href="/pagos/chile"', 'href="/servicios"', 'href="/incidentes"', 'href="/widgets"'):
        assert enlace in html.split('aria-label="Principal"')[1].split("</nav>")[0]
    menu = html.split("data-mas")[1].split("</details>")[0]
    assert all(x in menu for x in ("/mi-radar", "/metodologia", "/desarrolladores", "/terminos"))


def test_barra_cuenta_caidos_y_problemas(client):
    from pulso import barra
    _estado("github", "caido")
    _estado("whatsapp", "problemas")
    r = barra.calcular()
    assert r["caidos"] == 1 and r["problemas"] == 1 and r["tono"] == "down"
    assert r["texto"] == "1 caído, 1 con problemas" and r["url"] == "/incidentes"
    assert barra.texto(0, 0) == "Todo funciona" and barra.texto(3, 0) == "3 caídos" and barra.texto(0, 4) == "4 con problemas"


def test_barra_ignora_estados_viejos(client):
    from pulso import barra
    with session_scope() as db:
        svc = db.query(Service).filter_by(slug="github").one()
        db.add(ServiceState(service_id=svc.id, state="caido", updated_at=utcnow() - timedelta(minutes=30)))
    assert barra.calcular() is None  # sin estados recientes no se afirma nada


def test_recuadro_fallando_toma_el_color_de_lo_que_pasa(client):
    assert "ahora--caido" not in client.get("/").text and "ahora--problemas" not in client.get("/").text
    _estado("whatsapp", "problemas")
    assert "ahora--problemas" in client.get("/").text and "ahora--caido" not in client.get("/").text
    _estado("github", "caido")
    html = client.get("/").text
    assert 'class="ahora ahora--fallas ahora--caido"' in html and "data-fallando" in html


def test_barra_muestra_lo_mas_grave_y_el_detalle_en_el_titulo(client, monkeypatch):
    from pulso import barra
    from pulso.web.app import templates
    monkeypatch.setitem(templates.env.globals, "estado_datos", lambda: None)  # datos al día: el indicador se muestra
    assert barra.partes(3, 4) == ("3 caídos", ", 4 con problemas") and barra.partes(0, 4) == ("4 con problemas", "")
    _estado("github", "caido")
    _estado("whatsapp", "problemas")
    html = client.get("/s/github").text
    assert 'data-barra-texto>1 caído<' in html and 'title="1 caído, 1 con problemas"' in html


def _paises_en(html: str) -> set[str]:
    import re
    return set(re.findall(r'data-pais="(\w+)"', html))


def test_filtro_de_pais_incluye_globales_salvo_que_se_pida_lo_contrario(client):
    assert _paises_en(client.get("/servicios?pais=CL").text) == {"CL", "global"}
    assert _paises_en(client.get("/servicios?pais=CL&globales=0").text) == {"CL"}
    assert _paises_en(client.get("/servicios?pais=global").text) == {"global"}
    assert {"CL", "MX", "global"} <= _paises_en(client.get("/servicios").text)
    assert _paises_en(client.get("/servicios?pais=XX").text) >= {"CL", "MX"}  # país inválido: se ignora


def test_filtro_de_pais_muestra_conteos_y_conserva_la_busqueda(client):
    html = client.get("/servicios?pais=CL&estado=operativo&q=ban").text
    nav = html.split('aria-label="Filtrar por país"')[1].split("</nav>")[0]
    assert 'aria-current="true">Chile' in nav and "paises__n" in nav
    assert "q=ban" in nav and "estado=operativo" in nav
    assert "Incluye servicios globales" in nav and "globales=0" in nav
    sin_pais = client.get("/servicios").text.split('aria-label="Filtrar por país"')[1].split("</nav>")[0]
    assert "servicios globales" not in sin_pais  # sin país elegido no hay nada que incluir o excluir


def test_ine_de_mexico_y_de_chile_son_servicios_distintos(client):
    with session_scope() as db:
        nombres = dict(db.query(Service.slug, Service.name).filter(Service.slug.in_(["ine", "ine-chile"])))
        pais = dict(db.query(Service.slug, Service.country).filter(Service.slug.in_(["ine", "ine-chile"])))
    assert nombres == {"ine": "INE México", "ine-chile": "INE Chile"} and pais == {"ine": "MX", "ine-chile": "CL"}


def test_barra_sin_fallas_no_promete_incidentes(client, monkeypatch):
    from pulso.web.app import templates
    monkeypatch.setitem(templates.env.globals, "estado_datos", lambda: None)
    _estado("github", "operativo")
    html = client.get("/s/github").text
    assert 'aria-label="Todo funciona"' in html and "Ver incidentes" not in html.split("data-barra")[1].split(">")[0]


def test_portada_ahora_mira_solo_chile_y_global_salvo_que_se_pida_todo(client):
    from pulso.web.app import ALCANCE_CHILE
    with session_scope() as db:
        mundo = db.query(Service).filter(Service.active.is_(True)).count()
        propios = db.query(Service).filter(Service.active.is_(True), Service.country.in_(ALCANCE_CHILE)).count()
    assert propios < mundo
    chile = client.get("/").text
    assert f"{propios} servicios" in chile and 'data-alcance="chile"' in chile
    assert 'aria-label="Alcance de la portada"' in chile and "Chile y global" in chile
    todos = client.get("/?alcance=todos").text
    assert f"{mundo} servicios" in todos and 'data-alcance="chile"' not in todos


def test_titular_de_caido_cuenta_el_tiempo_en_vivo(client):
    _estado("github", "caido", since_min=17)
    html = client.get("/s/github").text
    h1 = html.split('<h1 class="headline">')[1].split("</h1>")[0]
    assert "está caído desde <time" in h1 and "data-hace" in h1


def test_barra_mira_solo_chile_y_global_como_la_portada(client):
    from pulso import barra
    with session_scope() as db:
        otro = db.query(Service).filter(Service.country == "AR").first().slug
    _estado(otro, "problemas")
    _estado("whatsapp", "problemas")  # global
    assert barra.calcular()["problemas"] == 1  # el de Argentina no cuenta
