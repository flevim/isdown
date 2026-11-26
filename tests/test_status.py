"""Motor de estado: consenso entre regiones, bloqueos, reportes, página oficial, incidentes y causa común."""
from datetime import timedelta

from pulso import status
from pulso.db import session_scope, utcnow
from pulso.models import Aggregate5m, Check, Dependency, Incident, OfficialStatus, Region, Report, Service, ServiceState


def mk_service(s, slug="banco", provider_key=None, name=None):
    svc = Service(slug=slug, name=name or slug.title(), category="Bancos", url=f"https://{slug}.example/",
                  provider_key=provider_key)
    s.add(svc)
    s.flush()
    return svc


def regions(s, *names):
    for n in names:
        s.add(Region(name=n, last_seen_at=utcnow()))


def checks(s, svc, region, kinds, now=None):
    now = now or utcnow()
    for i, k in enumerate(kinds):  # el primero es el más reciente
        s.add(Check(service_id=svc.id, region=region, ts=now - timedelta(seconds=60 * i + 5), kind=k,
                    status_code=200 if k == "ok" else (503 if k == "http_5xx" else None), latency_ms=300,
                    detail="HTTP 200" if k == "ok" else k))


def seen_ok(s, *svcs):
    """Historial: el servicio respondió bien hace 2 h (requisito para anunciar una caída)."""
    for svc in svcs:
        s.add(Check(service_id=svc.id, region="santiago", ts=utcnow() - timedelta(hours=2), kind="ok",
                    status_code=200, latency_ms=300))


def state_of(s, svc):
    return s.get(ServiceState, svc.id)


def test_operativo_con_tres_regiones():
    with session_scope() as s:
        svc = mk_service(s)
        regions(s, "santiago", "saopaulo", "virginia")
        for r in ("santiago", "saopaulo", "virginia"):
            checks(s, svc, r, ["ok", "ok", "ok"])
        status.run(s)
        assert state_of(s, svc).state == "operativo"


def test_una_region_falla_sola_se_muestra_sin_abrir_incidente():
    with session_scope() as s:
        svc = mk_service(s)
        regions(s, "santiago", "saopaulo")
        checks(s, svc, "santiago", ["timeout", "timeout", "ok"])
        checks(s, svc, "saopaulo", ["ok", "ok", "ok"])
        status.run(s)
        st = state_of(s, svc)
        assert st.state == "problemas"
        assert any("El sitio responde desde otra red" in r for r in st.reasons)
        assert s.query(Incident).count() == 0


def test_dos_regiones_fallan_es_caido_y_abre_incidente():
    with session_scope() as s:
        svc = mk_service(s)
        regions(s, "santiago", "saopaulo", "virginia")
        checks(s, svc, "santiago", ["timeout", "timeout", "ok"])  # el "ok" previo prueba que funcionaba
        checks(s, svc, "saopaulo", ["http_5xx", "http_5xx", "http_5xx"])
        checks(s, svc, "virginia", ["ok", "ok", "ok"])
        status.run(s)
        assert state_of(s, svc).state == "caido"
        inc = s.query(Incident).one()
        assert inc.ended_at is None and inc.peak_state == "caido"


def test_una_falla_aislada_no_cuenta():
    with session_scope() as s:
        svc = mk_service(s)
        regions(s, "santiago", "saopaulo")
        checks(s, svc, "santiago", ["timeout", "ok", "ok"])
        checks(s, svc, "saopaulo", ["ok", "ok", "ok"])
        status.run(s)
        assert state_of(s, svc).state == "operativo"


def test_bloqueado_no_es_caida():
    with session_scope() as s:
        svc = mk_service(s)
        regions(s, "santiago", "saopaulo")
        checks(s, svc, "santiago", ["bloqueado"] * 3)
        checks(s, svc, "saopaulo", ["bloqueado"] * 3)
        status.run(s)
        st = state_of(s, svc)
        assert st.state == "operativo" and "monitoreo restringido" in st.reasons[0]  # alcanzable, contenido sin verificar
        assert st.regions["santiago"]["estado"] == "restringido" and st.regions["santiago"]["evidencia"] == "ACCESS_RESTRICTED"


def test_sitio_que_siempre_falla_es_no_verificable():
    with session_scope() as s:
        svc = mk_service(s)
        regions(s, "santiago", "saopaulo")
        now = utcnow()
        for h in range(72):  # 6 h de agregados con 100 % de fallas
            s.add(Aggregate5m(service_id=svc.id, region="santiago", bucket=now - timedelta(minutes=5 * (h + 1)),
                              checks=5, fails=5))
        checks(s, svc, "santiago", ["http_5xx"] * 3)
        checks(s, svc, "saopaulo", ["http_5xx"] * 3)
        status.run(s)
        st = state_of(s, svc)
        assert st.state == "desconocido" and "no podemos verificarlo" in st.reasons[0]
        assert s.query(Incident).count() == 0


