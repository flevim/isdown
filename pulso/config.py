"""Configuración por variables de entorno con prefijo PULSO_ (ver .env.example)."""
from __future__ import annotations

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PULSO_", env_file=".env", extra="ignore")

    env: str = "desarrollo"
    database_url: str = "postgresql+psycopg://pulso:pulso@localhost:5432/pulso"
    public_url: str = "http://localhost:8090"
    site_name: str = "isdown"
    catalog_path: str = "catalog"

    # Sondas (revisores en distintas regiones)
    checker_token: str = ""  # secreto compartido entre el servidor central y las sondas
    checker_region: str = "local"
    central_url: str = "http://localhost:8090"
    check_interval_seconds: int = 60
    check_timeout_seconds: float = 10.0
    check_concurrency: int = 32
    user_agent: str = "isdownMonitor/1.0 (+https://isdown.duckdns.org/monitor)"
    # Protocolo v2 desde la sonda Python: con secreto propio usa /api/interno/v2 (firma con hora,
    # nonce y hash del cuerpo). Vacío = protocolo antiguo (compatibilidad durante la migración).
    probe_secret: str = ""

    # Motor de estado
    # Una sonda se da por activa si reportó en estos minutos. Debe superar 2 ciclos de la sonda
    # más lenta (la de Google gratuita revisa cada 120 s).
    region_alive_minutes: int = 6
    incident_close_minutes: int = 5
    incident_alert_minutes: int = Field(default=5, ge=1, le=60)
    # Aviso solo al operador cuando un servicio lleva este tiempo «caído» en la página, aunque no
    # cumpla la regla estricta de alertas públicas. 0 lo apaga.
    operator_alert_minutes: int = Field(default=10, ge=0, le=240)
    # Red de cada sonda ({"santiago":"vultr","santiago-hogar":"hogar","cloudflare":"cloudflare"}).
    # El consenso cuenta redes distintas, no nombres: dos sondas en la misma red valen una.
    alert_probe_networks: dict[str, str] = Field(default_factory=dict)
    # Identidad de red de cada sonda (opcional): {"cloudflare": {"asn": 13335, "tipo": "edge-worker"}}.
    # Sirve para no contar como independiente una sonda de borde que comparte red con el sitio.
    probe_identidad: dict[str, dict] = Field(default_factory=dict)
    # Sondas/nombres de red que son borde de Cloudflare. Para un sitio con CDN cloudflare, no votan
    # en «Caído» ni en la recuperación (comparten destino de falla).
    probe_edge: list[str] = Field(default_factory=lambda: ["cloudflare"])
    # IPs públicas de las sondas, para la página /monitor (informativa; no autentica nada).
    probe_public_ips: list[str] = Field(default_factory=list)
    # Autodiagnóstico de la sonda Python: si falla, la sonda no vota hasta recuperarse.
    probe_self_check: bool = True
    probe_self_check_host: str = "example.com"
    probe_self_check_ip: str = "1.1.1.1"
    probe_self_check_port: int = 443
    probe_self_check_timeout: float = 3.0
    # Navegador opcional: canal de Chromium ("" = Chromium instalado por Playwright; "msedge" usa Edge).
    navegador_canal: str = ""
    navegador_timeout: float = Field(default=15.0, ge=5.0, le=60.0)
    navegador_espera_ms: int = Field(default=3000, ge=0, le=15000)
    # Una red «sin alcance» no tiene ninguna medición ok en esta ventana mientras otras 2 redes sí ven el
    # sitio (docs/evidencias-y-consenso.md). 0 lo apaga. Necesita que `raw_checks_hours` la cubra.
    divergencia_minutos: int = Field(default=60, ge=0, le=720)
    # Histéresis: para ENTRAR a «sin alcance» las otras 2 redes no deben tener ninguna medición no ok en este lapso
    # (0 lo desactiva). Para mantenerse basta un ok de cada una en los últimos 10 min.
    divergencia_estable_minutos: int = Field(default=15, ge=0, le=120)

    # Sondas con el protocolo v2 (docs/fase1-confiabilidad.md). Cada una tiene su propio secreto.
    probe_secrets: dict[str, str] = Field(default_factory=dict)        # {"cloudflare": "<secreto>"}
    probe_modes: dict[str, str] = Field(default_factory=dict)          # consenso | observacion | desactivada
    probe_scopes: dict[str, list[str]] = Field(default_factory=dict)   # slugs que mide cada sonda v2
    probe_exclude: dict[str, list[str]] = Field(default_factory=dict)  # slugs que una sonda NO debe medir
    probe_fallback: dict[str, list[str]] = Field(default_factory=dict)  # vetadas que miden solo como respaldo
    failover_min_interval_seconds: int = Field(default=300, ge=60, le=3600)  # entre respaldos del mismo par
    breaker_threshold: int = Field(default=3, ge=1, le=20)            # restricciones seguidas para abrir
    breaker_base_cooldown_seconds: int = Field(default=300, ge=30)
    breaker_max_cooldown_seconds: int = Field(default=900, ge=60)
    probe_batch: dict[str, int] = Field(default_factory=dict)          # servicios por fragmento (def. 8)
    probe_max_age_seconds: int = Field(default=180, ge=30, le=900)     # antigüedad máxima de una medición
    probe_max_skew_seconds: int = Field(default=300, ge=30, le=900)    # desfase máximo de la firma
    # Nombres aceptados con el protocolo antiguo (vacío = cualquiera, como antes).
    probe_legacy_regions: list[str] = Field(default_factory=list)
    # Marca que deja el PC tras descargar un respaldo cifrado (vacío = no se revisa).
    backup_marker_path: str = ""
    report_window_minutes: int = 15
    report_min_spike: int = 5

    # Reportes de usuarios
    report_ip_salt: str = ""  # se combina con la fecha: el hash de IP cambia cada día
    report_per_service_minutes: int = 10
    report_per_ip_hour: int = 10

    # API para desarrolladores: /api/v1/*, /desarrolladores y OpenAPI. Apagada por omisión.
    public_api_enabled: bool = False

    # RUM: experiencia real de visitantes. Muestreo en el navegador; no se guarda IP ni cookies.
    rum_enabled: bool = True
    rum_sample_rate: float = Field(default=0.05, ge=0.0, le=1.0)
    rum_sites: list[str] = Field(default_factory=lambda: ["isdown"])
    rum_days: int = Field(default=30, ge=1, le=365)
    rum_origins: list[str] = Field(default_factory=list)  # orígenes permitidos para sitios externos

    # Panel de administración. Genere el hash con:  python -m pulso.cli hash-clave
    admin_password_hash: str = ""  # vacío = panel desactivado
    secret_key: str = ""  # firma de la cookie del panel
    cookie_secure: bool = False  # true detrás de HTTPS

    # Señales externas (desactivadas: revise licencias en docs/fuentes.md antes de activar)
    ioda_enabled: bool = False  # IODA (Georgia Tech): "All Rights Reserved", pida permiso
    cloudflare_radar_token: str = ""  # Cloudflare Radar: datos CC BY-NC 4.0 (no comercial)
    signal_countries: str = "CL,AR,MX,PE,CO,BR"

    # Ubicación aproximada de los reportes (la IP nunca se guarda)
    geo_source: str = "ninguna"  # ninguna | dbip | cloudflare
    geoip_db_path: str = "data/dbip-city-lite.mmdb"

    # Avisos al operador y suscripciones individuales por Telegram (opcionales)
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    telegram_bot_username: str = ""
    # Alertas públicas en autoservicio (botón "Recibir alertas" y vínculos de un solo uso). Apagado
    # hasta verificar con el bot real una apertura y un cierre (docs/producto.md).
    public_alerts: bool = False
    # Chats de Telegram autorizados además del operador (ids separados por coma). Con
    # public_alerts apagado el bot ignora a cualquier otro chat.
    telegram_allowed_chats: str = ""
    contact_email: str = ""  # aparece en la página de términos

    # Simulacro: host interno que la sonda puede revisar aunque sea privado (solo pruebas)
    simulacro_host: str = ""

    # Retención
    raw_checks_hours: int = 48
    aggregates_days: int = 90
    reports_days: int = 30

    @property
    def is_dev(self) -> bool:
        return self.env in ("desarrollo", "pruebas")


@lru_cache
def get_settings() -> Settings:
    s = Settings()
    if not s.checker_token and not s.is_dev:
        raise RuntimeError("Defina PULSO_CHECKER_TOKEN")
    if not s.checker_token:
        s.checker_token = "solo-desarrollo"
    if not s.secret_key:
        if not s.is_dev:
            raise RuntimeError("Defina PULSO_SECRET_KEY")
        s.secret_key = "solo-desarrollo-clave-del-panel"
    if not s.report_ip_salt:
        if not s.is_dev:
            raise RuntimeError("Defina PULSO_REPORT_IP_SALT")
        s.report_ip_salt = "solo-desarrollo"
    return s
