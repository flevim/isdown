"""Mapa de dependencias: de qué proveedor depende cada servicio.

* DNS: servidores de nombres (NS) del dominio registrable → proveedor por sufijo conocido.
* Alojamiento: IP → sistema autónomo (ASN) vía el servicio DNS gratuito de Team Cymru
  (<ip invertida>.origin.asn.cymru.com) → proveedor por ASN conocido.
* CDN: lo informa la sonda a partir de las cabeceras HTTP (cf-ray, x-amz-cf-id, …).
"""
from __future__ import annotations

import ipaddress

import dns.exception
import dns.resolver

NS_SUFFIXES = {
    "ns.cloudflare.com": "cloudflare",
    "awsdns": "aws",
    "azure-dns": "azure",
    "googledomains.com": "gcp",
    "ns-cloud": "gcp",
    "google.com": "google",
    "akam.net": "akamai",
    "akamaiedge.net": "akamai",
    "nsone.net": "ns1",
    "ultradns": "ultradns",
    "dynect.net": "oracle-dyn",
    "domaincontrol.com": "godaddy",
    "digitalocean.com": "digitalocean",
    "linode.com": "linode",
    "vercel-dns.com": "vercel",
    "nsone": "ns1",
    "facebook.com": "meta",
    "cloudns.net": "cloudns",
}

ASN_PROVIDERS = {
    13335: "cloudflare", 209242: "cloudflare",
    16509: "aws", 14618: "aws", 8987: "aws",
    15169: "google", 396982: "gcp", 19527: "google", 36040: "google",
    8075: "azure", 8068: "azure", 8069: "azure",
    20940: "akamai", 16625: "akamai", 21342: "akamai", 63949: "linode",
    54113: "fastly",
    14061: "digitalocean",
    24940: "hetzner", 16276: "ovh",
    32934: "meta",
    36459: "github",
    396507: "vercel",
    31898: "oracle",
}

PROVIDER_NAMES = {
    "cloudflare": "Cloudflare", "aws": "Amazon Web Services", "gcp": "Google Cloud", "google": "Google",
    "azure": "Microsoft Azure", "akamai": "Akamai", "fastly": "Fastly", "digitalocean": "DigitalOcean",
    "linode": "Linode (Akamai)", "hetzner": "Hetzner", "ovh": "OVHcloud", "meta": "Meta", "github": "GitHub",
    "vercel": "Vercel", "netlify": "Netlify", "oracle": "Oracle Cloud", "ns1": "NS1", "ultradns": "UltraDNS",
    "oracle-dyn": "Oracle Dyn", "godaddy": "GoDaddy", "cloudns": "ClouDNS", "twilio": "Twilio",
}

# Un proveedor puede "contener" a otro: si cae Google, también afecta lo alojado en Google Cloud.
PROVIDER_ALIASES = {"gcp": ["google"], "google": ["gcp"], "linode": ["akamai"]}


def _resolver() -> dns.resolver.Resolver:
    r = dns.resolver.Resolver()
    r.lifetime = 5.0
    return r


def nameservers(domain: str) -> list[str]:
    """NS del dominio; si no tiene, sube un nivel (www.x.cl → x.cl)."""
    labels = domain.lower().strip(".").split(".")
    res = _resolver()
    for i in range(len(labels) - 1):
        name = ".".join(labels[i:])
        try:
            return sorted(str(r.target).rstrip(".").lower() for r in res.resolve(name, "NS"))
        except (dns.resolver.NoAnswer, dns.resolver.NXDOMAIN):
            continue
        except dns.exception.DNSException:
            return []
    return []


def dns_provider(ns_list: list[str]) -> str | None:
    for ns in ns_list:
        for suffix, key in NS_SUFFIXES.items():
            if suffix in ns:
                return key
    return None


def ip_asn(ip: str) -> tuple[int | None, str]:
    """(ASN, nombre) usando Team Cymru por DNS."""
    a = ipaddress.ip_address(ip)
    if a.version == 4:
        q = ".".join(reversed(ip.split("."))) + ".origin.asn.cymru.com"
    else:
        nib = a.exploded.replace(":", "")
        q = ".".join(reversed(nib)) + ".origin6.asn.cymru.com"
    res = _resolver()
    try:
        txt = b"".join(res.resolve(q, "TXT")[0].strings).decode()
        asn = int(txt.split("|")[0].strip().split()[0])
    except (dns.exception.DNSException, ValueError, IndexError):
        return None, ""
    try:
        name = b"".join(res.resolve(f"AS{asn}.asn.cymru.com", "TXT")[0].strings).decode().split("|")[-1].strip()
    except dns.exception.DNSException:
        name = ""
    return asn, name


def provider_for_asn(asn: int | None) -> str | None:
    return ASN_PROVIDERS.get(asn) if asn else None


def provider_name(key: str | None) -> str:
    return PROVIDER_NAMES.get(key or "", key or "")
