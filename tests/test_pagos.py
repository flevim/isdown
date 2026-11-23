"""Evidencia de pagos por función, alcance y vigencia, sin consultar la red en pruebas."""
from datetime import date, datetime, timedelta, timezone

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import select

from pulso import avisos_tempranos, pagos, scheduler, status
from pulso.db import session_scope, utcnow
from pulso.models import Check, OfficialStatus, PaymentNoticeObservation, PaymentStatus, Report, Service, ServiceState
from pulso.sources import official
from pulso.web.app import app


def aviso(id_, nombre, estado, *componentes, actualizado=None):
    actualizado = actualizado or utcnow() - timedelta(minutes=20)
    return {"id": id_, "name": nombre, "status": estado, "created_at": (actualizado - timedelta(minutes=19)).isoformat(),
            "components": [{"id": codigo, "name": etiqueta} for codigo, etiqueta in componentes],
            "incident_updates": [{"status": estado, "created_at": actualizado.isoformat(),
                                  "body": "Intermitencias en algunas transacciones."}]}


def resumen(slug, incidentes=(), mantenciones=()):
    return {"components": [{"id": id_, "status": "operational"} for id_ in pagos.PROVEEDORES[slug]["funciones"]],
            "incidents": list(incidentes), "scheduled_maintenances": list(mantenciones),
            "status": {"indicator": "major"}}


def test_webpay_separa_produccion_de_integracion():
    mantencion = aviso("pruebas", "Mantención de integración de Webpay Plus", "in_progress",
                       ("0xgl7qx7q2m2", "Webpay ambiente de integración"))
    produccion = aviso("ventas", "Rechazos asociados a BancoEstado Visa Débito", "identified",
                       ("5z2pcr6m2w3l", "Webpay Plus"))
    ahora = utcnow()
    componentes, activos = pagos.lectura("transbank", resumen("transbank", mantenciones=[mantencion]))
    fila = PaymentStatus(fetched_at=ahora, components=componentes, active=activos, recent=[])
    ficha = pagos.ficha("transbank", fila, ahora)
    assert ficha["tono"] == "operativo" and not ficha["alertas"]
    assert ficha["activos"][0]["alcance"] == "Ambiente de pruebas"
    assert ficha["funciones"][1]["estado"] == "Con aviso oficial activo"
    _, fila.active = pagos.lectura("transbank", resumen("transbank", [produccion], [mantencion]))
    ficha = pagos.ficha("transbank", fila, ahora)
    assert ficha["tono"] == "problemas"
    assert [a["id"] for a in ficha["alertas"]] == ["ventas"]
    assert ficha["alertas"][0]["funciones"] == ["Pagos en producción"]


def test_mercado_pago_filtra_venta_presencial_y_pais():
    point = aviso("point", "Point MLC", "identified", ("3rq6d6hbnvjx", "Point MLC"))
    brasil = aviso("brasil", "Checkout Pro - MLB", "identified", ("q2bdcvp61sm0", "Checkout Pro"))
    ambiguo = aviso("ambiguo", "Checkout Pro", "identified", ("q2bdcvp61sm0", "Checkout Pro"))
    local = aviso("local", "Online Payments MLC", "identified", ("5g2dwz78wnb2", "Online Payments MLC"))
    global_ = aviso("global", "ALL SITES - Webhooks", "identified", ("tdsv6blpx0fs", "Webhooks Payments"))
    excepto = aviso("excepto", "ALL SITES except Chile", "identified", ("q2bdcvp61sm0", "Checkout Pro"))
    ahora = utcnow()
    componentes, activos = pagos.lectura("mercado-pago", resumen("mercado-pago", [point, brasil, ambiguo, excepto]))
    fila = PaymentStatus(fetched_at=ahora, components=componentes, active=activos, recent=[])
    ficha = pagos.ficha("mercado-pago", fila, ahora)
    assert ficha["tono"] == "desconocido" and not ficha["alertas"]
    assert {a["id"] for a in ficha["activos"]} == {"ambiguo", "excepto"}
    _, fila.active = pagos.lectura("mercado-pago", resumen("mercado-pago", [local, global_]))
    assert {a["alcance"] for a in pagos.ficha("mercado-pago", fila, ahora)["alertas"]} == {
        "Chile", "Global · incluye a Chile"}


