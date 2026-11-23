"""Comandos de administración.

    python -m pulso.cli hash-clave        # genera PULSO_ADMIN_PASSWORD_HASH (pide la contraseña)
    python -m pulso.cli cargar-catalogo   # aplica los archivos TOML del catálogo a la base
    python -m pulso.cli ensayar-avisos-pagos --desde AAAA-MM-DD  # mide señales sin publicar avisos
    python -m pulso.cli piloto-pagos --help  # tiendas, importación CSV y envío de conteos
    python -m pulso.cli sondas-alcance cloudflare  # revisa que los slugs del alcance existan
    python -m pulso.cli telegram-ensayo --confirmo-chat-de-prueba  # apertura y cierre reales, solo base local
"""
from __future__ import annotations

import argparse
import csv
import getpass
import json
import os
import secrets
import sys
from datetime import date
from pathlib import Path


def configurar_piloto(parser: argparse.ArgumentParser) -> None:
    sub = parser.add_subparsers(dest="accion", required=True)
    registrar = sub.add_parser("registrar", help="Registra un alias voluntario de tienda de Webpay Plus")
    registrar.add_argument("tienda")
    registrar.add_argument("--integracion", required=True)
    importar = sub.add_parser("importar", help="Importa un CSV de conteos en el servidor de isdown")
    importar.add_argument("tienda")
    importar.add_argument("archivo", type=Path)
    token = sub.add_parser("token", help="Emite, rota o revoca la credencial de envío de una tienda")
    token.add_argument("tienda")
    opcion = token.add_mutually_exclusive_group(required=True)
    opcion.add_argument("--archivo", type=Path)
    opcion.add_argument("--revocar", action="store_true")
    enviar = sub.add_parser("enviar", help="Envía un CSV desde una tienda registrada")
    enviar.add_argument("tienda")
    enviar.add_argument("archivo", type=Path)
    enviar.add_argument("--url", required=True, help="URL base HTTPS del sitio isdown")
    enviar.add_argument("--token-archivo", required=True, type=Path)


