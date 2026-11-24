"""Fuentes oficiales de pagos en Chile y alcance de lo que informan."""
from __future__ import annotations

import re
from datetime import datetime, timedelta

from .db import aware
from .models import PaymentStatus

# Identificadores publicados por cada Statuspage. Una etiqueta puede cambiar sin cambiar su ID.
PROVEEDORES = {
    "transbank": {
        "nombre": "Webpay Plus", "fuente": "Transbank", "url": "https://status.transbankdevelopers.cl",
        "principal": "5z2pcr6m2w3l",
        "funciones": {"5z2pcr6m2w3l": "Pagos en producción", "0xgl7qx7q2m2": "Ambiente de pruebas"},
    },
    "mercado-pago": {
        "nombre": "Mercado Pago Chile", "fuente": "Mercado Pago", "url": "https://status.mercadopago.com",
        "principal": "5g2dwz78wnb2",
        "funciones": {"5g2dwz78wnb2": "Pagos online en Chile", "q2bdcvp61sm0": "Checkout Pro",
                      "qvj53bm7z7nb": "Checkout API", "tdsv6blpx0fs": "Avisos de confirmación de pago"},
    },
    "khipu": {
        "nombre": "Khipu", "fuente": "Khipu", "url": "https://status.khipu.com",
        "principal": "wxlm4pxc0h26",
        "funciones": {"wxlm4pxc0h26": "API de iniciación de pagos", "3zyz95fh5c97": "Conciliación de pagos",
                      "0jq7khdw2cmt": "Bancos"},
    },
}

MAX_ANTIGUEDAD = timedelta(minutes=8)
AVISO_SIN_NOVEDADES = timedelta(hours=24)
ESTADOS_FUNCION = {
    "operational": "Operativo según el proveedor", "degraded_performance": "Rendimiento degradado",
    "partial_outage": "Interrupción parcial", "major_outage": "Interrupción mayor",
    "under_maintenance": "En mantenimiento",
}
ESTADOS_AVISO = {
    "investigating": "En investigación", "identified": "Causa identificada", "monitoring": "En observación",
    "resolved": "Resuelto", "postmortem": "Resuelto", "scheduled": "Programado",
    "in_progress": "En mantenimiento", "verifying": "En verificación", "completed": "Terminado",
}
ACTIVOS = {"investigating", "identified", "monitoring", "in_progress", "verifying"}
CERRADOS = {"resolved", "postmortem", "completed"}
MANTENCION = {"scheduled", "in_progress", "verifying", "completed"}
CHILE = re.compile(r"\b(?:MLC|Chile)\b", re.I)
OTRO_PAIS = re.compile(
    r"\b(?:MLA|MLB|MLM|MLU|MCO|MPE|Argentina|Buenos Aires|Brasil|Brazil|México|Mexico|Uruguay|Colombia|Perú|Peru)\b",
    re.I,
)
GLOBAL = re.compile(r"^(?:all sites|todos los países|todos los sitios)\b", re.I)
EXCEPCION = re.compile(r"\b(?:excepto|except|excluding|salvo)\b", re.I)


def _fecha(valor: str | None) -> str | None:
    try:
        fecha = datetime.fromisoformat(valor) if valor else None
    except (TypeError, ValueError):
        return None
    return aware(fecha).isoformat() if fecha else None


