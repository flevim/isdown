"""Ingreso de conteos, diagnóstico privado y tiempos del piloto de Webpay Plus."""
from datetime import datetime, timedelta, timezone
from io import StringIO
from secrets import token_urlsafe

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from pulso import piloto_pagos as piloto
from pulso.avisos_tempranos import referencias_horarias
from pulso.config import get_settings
from pulso.db import aware, session_scope, utcnow
from pulso.models import PaymentNoticeObservation, PilotPaymentSignal, PilotPaymentWindow, PilotStore, Service
from pulso.web.admin import COOKIE, make_session
from pulso.web.app import app


def medicion(inicio, *, etapa="confirmar", errores=0, revision=1):
    return piloto.Medicion(inicio=inicio, etapa=etapa, ambiente="produccion", intentos=20,
                           errores_tecnicos=errores, rechazos=2, pendientes=1, revision=revision)


def test_ingreso_por_tienda_autenticado_idempotente_y_atomico():
    token = token_urlsafe(32)
    auth = {"Authorization": f"Bearer {token}"}
    inicio = piloto.fin_de_bloque(utcnow() - timedelta(hours=1))
    fila = medicion(inicio, errores=3).model_dump(mode="json")
    url = "/api/piloto/pagos/tienda-a"
    with TestClient(app) as c:
        with session_scope() as db:
            tienda = piloto.preparar_tienda("tienda-a", "woocommerce/webpay")
            tienda.token_hash = piloto.hash_credencial(token)
            db.add_all([tienda, piloto.preparar_tienda("tienda-b", "integracion-propia")])
        negada = c.post(url, json={"mediciones": [fila]})
        assert negada.status_code == 401 and negada.headers["cache-control"] == "no-store"
        assert c.post("/api/piloto/pagos/tienda-b", headers=auth, json={"mediciones": [fila]}).status_code == 401
        assert c.post(url, headers=auth, json={"mediciones": [{**fila, "orden": "dato-extra"}]}).status_code == 422
        assert c.post(url, headers=auth, json={"mediciones": [{**fila, "ambiente": "pruebas"}]}).status_code == 422
        assert c.post(url, headers=auth, json={"mediciones": [{**fila, "errores_tecnicos": 30}]}).status_code == 422
        assert c.post(url, headers=auth, json={"mediciones": [fila]}).json() == {"recibidas": 1, "guardadas": 1}
        assert c.post(url, headers=auth, json={"mediciones": [fila]}).json()["guardadas"] == 0
        corregida = {**fila, "revision": 2, "errores_tecnicos": 4}
        assert c.post(url, headers=auth, json={"mediciones": [corregida]}).json()["guardadas"] == 1
        assert c.post(url, headers=auth, json={"mediciones": [fila]}).json()["guardadas"] == 0
        otra = medicion(inicio - piloto.INTERVALO).model_dump(mode="json")
        conflicto = {**corregida, "errores_tecnicos": 6}
        assert c.post(url, headers=auth, json={"mediciones": [otra, conflicto]}).status_code == 422
        with session_scope() as db:
            assert db.scalar(select(func.count()).select_from(PilotPaymentWindow)) == 1
            assert db.scalar(select(PilotPaymentWindow)).technical_errors == 4


def test_csv_convierte_fecha_de_chile_y_rechaza_columnas_adicionales():
    encabezado = ",".join(piloto.COLUMNAS)
    fila = "2026-11-19T15:05:00-03:00,crear,produccion,38,4,2,1,1"
    registros = piloto.leer_csv(StringIO(encabezado + "\n" + fila + "\n"))
    assert registros[0].inicio == datetime(2026, 11, 19, 18, 5, tzinfo=timezone.utc)
    assert registros[0].errores_tecnicos == 4
    assert piloto.leer_csv(StringIO((encabezado + "\n" + fila + "\n").replace(",", ";"))) == registros
    with pytest.raises(ValueError, match="columnas"):
        piloto.leer_csv(StringIO(encabezado + ",pedido\n" + fila + ",id-no-permitido\n"))
    with pytest.raises(ValueError, match="Fila 2"):
        piloto.leer_csv(StringIO(encabezado + "\n" + fila.replace("-03:00", "") + "\n"))