def test_khipu_muestra_confirmacion_y_aparta_avisos_de_alcance_impreciso():
    conciliacion = aviso("conciliacion", "Demora en las conciliaciones Banco Security Empresas", "investigating",
                         ("3zyz95fh5c97", "Conciliación de Pagos"), ("0jq7khdw2cmt", "Bancos"))
    sin_componente = aviso("sin-componente", "Intermitencia en los pagos por un banco", "investigating")
    extranjero = aviso("extranjero", "Demora en las conciliaciones Banco de Galicia y Buenos Aires", "investigating",
                       ("3zyz95fh5c97", "Conciliación de Pagos"), ("0jq7khdw2cmt", "Bancos"))
    componentes, activos = pagos.lectura("khipu", resumen("khipu", [conciliacion, sin_componente, extranjero]))
    ahora = utcnow()
    fila = PaymentStatus(fetched_at=ahora, components=componentes, active=activos, recent=[])
    ficha = pagos.ficha("khipu", fila, ahora)
    assert [a["funciones"] for a in ficha["alertas"]] == [["Conciliación de pagos", "Bancos"]]
    assert {a["id"] for a in ficha["activos"]} == {"conciliacion", "sin-componente"}
    assert {f["nombre"] for f in ficha["funciones"] if f["estado"] == "Con aviso oficial activo"} == {
        "Conciliación de pagos", "Bancos"}
    assert "Banco Security Empresas" in ficha["alertas"][0]["titulo"]
    vencida = pagos.ficha("khipu", fila, ahora + timedelta(minutes=9))
    assert not vencida["vigente"] and not vencida["activos"]
    assert vencida["resumen"] == "Fuente oficial desactualizada"


def test_khipu_conserva_avisos_viejos_fuera_del_titular_cuando_sus_componentes_operan():
    ahora = utcnow()
    antigua = ahora - timedelta(days=6)
    bice = aviso("bice", "Intermitencias BICE Empresas", "identified", ("0jq7khdw2cmt", "Bancos"), actualizado=antigua)
    conciliacion = aviso("security", "Demora en la conciliación de Banco Security Empresas", "investigating",
                         ("3zyz95fh5c97", "Conciliación de Pagos"), ("0jq7khdw2cmt", "Bancos"), actualizado=antigua)
    bice["updated_at"] = ahora.isoformat()  # el cambio de metadatos no es una novedad pública del aviso
    componentes, activos = pagos.lectura("khipu", resumen("khipu", [bice, conciliacion]))
    next(a for a in activos if a["id"] == "bice").pop("componentes")  # lectura guardada con la versión anterior

    with TestClient(app) as cliente:
        with session_scope() as s:
            servicio = s.scalar(select(Service).where(Service.slug == "khipu"))
            sid = servicio.id
            s.add(PaymentStatus(service_id=sid, fetched_at=ahora, components=componentes, active=activos, recent=[]))
        portada = cliente.get("/").text
        assert "Khipu informa problemas" not in portada
        ficha = cliente.get("/s/khipu").text
        assert "Avisos abiertos sin novedades recientes" in ficha and "Última novedad" in ficha
        assert 'id="aviso-bice"' in ficha and 'id="aviso-security"' in ficha
        assert "Avisos cerrados por el proveedor" not in ficha
        estado = cliente.get("/api/servicios/khipu").json()["pagos"]
        assert {a["id"] for a in estado["sin_novedades"]} == {"bice", "security"}
        assert len(estado["activos"]) == 2 and estado["recientes"] == []

        with session_scope() as s:
            s.get(PaymentStatus, sid).components = {**componentes, "3zyz95fh5c97": "partial_outage"}
        assert "Khipu informa problemas en conciliación de pagos" in cliente.get("/").text


def test_programador_y_ficha_preservan_evidencia_y_solo_muestran_cierres_explicitos(monkeypatch):
    venta = aviso("venta", "Rechazos parciales en producción", "monitoring", ("5z2pcr6m2w3l", "Webpay Plus"))
    cerrado = aviso("antiguo", "Aviso resuelto", "resolved", ("5z2pcr6m2w3l", "Webpay Plus"))
    payloads = {"summary": resumen("transbank", [venta]), "incidents": {"incidents": [cerrado]}}

    def fetch(base, documento):
        if base != pagos.PROVEEDORES["transbank"]["url"] or documento not in payloads:
            raise httpx.ConnectError("sin conexión")
        return payloads[documento]

    monkeypatch.setattr(official, "statuspage_json", fetch)
    with TestClient(app) as cliente:
        assert scheduler.task_payments() == {"leidas": 1, "errores": 2}
        with session_scope() as s:
            assert list(s.scalars(select(PaymentNoticeObservation.external_id))) == ["venta"]
            servicio = s.scalar(select(Service).where(Service.slug == "transbank"))
            s.add(Check(service_id=servicio.id, region="santiago", kind="ok", latency_ms=40))
        assert cliente.post("/api/reportar/transbank", headers={"Origin": "http://testserver"},
                            json={"tipo": "sin_confirmacion"}).status_code == 200
        portada = cliente.get("/pagos/chile").text
        assert "/s/transbank#aviso-venta" in portada and "Mercado Pago Chile" in portada
        assert "Webpay Plus informa problemas en pagos en producción" in cliente.get("/").text
        actual = cliente.get("/s/transbank").text
        assert "En observación" in actual and "La web respondió." in actual and "Aviso resuelto" in actual
        assert "El pago quedó sin confirmación" in actual and "Experiencias sin confirmar" in actual
        assert "/pagos/chile" in cliente.get("/sitemap.xml").text

        payloads.pop("summary")
        assert scheduler.task_payments()["leidas"] == 0
        assert [a["id"] for a in cliente.get("/api/servicios/transbank").json()["pagos"]["activos"]] == ["venta"]

        payloads["summary"] = resumen("transbank")
        payloads.pop("incidents")
        assert scheduler.task_payments()["leidas"] == 1
        oficial = cliente.get("/api/servicios/transbank").json()["pagos"]
        assert oficial["activos"] == [] and [a["id"] for a in oficial["recientes"]] == ["antiguo"]