def test_pico_de_reportes():
    with session_scope() as s:
        svc = mk_service(s)
        regions(s, "santiago")
        checks(s, svc, "santiago", ["ok"] * 3)
        for i in range(8):
            s.add(Report(service_id=svc.id, kind="login", ip_hash=f"h{i}", ts=utcnow() - timedelta(minutes=2)))
        status.run(s)
        st = state_of(s, svc)
        assert st.state == "problemas" and st.reports_recent == 8
        assert any("personas reportaron" in r for r in st.reasons)


def test_pocos_reportes_no_alteran():
    with session_scope() as s:
        svc = mk_service(s)
        regions(s, "santiago")
        checks(s, svc, "santiago", ["ok"] * 3)
        for i in range(2):
            s.add(Report(service_id=svc.id, kind="login", ip_hash=f"h{i}"))
        status.run(s)
        assert state_of(s, svc).state == "operativo"


def test_oficial_mayor_es_caido_y_menor_solo_informa():
    with session_scope() as s:
        a, b = mk_service(s, "a"), mk_service(s, "b")
        regions(s, "santiago")
        checks(s, a, "santiago", ["ok"] * 3)
        checks(s, b, "santiago", ["ok"] * 3)
        s.add(OfficialStatus(service_id=a.id, indicator="major", description="API caída", fetched_at=utcnow()))
        s.add(OfficialStatus(service_id=b.id, indicator="minor", description="Una ciudad con problemas", fetched_at=utcnow()))
        status.run(s)
        assert state_of(s, a).state == "caido"
        sb = state_of(s, b)
        assert sb.state == "operativo" and any("problemas parciales" in r for r in sb.reasons)


def test_lento():
    with session_scope() as s:
        svc = mk_service(s)
        regions(s, "santiago")
        now = utcnow()
        for i in range(20):
            s.add(Aggregate5m(service_id=svc.id, region="santiago", bucket=now - timedelta(minutes=5 * (i + 1)),
                              checks=5, fails=0, latency_ms=400))
        for i in range(3):
            s.add(Check(service_id=svc.id, region="santiago", ts=now - timedelta(seconds=60 * i + 5), kind="ok",
                        status_code=200, latency_ms=9000))
        status.run(s)
        assert state_of(s, svc).state == "degradado"


def test_sin_regiones_es_desconocido():
    with session_scope() as s:
        svc = mk_service(s)
        status.run(s)
        assert state_of(s, svc).state == "desconocido"


def test_incidente_se_cierra_tras_minutos_sano():
    with session_scope() as s:
        svc = mk_service(s)
        seen_ok(s, svc)
        regions(s, "santiago", "saopaulo")
        checks(s, svc, "santiago", ["timeout"] * 3)
        checks(s, svc, "saopaulo", ["timeout"] * 3)
        t0 = utcnow()
        status.run(s, t0)
        assert s.query(Incident).one().ended_at is None
        s.query(Check).delete()
        for r in ("santiago", "saopaulo"):
            checks(s, svc, r, ["ok"] * 3, now=t0 + timedelta(minutes=1))
        status.run(s, t0 + timedelta(minutes=1, seconds=10))
        assert s.query(Incident).one().ended_at is None  # aún no pasan 5 min
        for minuto in range(2, 8):
            momento = t0 + timedelta(minutes=minuto, seconds=10)
            for r in s.query(Region):
                r.last_seen_at = momento
                checks(s, svc, r.name, ["ok"], now=momento)
            status.run(s, momento)
        inc = s.query(Incident).one()
        assert inc.ended_at is not None and inc.timeline[-1]["estado"] == "operativo"
        # Línea de tiempo en palabras simples: empezó, se confirmó, volvió a responder y se cerró.
        tipos = [e.get("tipo") for e in inc.timeline]
        assert tipos[0] == "inicio" and "confirmado" in tipos and "recupera" in tipos and tipos[-1] == "cierre"
        assert tipos.count("confirmado") == 1


def test_causa_comun_por_proveedor():
    with session_scope() as s:
        regions(s, "santiago", "saopaulo")
        cf = mk_service(s, "cloudflare", provider_key="cloudflare", name="Cloudflare")
        checks(s, cf, "santiago", ["ok"] * 3)
        checks(s, cf, "saopaulo", ["ok"] * 3)
        caidos = []
        for i in range(4):
            svc = mk_service(s, f"sitio{i}")
            seen_ok(s, svc)
            s.add(Dependency(service_id=svc.id, kind="cdn", provider_key="cloudflare"))
            kinds = ["http_5xx"] * 3 if i < 3 else ["ok"] * 3
            checks(s, svc, "santiago", kinds)
            checks(s, svc, "saopaulo", kinds)
            caidos.append(svc)
        status.run(s)
        for svc in caidos[:3]:
            st = state_of(s, svc)
            assert st.state == "caido" and st.cause_provider == "cloudflare"
            assert any("Cloudflare" in r for r in st.reasons)
        assert state_of(s, caidos[3]).cause_provider is None


