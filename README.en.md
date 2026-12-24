# isdown

**Is X down?** Real-time status of 400+ services across Chile, Latin America and the world: banks, payments,
government, telecoms, apps and internet providers. It does not just say yes or no: it shows **where each check came
from and what evidence backs it**.

Live site: [isdown.duckdns.org](https://isdown.duckdns.org) · [Versión en español](README.md)

![isdown home page with the monitoring network and status summary](docs/img/portada.png)

## What makes it different

- **Active measurement from independent networks.** Every service is checked each minute from a data center in
  Santiago, a residential network and Cloudflare's network. With several networks measuring, a service is only called down when at least two
  agree, so a failure on one network is not mistaken for an outage.
- **Explainable evidence.** Each status says what was verified: HTTP response, connection, certificate, official
  status pages and user reports, using a [16-code evidence taxonomy](docs/evidencias-y-consenso.md) (in Spanish).
- **A refusal is not an outage.** When a site protects its content and rejects probes (403, 429, anti-bot
  challenges), it is shown as "reachable" after checking its connection and certificate. The probes never try to
  bypass the protection.
- **Shared causes.** When several services that depend on the same provider fail together, the site flags the
  provider as a likely common cause.
- **Built for Chile.** Payments, tax authority, national login, banks and public bodies, measured from Santiago.

## How it works

Probes ask the central server what to measure, run the checks and send signed results (HMAC). The status engine
combines those measurements with official status pages and anonymous user reports, applies conservative rules (the
page is public) and publishes one status per service. See [architecture](docs/arquitectura.md) (Spanish).

## Run it locally

Requires Docker.

```bash
cp .env.example .env
```

Fill `POSTGRES_PASSWORD`, `PULSO_CHECKER_TOKEN` and `PULSO_REPORT_IP_SALT` with random values, then:

```bash
docker compose up -d --build
```

Site: http://localhost:8090. The developer API is not available yet: it ships disabled
(`PULSO_PUBLIC_API_ENABLED=false`) and the `/api/*` routes are internal to the site, with rate limits.

Tests: `python -m pytest -q` (Python) and `cd probe-cloudflare && npm test` (Cloudflare Worker probe).

## Stack and layout

Python 3.12, FastAPI, SQLAlchemy, PostgreSQL, Docker Compose, Caddy; vanilla JavaScript and CSS; TypeScript for the
Cloudflare Workers probe. Code lives in `pulso/`, the service catalog in `catalog/` (TOML), probes in
`probe-cloudflare/` and `deploy/`, documentation in `docs/` (mostly Spanish).

Contributions are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md). Report vulnerabilities as described in
[SECURITY.md](SECURITY.md). Licensed under the [MIT License](LICENSE).