def test_indicador_global_anterior_no_marca_mercado_pago_chile_como_caido():
    with session_scope() as s:
        servicio = Service(slug="mercado-pago", name="Mercado Pago", category="Pagos", url="https://www.mercadopago.cl/")
        s.add(servicio)
        s.flush()
        s.add(OfficialStatus(service_id=servicio.id, indicator="major"))
        status.run(s)
        assert s.get(ServiceState, servicio.id).state == "desconocido"


def test_ensayo_temprano_compara_cada_etapa_con_su_hora_normal_y_cuenta_conexiones():
    ahora = datetime(2026, 11, 20, 12, 30, tzinfo=timezone.utc)
    with session_scope() as db:
        servicio = Service(slug="transbank", name="Webpay", category="Pagos", url="https://www.transbank.cl/")
        db.add(servicio)
        db.flush()

        def reportar(etapa, huella, cuando, pais="CL"):
            db.add(Report(service_id=servicio.id, kind=etapa, ip_hash=huella, ts=cuando, country=pais))

        for dias in range(1, 29):
            fecha = ahora - timedelta(days=dias, minutes=1)
            for i in range(8):
                reportar("error_al_pagar", f"habitual-{dias}-{i}", fecha)
                reportar("sin_confirmacion", f"otra-hora-{dias}-{i}", fecha - timedelta(hours=1))
        for i in range(3):
            reportar("sin_confirmacion", f"actual-{i}", ahora - timedelta(minutes=1))
        for i in range(10):
            reportar("error_al_pagar", f"actual-{i}", ahora - timedelta(minutes=1))
            reportar("abrir_pasarela", "misma-conexion", ahora - timedelta(minutes=1, seconds=i))
            reportar("abrir_pasarela", f"otro-pais-{i}", ahora - timedelta(minutes=1), "AR")
        db.flush()
        datos = avisos_tempranos.ensayo(db, date(2026, 10, 23), ahora)
        etapas = {e["etapa"]: e for e in datos["etapas"]}
        assert datos["ventanas_de_referencia"] == 20
        assert etapas["sin_confirmacion"]["estado"] == "candidato"
        assert etapas["sin_confirmacion"]["umbral"] == 3
        assert etapas["error_al_pagar"]["mediana"] == 8
        assert etapas["error_al_pagar"]["estado"] == "dentro_de_lo_esperado"
        assert etapas["abrir_pasarela"]["conexiones_recientes"] == 1
        assert etapas["abrir_pasarela"]["estado"] == "dentro_de_lo_esperado"

        sin_base = avisos_tempranos.ensayo(db, date(2026, 11, 19), ahora)
        assert all(e["estado"] == "historial_insuficiente" for e in sin_base["etapas"])


def test_ensayo_no_suma_huellas_de_vecinos_de_medianoche_utc():
    ahora = datetime(2026, 11, 20, 0, 5, tzinfo=timezone.utc)
    with session_scope() as db:
        servicio = Service(slug="khipu", name="Khipu", category="Pagos", url="https://khipu.com/")
        db.add(servicio)
        db.flush()
        db.add_all([
            Report(service_id=servicio.id, kind="error_al_pagar", ip_hash="hash-dia-anterior", country="CL",
                   ts=ahora - timedelta(minutes=6)),
            Report(service_id=servicio.id, kind="error_al_pagar", ip_hash="hash-dia-nuevo", country="CL",
                   ts=ahora - timedelta(minutes=1)),
        ])
        db.flush()
        datos = avisos_tempranos.ensayo(db, date(2026, 10, 23), ahora)
        error = next(e for e in datos["etapas"] if e["etapa"] == "error_al_pagar")
        assert error["conexiones_recientes"] == 1
        assert error["estado"] == "dentro_de_lo_esperado"