def ejecutar_piloto(a: argparse.Namespace) -> dict:
    from sqlalchemy.exc import IntegrityError

    from . import piloto_pagos as piloto
    from .db import create_all, session_scope
    from .models import PilotStore

    if not piloto.ID_TIENDA.fullmatch(a.tienda):
        raise ValueError("Usa el identificador registrado de la tienda")
    if a.accion in {"importar", "enviar"}:
        with a.archivo.open(encoding="utf-8-sig", newline="") as archivo:
            mediciones = piloto.leer_csv(archivo)
        if not mediciones or len({(m.inicio, m.etapa) for m in mediciones}) != len(mediciones):
            raise ValueError("El CSV debe contener una sola fila por inicio y etapa")
    if a.accion == "enviar":
        from urllib.parse import urlsplit

        import httpx

        url = urlsplit(a.url)
        if (url.scheme != "https" or not url.hostname or url.username or url.password
                or url.path not in {"", "/"} or url.query or url.fragment):
            raise ValueError("Usa la URL base HTTPS de isdown")
        token = a.token_archivo.read_text(encoding="utf-8").strip()
        piloto.hash_credencial(token)
        destino = a.url.rstrip("/") + f"/api/piloto/pagos/{a.tienda}"
        guardadas = 0
        with httpx.Client(timeout=15, follow_redirects=False, trust_env=False) as cliente:
            for inicio in range(0, len(mediciones), 200):
                lote = mediciones[inicio:inicio + 200]
                r = cliente.post(destino, headers={"Authorization": f"Bearer {token}"},
                                 json={"mediciones": [m.model_dump(mode="json") for m in lote]})
                if r.status_code != 200:
                    raise ValueError(f"isdown respondió HTTP {r.status_code}. Puedes reintentar el mismo CSV")
                guardadas += r.json()["guardadas"]
        return {"recibidas": len(mediciones), "guardadas": guardadas}

    create_all()
    archivo_generado = False
    try:
        with session_scope() as db:
            tienda = db.get(PilotStore, a.tienda)
            if a.accion == "registrar":
                if tienda is not None:
                    raise ValueError("La tienda ya está registrada")
                db.add(piloto.preparar_tienda(a.tienda, a.integracion))
                return {"tienda": a.tienda, "registrada": True}
            if tienda is None:
                raise ValueError("Registra primero la tienda")
            if a.accion == "importar":
                return piloto.guardar(db, tienda, mediciones)
            if a.revocar:
                tienda.token_hash = None
                return {"tienda": a.tienda, "credencial_revocada": True}

            credencial = secrets.token_urlsafe(32)
            fd = os.open(a.archivo, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            archivo_generado = True
            with os.fdopen(fd, "w", encoding="utf-8") as salida:
                salida.write(credencial + "\n")
            tienda.token_hash = piloto.hash_credencial(credencial)
            return {"tienda": a.tienda, "credencial_guardada": True}
    except Exception as exc:
        if archivo_generado:
            a.archivo.unlink(missing_ok=True)
        if isinstance(exc, IntegrityError):
            raise ValueError("Ya existe un registro con ese identificador") from exc
        raise


def telegram_ensayo() -> dict:
    """Envía una apertura y un cierre reales al chat configurado, con un incidente sintético en la base
    LOCAL. Se niega a correr fuera de desarrollo/pruebas o contra PostgreSQL remoto."""
    from datetime import timedelta

    from . import avisos
    from .config import get_settings
    from .db import create_all, session_scope, utcnow
    from .models import Incident, Service, TelegramDelivery

    cfg = get_settings()
    if not cfg.is_dev:
        raise ValueError("Solo en desarrollo: PULSO_ENV debe ser 'desarrollo' o 'pruebas'.")
    if not (cfg.database_url.startswith("sqlite") or "@localhost" in cfg.database_url or "@127.0.0.1" in cfg.database_url):
        raise ValueError("Solo con una base local: nunca contra la base de producción.")
    if not avisos.enabled():
        raise ValueError("Define PULSO_TELEGRAM_BOT_TOKEN y PULSO_TELEGRAM_CHAT_ID de un bot y un chat DE PRUEBA.")
    create_all()
    now = utcnow()
    with session_scope() as s:
        svc = s.query(Service).filter_by(slug="ensayo-telegram").one_or_none() or Service(
            slug="ensayo-telegram", name="Ensayo de Telegram (sintético)", category="Simulacro",
            url="https://example.com/", edited_by_admin=True)
        s.add(svc)
        s.flush()
        inc = Incident(service_id=svc.id, started_at=now, peak_state="caido", alert_ready_at=now, alert_checked_at=now,
                       alert_source="sondas", summary="Ensayo controlado: no es un incidente real.")
        s.add(inc)
        s.flush()
        iid, sid = inc.id, svc.id
    try:
        apertura = avisos.task_telegram()["avisos"]
        repetida = avisos.task_telegram()["avisos"]  # no debe duplicar
        with session_scope() as s:
            inc = s.get(Incident, iid)
            inc.recovered_at, inc.ended_at = now, now + timedelta(minutes=5)
        cierre = avisos.task_telegram()["avisos"]
        with session_scope() as s:
            entregas = s.query(TelegramDelivery).filter_by(incident_id=iid).count()
        return {"apertura": apertura, "duplicados": repetida, "cierre": cierre, "entregas": entregas,
                "ok": apertura == 1 and repetida == 0 and cierre == 1}
    finally:
        with session_scope() as s:
            s.query(TelegramDelivery).filter_by(incident_id=iid).delete()
            s.query(Incident).filter_by(id=iid).delete()
            s.query(Service).filter_by(id=sid).delete()


def main() -> None:
    ap = argparse.ArgumentParser(prog="pulso")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("hash-clave")
    sub.add_parser("cargar-catalogo")
    avisos = sub.add_parser("ensayar-avisos-pagos", help="Evalúa en modo de lectura las señales tempranas de pagos")
    avisos.add_argument("--desde", type=date.fromisoformat, required=True,
                        help="Primer día completo con reportes disponibles por etapa, en hora de Chile")
    configurar_piloto(sub.add_parser("piloto-pagos", help="Gestiona las tiendas del piloto privado de Webpay Plus"))
    alcance = sub.add_parser("sondas-alcance", help="Muestra el alcance de una sonda v2 y los slugs inexistentes")
    alcance.add_argument("sonda")
    ensayo_tg = sub.add_parser("telegram-ensayo", help="Apertura y cierre reales con un bot de prueba (base local)")
    ensayo_tg.add_argument("--confirmo-chat-de-prueba", action="store_true", required=True)
    a = ap.parse_args()
    if a.cmd == "hash-clave":
        from .web.admin import hash_password

        pw = os.environ.get("PULSO_CLI_PASSWORD") or getpass.getpass("Contraseña del panel (mín. 12 caracteres): ")
        if len(pw) < 12:
            sys.exit("Use al menos 12 caracteres.")
        print(hash_password(pw))
    elif a.cmd == "cargar-catalogo":
        from . import catalog
        from .config import get_settings
        from .db import create_all, session_scope

        create_all()
        with session_scope() as s:
            print(catalog.sync(s, get_settings().catalog_path))
    elif a.cmd == "ensayar-avisos-pagos":
        from .avisos_tempranos import ensayo
        from .config import get_settings
        from .db import session_scope

        with session_scope() as s:
            print(json.dumps(ensayo(s, a.desde, retencion_dias=get_settings().reports_days), ensure_ascii=False, indent=2))
    elif a.cmd == "sondas-alcance":
        from . import sondas
        from .config import get_settings
        from .db import session_scope

        with session_scope() as s:
            slugs = get_settings().probe_scopes.get(a.sonda, [])
            faltan = sondas.slugs_inexistentes(s, a.sonda)
            n = sondas.tamano_lote(a.sonda)
            print(json.dumps({"sonda": a.sonda, "modo": sondas.modo(a.sonda), "red": sondas.red(a.sonda),
                              "servicios": len(slugs), "fragmentos": -(-len(slugs) // n) if slugs else 0,
                              "inexistentes": faltan}, ensure_ascii=False))
            if faltan:
                sys.exit(1)
    elif a.cmd == "telegram-ensayo":
        try:
            print(json.dumps(telegram_ensayo(), ensure_ascii=False))
        except ValueError as exc:
            sys.exit(str(exc))
    elif a.cmd == "piloto-pagos":
        import httpx

        try:
            print(json.dumps(ejecutar_piloto(a), ensure_ascii=False))
        except (ValueError, OSError, csv.Error, httpx.HTTPError) as exc:
            sys.exit(str(exc))


if __name__ == "__main__":
    main()
