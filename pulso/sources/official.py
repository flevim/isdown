"""Lectura de páginas de estado oficiales.

Formatos soportados:
* statuspage:<url>  → <url>/api/v2/summary.json (Atlassian Statuspage y compatibles: GitHub,
  Cloudflare, OpenAI, Discord, Zoom, Mercado Pago…).
* gcp               → https://status.cloud.google.com/incidents.json (incidentes sin "end").
* aws               → https://health.aws.amazon.com/public/currentevents (JSON en UTF-16).
* azure             → https://azure.status.microsoft/en-us/status/feed/ (RSS; ítems = incidentes activos).

Todas devuelven {indicator, description, incidents}; indicator ∈ none|minor|major|critical|maintenance.
"""
from __future__ import annotations

import json
import xml.etree.ElementTree as ET

import httpx

UA = {"User-Agent": "isdownMonitor/1.0 (status-page reader)", "Accept": "application/json"}
TIMEOUT = 15.0
_RANK = {"none": 0, "maintenance": 1, "minor": 2, "major": 3, "critical": 4}


def _get(url: str) -> httpx.Response:
    r = httpx.get(url, headers=UA, timeout=TIMEOUT, follow_redirects=True, trust_env=False)
    r.raise_for_status()
    return r


def parse_statuspage(data: dict, base: str) -> dict:
    st = data.get("status") or {}
    indicator = st.get("indicator") or "none"
    incidents = []
    for inc in data.get("incidents") or []:
        incidents.append({"titulo": inc.get("name", ""), "estado": inc.get("status", ""),
                          "impacto": inc.get("impact", ""), "url": inc.get("shortlink") or base,
                          "desde": inc.get("started_at") or inc.get("created_at")})
    maint = [m for m in data.get("scheduled_maintenances") or [] if m.get("status") == "in_progress"]
    if indicator == "none" and maint:
        indicator = "maintenance"
    # Componentes caídos (para explicar mejor el estado)
    bad = [c.get("name") for c in data.get("components") or []
           if c.get("status") in ("major_outage", "partial_outage") and not c.get("group")]
    desc = st.get("description") or ""
    if bad:
        desc = (desc + ". Afectado: " + ", ".join(bad[:5])).strip(". ")
    return {"indicator": indicator, "description": desc[:300], "incidents": incidents[:10]}


def fetch_statuspage(base: str) -> dict:
    base = base.rstrip("/")
    return parse_statuspage(statuspage_json(base, "summary"), base)


def statuspage_json(base: str, document: str) -> dict:
    return _get(f"{base}/api/v2/{document}.json").json()


def parse_gcp(items: list) -> dict:
    active = [i for i in items if not i.get("end")]
    if not active:
        return {"indicator": "none", "description": "Sin incidentes activos", "incidents": []}
    sev = {"high": "major", "medium": "minor", "low": "minor"}
    indicator = max((sev.get((i.get("severity") or "").lower(), "minor") for i in active), key=_RANK.get)
    return {"indicator": indicator, "description": f"{len(active)} incidente(s) activo(s)",
            "incidents": [{"titulo": i.get("external_desc", "")[:200], "estado": i.get("status_impact", ""),
                           "url": "https://status.cloud.google.com/incidents/" + str(i.get("id", "")),
                           "desde": i.get("begin")} for i in active[:10]]}


def fetch_gcp() -> dict:
    return parse_gcp(_get("https://status.cloud.google.com/incidents.json").json())


def parse_aws(raw: bytes) -> dict:
    text = raw.decode("utf-16") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else raw.decode("utf-8-sig")
    events = json.loads(text) if text.strip() else []
    if not events:
        return {"indicator": "none", "description": "Sin eventos activos", "incidents": []}
    incidents = []
    for e in events[:10]:
        title = e.get("summary") or e.get("service_name") or e.get("service") or "Evento de AWS"
        incidents.append({"titulo": str(title)[:200], "estado": str(e.get("status", "")),
                          "url": "https://health.aws.amazon.com/health/status", "desde": e.get("date")})
    # AWS publica muchos eventos regionales; un evento activo no implica caída global.
    return {"indicator": "minor", "description": f"{len(events)} evento(s) activo(s) en AWS Health",
            "incidents": incidents}


def fetch_aws() -> dict:
    return parse_aws(_get("https://health.aws.amazon.com/public/currentevents").content)


def parse_azure(xml_text: str) -> dict:
    root = ET.fromstring(xml_text)
    items = root.findall("./channel/item")
    if not items:
        return {"indicator": "none", "description": "Sin incidentes activos", "incidents": []}
    return {"indicator": "minor", "description": f"{len(items)} incidente(s) activo(s)",
            "incidents": [{"titulo": (i.findtext("title") or "")[:200], "estado": "activo",
                           "url": i.findtext("link") or "https://azure.status.microsoft/",
                           "desde": i.findtext("pubDate")} for i in items[:10]]}


def fetch_azure() -> dict:
    return parse_azure(_get("https://azure.status.microsoft/en-us/status/feed/").text)


def fetch(spec: str) -> dict:
    if spec.startswith("statuspage:"):
        return fetch_statuspage(spec.split(":", 1)[1])
    return {"gcp": fetch_gcp, "aws": fetch_aws, "azure": fetch_azure}[spec]()