def _aviso(slug: str, item: dict) -> dict | None:
    proveedor = PROVEEDORES[slug]
    identificador, estado = item.get("id"), item.get("status")
    if not identificador or not re.fullmatch(r"[a-z0-9-]{1,80}", identificador) or estado not in ESTADOS_AVISO:
        return None
    titulo = (item.get("name") or "Aviso del proveedor")[:240]
    cambios = item.get("incident_updates") or []
    afectados = {c.get("id"): c.get("name", "") for c in item.get("components") or []}
    if not afectados:
        for cambio in cambios:
            afectados.update({c.get("code"): c.get("name", "") for c in cambio.get("affected_components") or []})
    funciones = [etiqueta for codigo, etiqueta in proveedor["funciones"].items() if codigo in afectados]
    alcance = "Chile"
    relevante = True
    if slug == "transbank" and proveedor["principal"] not in afectados:
        alcance, relevante = "Ambiente de pruebas", False
    elif slug == "mercado-pago":
        region = " · ".join((titulo, *afectados.values()))
        if proveedor["principal"] in afectados:
            alcance = "Chile"
        elif OTRO_PAIS.search(region):
            return None
        elif EXCEPCION.search(titulo):
            alcance, relevante = "Alcance geográfico sin confirmar", False
        elif CHILE.search(titulo):
            alcance = "Chile"
        elif GLOBAL.search(titulo):
            alcance = "Global · incluye a Chile"
        else:
            alcance, relevante = "Alcance geográfico sin confirmar", False
    elif slug == "khipu":
        if OTRO_PAIS.search(titulo):
            return None
        alcance = "Funciones y bancos indicados en el aviso"
        if not funciones and not afectados and re.search(r"\bpagos?\b", titulo, re.I):
            funciones = ["Pagos · función específica sin confirmar"]
            relevante = False
    if not funciones:
        return None

    novedades = []
    fechas_publicas = []
    for cambio in cambios:
        hora = _fecha(cambio.get("display_at") or cambio.get("created_at"))
        if hora:
            fechas_publicas.append(hora)
        palabras = (cambio.get("body") or "").split(maxsplit=24)
        cuerpo = " ".join(palabras[:24])
        if len(palabras) > 24:
            frase = re.match(r"^(.+?[.!?])(?:\s|$)", cuerpo)
            cuerpo = frase[1] if frase else cuerpo + "…"
        if cuerpo and hora:
            novedades.append({"fecha": hora, "texto": cuerpo,
                              "estado": ESTADOS_AVISO.get(cambio.get("status"), "Actualización")})
    novedades.sort(key=lambda n: datetime.fromisoformat(n["fecha"]), reverse=True)
    desde = novedades[-1]["fecha"] if novedades else _fecha(item.get("created_at") or item.get("started_at"))
    return {
        "id": identificador, "titulo": titulo, "estado": estado, "etiqueta": ESTADOS_AVISO[estado],
        "funciones": funciones, "alcance": alcance, "relevante": relevante, "mantencion": estado in MANTENCION,
        "componentes": list(afectados),
        "url": f"{proveedor['url']}/incidents/{identificador}",
        "desde": desde,
        "publicado": _fecha(item.get("created_at")) or desde,
        "actualizado": max(fechas_publicas, key=datetime.fromisoformat, default=None) or _fecha(item.get("updated_at")),
        "novedades": novedades[:5],
    }


def avisos(slug: str, items: list[dict], estados: set[str]) -> list[dict]:
    filtrados = {}
    for item in items:
        if item.get("status") in estados and (aviso := _aviso(slug, item)):
            filtrados[aviso["id"]] = aviso
    return ordenar_avisos(filtrados.values())


def ordenar_avisos(items) -> list[dict]:
    return sorted(items, key=lambda item: datetime.fromisoformat(item["actualizado"]).timestamp()
                  if item["actualizado"] else 0, reverse=True)


def lectura(slug: str, resumen: dict) -> tuple[dict, list[dict]]:
    if any(not isinstance(resumen.get(clave), list) for clave in ("components", "incidents", "scheduled_maintenances")):
        raise ValueError("La fuente no entregó un resumen completo")
    codigos = PROVEEDORES[slug]["funciones"]
    componentes = {c["id"]: c["status"] for c in resumen["components"]
                   if c.get("id") in codigos and c.get("status") in ESTADOS_FUNCION}
    if not componentes:
        raise ValueError("La fuente no entregó los componentes esperados")
    activos = avisos(slug, resumen["incidents"] + resumen["scheduled_maintenances"], ACTIVOS | {"scheduled"})
    return componentes, activos


def _abierto_sin_novedades(aviso: dict, estados: dict, funciones: dict, now: datetime) -> bool:
    if not aviso["relevante"] or aviso["mantencion"] or aviso["estado"] not in ACTIVOS:
        return False
    fecha = _fecha(aviso.get("actualizado") or aviso.get("publicado"))
    if not fecha or now - datetime.fromisoformat(fecha) < AVISO_SIN_NOVEDADES:
        return False
    componentes = aviso.get("componentes")
    if componentes is None:  # lecturas guardadas antes de conservar los identificadores
        por_nombre = {nombre: codigo for codigo, nombre in funciones.items()}
        componentes = [por_nombre.get(nombre) for nombre in aviso["funciones"]]
    return bool(componentes) and all(estados.get(codigo) == "operational" for codigo in componentes)