def test_diagnostico_distingue_una_tienda_integracion_comun_y_senal_compartida():
    fin = datetime(2026, 11, 19, 15, 0, tzinfo=timezone.utc)
    ahora = fin + timedelta(minutes=2)
    ventanas = referencias_horarias(fin, fin - timedelta(days=29))[:8]

    def bloques(db, tienda, fecha, errores=0, revision=1):
        piloto.guardar(db, tienda, [medicion(fecha - piloto.INTERVALO * n, errores=errores, revision=revision)
                                    for n in (1, 2, 3)], ahora)

    with session_scope() as db:
        a = piloto.preparar_tienda("tienda-a", "woocommerce/webpay")
        b = piloto.preparar_tienda("tienda-b", "woocommerce/webpay")
        c = piloto.preparar_tienda("tienda-c", "integracion-propia")
        db.add_all([a, b, c])
        db.flush()
        for tienda in (a, b, c):
            for fecha in ventanas:
                bloques(db, tienda, fecha)
        bloques(db, a, fin, errores=4)
        bloques(db, b, fin)
        salida = piloto.diagnosticar(db, fin, ventanas[0])[1]
        assert salida["diagnostico"] == "Señal concentrada en una tienda"
        assert salida["tiendas"][0]["referencia"]["intentos"] == 60
        assert salida["tiendas"][0]["actual"]["rechazos"] == 6
        assert salida["tiendas"][2]["estado"] == "sin_datos"
        bloques(db, b, fin, errores=5, revision=2)
        assert piloto.diagnosticar(db, fin)[1]["diagnostico"] == "Varias tiendas con la misma integración"
        bloques(db, c, fin, errores=4)
        assert piloto.diagnosticar(db, fin)[1]["diagnostico"] == "Señal compartida entre integraciones distintas"
        assert piloto.registrar_senales(db, ahora) == 1
        assert piloto.registrar_senales(db, ahora + timedelta(minutes=1)) == 0
        assert aware(db.scalar(select(PilotPaymentSignal)).detected_at) == ahora


def test_primer_aviso_oficial_conserva_la_hora_de_primera_lectura():
    ahora = utcnow()
    with session_scope() as db:
        svc = Service(slug="transbank", name="Webpay", category="Pagos", url="https://www.transbank.cl/")
        db.add(svc)
        db.flush()
        aviso = {"id": "caso", "titulo": "Intermitencia en producción", "estado": "investigating", "relevante": True,
                 "mantencion": False, "url": "https://status.transbankdevelopers.cl/incidents/caso", "publicado": None}
        piloto.anotar_aviso(db, svc.id, aviso, ahora)
        publicado = ahora - timedelta(minutes=4)
        piloto.anotar_aviso(db, svc.id, {**aviso, "publicado": publicado.isoformat()}, ahora + timedelta(minutes=2))
        piloto.anotar_aviso(db, svc.id, {**aviso, "id": "pruebas", "relevante": False}, ahora)
        piloto.anotar_aviso(db, svc.id, {**aviso, "id": "historico", "estado": "resolved"}, ahora)
        fila = db.scalar(select(PaymentNoticeObservation))
        assert db.scalar(select(func.count()).select_from(PaymentNoticeObservation)) == 1
        assert aware(fila.first_seen_at) == ahora and aware(fila.published_at) == publicado


def test_panel_privado_no_expone_tiendas_en_fichas_publicas(monkeypatch):
    monkeypatch.setattr(get_settings(), "admin_password_hash", "habilitado")
    with TestClient(app) as c:
        with session_scope() as db:
            db.add(PilotStore(slug="tienda-dato-privado", integration="woocommerce/webpay"))
        url = "/admin/piloto-pagos"
        assert c.get(url, follow_redirects=False).status_code == 303
        token, _ = make_session()
        c.cookies.set(COOKIE, token, path="/admin")
        panel = c.get(url)
        assert panel.status_code == 200 and panel.headers["cache-control"] == "no-store"
        assert "tienda-dato-privado" in panel.text and "Bloques incompletos" in panel.text
        assert "tienda-dato-privado" not in c.get("/pagos/chile").text
        assert "tienda-dato-privado" not in c.get("/api/servicios/transbank").text