def test_un_solo_afectado_no_culpa_al_proveedor():
    with session_scope() as s:
        regions(s, "santiago", "saopaulo")
        cf = mk_service(s, "cloudflare", provider_key="cloudflare")
        checks(s, cf, "santiago", ["ok"] * 3)
        checks(s, cf, "saopaulo", ["ok"] * 3)
        svcs = [mk_service(s, f"sitio{i}") for i in range(5)]
        for i, svc in enumerate(svcs):
            s.add(Dependency(service_id=svc.id, kind="cdn", provider_key="cloudflare"))
            kinds = ["http_5xx"] * 3 if i == 0 else ["ok"] * 3
            checks(s, svc, "santiago", kinds)
            checks(s, svc, "saopaulo", kinds)
        status.run(s)
        assert state_of(s, svcs[0]).cause_provider is None


def test_proveedor_caido_oficialmente_es_causa():
    with session_scope() as s:
        regions(s, "santiago", "saopaulo")
        aws = mk_service(s, "aws", provider_key="aws")
        checks(s, aws, "santiago", ["ok"] * 3)
        checks(s, aws, "saopaulo", ["ok"] * 3)
        s.add(OfficialStatus(service_id=aws.id, indicator="major", fetched_at=utcnow()))
        svc = mk_service(s, "tienda")
        seen_ok(s, svc)
        s.add(Dependency(service_id=svc.id, kind="hosting", provider_key="aws"))
        checks(s, svc, "santiago", ["timeout"] * 3)
        checks(s, svc, "saopaulo", ["timeout"] * 3)
        status.run(s)
        assert state_of(s, svc).cause_provider == "aws"


def test_nunca_visto_funcionando_no_se_anuncia_caido():
    with session_scope() as s:
        svc = mk_service(s)
        regions(s, "santiago", "saopaulo")
        checks(s, svc, "santiago", ["http_5xx"] * 3)
        checks(s, svc, "saopaulo", ["http_5xx"] * 3)
        status.run(s)
        st = state_of(s, svc)
        assert st.state == "desconocido" and "protección contra robots" in st.reasons[0]
        assert s.query(Incident).count() == 0


def test_nunca_visto_pero_con_reportes_si_alerta():
    with session_scope() as s:
        svc = mk_service(s)
        regions(s, "santiago", "saopaulo")
        checks(s, svc, "santiago", ["http_5xx"] * 3)
        checks(s, svc, "saopaulo", ["http_5xx"] * 3)
        for i in range(8):
            s.add(Report(service_id=svc.id, kind="no_carga", ip_hash=f"h{i}"))
        status.run(s)
        assert state_of(s, svc).state == "caido"


def test_una_region_falla_y_hay_reportes_si_es_problemas():
    with session_scope() as s:
        svc = mk_service(s)
        regions(s, "santiago", "saopaulo", "virginia")
        checks(s, svc, "santiago", ["timeout", "timeout", "ok"])
        checks(s, svc, "saopaulo", ["ok"] * 3)
        checks(s, svc, "virginia", ["ok"] * 3)
        for i in range(8):
            s.add(Report(service_id=svc.id, kind="no_carga", ip_hash=f"h{i}"))
        status.run(s)
        assert state_of(s, svc).state == "problemas"


def test_dos_de_cinco_regiones_es_problemas():
    with session_scope() as s:
        svc = mk_service(s)
        names = ["a", "b", "c", "d", "e"]
        regions(s, *names)
        for n in names:
            checks(s, svc, n, ["timeout"] * 3 if n in ("a", "b") else ["ok"] * 3)
        status.run(s)
        assert state_of(s, svc).state == "problemas"


def test_una_sola_ubicacion_lenta_no_es_lento():
    with session_scope() as s:
        svc = mk_service(s)
        regions(s, "santiago", "casa")
        now = utcnow()
        for reg in ("santiago", "casa"):
            for i in range(20):
                s.add(Aggregate5m(service_id=svc.id, region=reg, bucket=now - timedelta(minutes=5 * (i + 1)),
                                  checks=5, fails=0, latency_ms=400))
        for i in range(3):
            s.add(Check(service_id=svc.id, region="santiago", ts=now - timedelta(seconds=60 * i + 5), kind="ok",
                        status_code=200, latency_ms=9000))
            s.add(Check(service_id=svc.id, region="casa", ts=now - timedelta(seconds=60 * i + 5), kind="ok",
                        status_code=200, latency_ms=420))
        status.run(s)
        assert state_of(s, svc).state == "operativo"


def test_vuelve_a_funcionar_con_la_primera_respuesta_buena():
    """Las fallas viejas no retienen el «caído» una vez que las ubicaciones ya responden."""
    with session_scope() as s:
        svc = mk_service(s)
        regions(s, "santiago", "saopaulo")
        seen_ok(s, svc)
        checks(s, svc, "santiago", ["timeout", "timeout", "timeout"])
        checks(s, svc, "saopaulo", ["timeout", "timeout", "timeout"])
        status.run(s)
        assert state_of(s, svc).state == "caido"
        s.query(Check).filter(Check.service_id == svc.id, Check.region.in_(["santiago", "saopaulo"])).delete()
        checks(s, svc, "santiago", ["ok", "timeout", "timeout"])
        checks(s, svc, "saopaulo", ["ok", "timeout", "timeout"])
        status.run(s)
        assert state_of(s, svc).state == "operativo"