def ficha(slug: str, fuente: PaymentStatus | None, now: datetime) -> dict:
    proveedor = PROVEEDORES[slug]
    consultada = aware(fuente.fetched_at) if fuente else None
    vigente = bool(consultada and 0 <= (now - consultada).total_seconds() <= MAX_ANTIGUEDAD.total_seconds())
    estados = fuente.components if vigente else {}
    estados_locales = estados.values() if slug == "khipu" else [estados.get(proveedor["principal"])]
    senal_global = slug == "mercado-pago" and any(
        codigo != proveedor["principal"] and estado != "operational" for codigo, estado in estados.items())
    activos = fuente.active if vigente else []
    sin_novedades, actuales = [], []
    for aviso in activos:
        destino = sin_novedades if _abierto_sin_novedades(aviso, estados, proveedor["funciones"], now) else actuales
        destino.append(aviso)
    alertas = [a for a in actuales if a["relevante"] and a["estado"] in ACTIVOS]
    funciones_con_aviso = {funcion for aviso in actuales
                          if aviso["estado"] in ACTIVOS and (aviso["relevante"] or aviso["alcance"] == "Ambiente de pruebas")
                          for funcion in aviso["funciones"]}
    if not vigente:
        tono, resumen = "desconocido", "Fuente oficial desactualizada" if consultada else "Fuente oficial sin verificar"
    elif any(not a["mantencion"] for a in alertas) or any(
            estado in {"degraded_performance", "partial_outage", "major_outage"} for estado in estados_locales):
        tono, resumen = "problemas", "Hay incidencias de pago informadas"
    elif alertas or "under_maintenance" in estados_locales:
        tono, resumen = "mantenimiento", "Mantenimiento en pagos"
    elif senal_global or any(a["estado"] in ACTIVOS and a["alcance"] != "Ambiente de pruebas" for a in actuales):
        tono, resumen = "desconocido", "Hay avisos con alcance por confirmar"
    elif estados.get(proveedor["principal"]) == "operational":
        tono = "operativo"
        resumen = "Componentes asociados operativos según el proveedor" if sin_novedades else "Sin incidencias de pago informadas"
    else:
        tono, resumen = "desconocido", "Estado de pagos sin verificar"
    aviso = next((item for item in alertas if not item["mantencion"]), None) if tono == "problemas" else None
    if tono == "mantenimiento" and alertas:
        aviso = alertas[0]
    titular = resumen
    if tono in {"problemas", "mantenimiento"}:
        if aviso:
            funcion = aviso["funciones"][0]
        else:
            codigos = proveedor["funciones"] if slug == "khipu" else [proveedor["principal"]]
            funcion = next((proveedor["funciones"][codigo] for codigo in codigos
                            if estados.get(codigo) in {"under_maintenance", "degraded_performance", "partial_outage", "major_outage"}),
                           proveedor["funciones"][proveedor["principal"]])
        motivo = "mantenimiento" if tono == "mantenimiento" else "problemas"
        nombre_funcion = funcion[:1].lower() + funcion[1:] if funcion[1:2].islower() else funcion
        titular = f"{proveedor['nombre']} informa {motivo} en {nombre_funcion}"
    return {**proveedor, "slug": slug, "tono": tono, "resumen": resumen, "consultada": consultada,
            "vigente": vigente, "activos": activos, "alertas": alertas, "titular": titular, "aviso_principal": aviso,
            "avisos_actuales": actuales, "sin_novedades": sin_novedades,
            "recientes": fuente.recent[:6] if fuente else [],
            "funciones": [{"nombre": nombre, "estado": "Con aviso oficial activo" if nombre in funciones_con_aviso
                           else ESTADOS_FUNCION.get(estados.get(codigo), "Sin estado verificado"),
                           "alcance": "Estado general del componente" if slug == "mercado-pago" and codigo != proveedor["principal"] else "",
                           "codigo": estados.get(codigo) or "", "aviso": nombre in funciones_con_aviso}
                          for codigo, nombre in proveedor["funciones"].items()]}
