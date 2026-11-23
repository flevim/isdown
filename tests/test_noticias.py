"""Cobertura externa con filtros conservadores y sin cambios al estado del motor."""
from datetime import timedelta
from email.utils import format_datetime
from xml.sax.saxutils import escape

from fastapi.testclient import TestClient
from sqlalchemy import select

from pulso import scheduler
from pulso.db import session_scope, utcnow
from pulso.models import SchedulerRun, Service, ServiceState
from pulso.sources import noticias
from pulso.web.app import app


def rss(articulos):
    elementos = []
    for titulo, url, fecha, bajada in articulos:
        elementos.append(f"<item><title>{escape(titulo)}</title><link>{escape(url)}</link>"
                         f"<pubDate>{format_datetime(fecha)}</pubDate><description>{escape(bajada)}</description></item>")
    return ("<rss><channel>" + "".join(elementos) + "</channel></rss>").encode()


def test_rss_rechaza_recuperaciones_guias_menciones_viejas_y_alcance_incorrecto():
    ahora = utcnow()
    base = "https://www.latercera.com/pulso/noticia/"
    titulos = [
        ("Caída de Webpay causa errores al pagar", "webpay"),
        ("Webpay normaliza el servicio tras una caída", "resuelto"),
        ("¿Cómo saber si Webpay está caído?", "guia"),
        ("Transbank desmiente caída de Webpay", "desmentido"),
        ("Webpay tendrá mantención programada", "pruebas"),
        ("Falla en terminales presenciales de Mercado Pago en Chile", "point"),
        ("Caída de Mercado Pago en Chile: se investigan fallas", "ambiguo"),
        ("Falla de Checkout de Mercado Pago en Argentina", "argentina"),
        ("Falla de Checkout de Mercado Pago en Chile", "chile"),
        ("WhatsApp no funciona: usuarios reportan fallas", "whatsapp"),
        ("Caída de las acciones de Khipu en Chile", "bolsa"),
    ]
    articulos = [(titulo, base + codigo + "/?utm=x", ahora - timedelta(minutes=15), "") for titulo, codigo in titulos]
    articulos += [("Caída de Webpay", base + "historia", ahora - timedelta(days=1), ""),
                  ("Caída de Webpay", "https://otro-sitio.example/noticia", ahora, ""),
                  ("Caída de Webpay", base + "futuro", ahora + timedelta(minutes=10), "")]
    filas = noticias.leer_rss("latercera", rss(articulos), ahora)
    assert [fila["servicios"] for fila in filas] == [["transbank"], ["mercado-pago"], ["whatsapp"]]
    assert filas[0]["url"] == base + "webpay/"


def test_transbank_requiere_mencion_explicita_de_webpay_en_titulo_o_bajada():
    ahora = utcnow()
    articulos = [("Transbank informa fallas de pagos", "https://www.df.cl/noticias/a", ahora,
                  "Los usuarios informaron intermitencias con Webpay durante compras en línea."),
                 ("Caída de Transbank", "https://www.df.cl/noticias/b", ahora,
                  "La falla ocurrió en terminales POS. Webpay funciona con normalidad.")]
    filas = noticias.leer_rss("diario-financiero", rss(articulos), ahora)
    assert [fila["url"] for fila in filas] == ["https://www.df.cl/noticias/a"]


def test_fuente_fallida_conserva_la_ultima_lectura_solo_mientras_siga_fresca(monkeypatch):
    ahora = utcnow()
    monkeypatch.setattr(noticias, "_leer_fuente", lambda origen, fecha: (origen, None))
    previa = {"latercera": {"leido": (ahora - timedelta(minutes=5)).isoformat(), "notas": []}}
    assert noticias.consultar(previa, ahora)[0] == previa
    assert noticias.consultar(previa, ahora + noticias.MAX_SILENCIO)[0] == {}


def test_cobertura_del_programador_se_muestra_sin_alterar_estado(monkeypatch):
    ahora = utcnow()
    publicacion = {"titulo": "Reportan intermitencias en Webpay", "medio": "Cooperativa",
                   "url": "https://www.cooperativa.cl/noticias/demo", "servicios": ["transbank"],
                   "publicado": (ahora - timedelta(minutes=2)).isoformat()}
    consulta = {"cooperativa": {"leido": ahora.isoformat(), "notas": [publicacion]}}
    monkeypatch.setattr(noticias, "consultar", lambda previas, fecha: (consulta, {"leidas": 1}))
    with TestClient(app) as cliente:
        with session_scope() as db:
            servicio = db.scalar(select(Service).where(Service.slug == "transbank"))
            db.add(ServiceState(service_id=servicio.id, state="operativo"))
        assert scheduler.task_news() == {"leidas": 1}
        ficha = cliente.get("/s/transbank").text
        assert "Cobertura de prensa reciente" in ficha and "Reportan intermitencias en Webpay" in ficha
        assert "/s/transbank#cobertura-externa" in cliente.get("/pagos/chile").text
        datos = cliente.get("/api/servicios/transbank").json()
        assert datos["estado"] == "operativo" and datos["pagos"]["activos"] == []
        assert datos["cobertura_externa"][0]["medio"] == "Cooperativa"
        with session_scope() as db:
            db.get(SchedulerRun, noticias.REGISTRO).last_result = {
                "cooperativa": {"leido": (ahora - timedelta(hours=1)).isoformat(), "notas": [publicacion]}}
        assert not cliente.get("/api/servicios/transbank").json()["cobertura_externa"]
