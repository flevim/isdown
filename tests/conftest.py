import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)
os.environ["PULSO_ENV"] = "pruebas"
os.environ["PULSO_CHECKER_TOKEN"] = "solo-desarrollo"  # no usar el .env real en pruebas
os.environ["PULSO_REPORT_IP_SALT"] = "sal-de-pruebas"
os.environ["PULSO_ADMIN_PASSWORD_HASH"] = ""  # panel desactivado salvo en sus pruebas
os.environ["PULSO_SECRET_KEY"] = "clave-de-pruebas"
os.environ["PULSO_GEO_SOURCE"] = "ninguna"
os.environ["PULSO_IODA_ENABLED"] = "false"
os.environ["PULSO_CLOUDFLARE_RADAR_TOKEN"] = ""
os.environ["PULSO_TELEGRAM_BOT_TOKEN"] = ""  # nunca enviar avisos reales desde las pruebas
os.environ["PULSO_TELEGRAM_CHAT_ID"] = ""
os.environ["PULSO_TELEGRAM_BOT_USERNAME"] = ""
os.environ["PULSO_ALERT_PROBE_NETWORKS"] = "{}"
os.environ["PULSO_INCIDENT_ALERT_MINUTES"] = "5"
os.environ["PULSO_DATABASE_URL"] = os.environ.get("PULSO_TEST_DATABASE_URL", "sqlite:///./.pruebas.db")
os.environ["PULSO_PUBLIC_URL"] = "http://testserver"
# Las pruebas de la API v1 siguen activas; producción la apaga por omisión.
os.environ["PULSO_PUBLIC_API_ENABLED"] = "true"

import pytest  # noqa: E402

from pulso.db import Base, get_engine  # noqa: E402


@pytest.fixture(autouse=True)
def fresh_db():
    from pulso import models  # noqa: F401
    eng = get_engine()
    Base.metadata.drop_all(eng)
    Base.metadata.create_all(eng)
    from pulso import limites
    for lim in (limites.SITIO_MIN, limites.SITIO_HORA, limites.TELEGRAM, limites.API):
        lim.reiniciar()
    yield
