# Despliegue y costos

## Servidor central (web + programador + base de datos)

Un VPS de 2 vCPU y 4 GB alcanza para empezar.
1. Instale Docker, copie el proyecto y cree `.env` con secretos reales.
2. En `docker-compose.yml`, **quite** `sonda-a` y `sonda-b`. Cambie `PULSO_PUBLIC_URL` a su dominio.
3. Ponga un proxy HTTPS delante (Caddy o nginx con Let's Encrypt) hacia `127.0.0.1:8090`.
4. Si el proxy está en el mismo servidor, uvicorn ya toma la IP real del visitante de
   `X-Forwarded-For` (`--proxy-headers`). Restrinja `--forwarded-allow-ips` a la IP del proxy.
5. `docker compose up -d --build`.

## Sondas (una por país)

En un VPS pequeño de cada ubicación (Santiago, São Paulo, Ciudad de México, Virginia…):

```bash
docker build -t pulso .
```

```bash
docker run -d --restart unless-stopped --read-only --cap-drop ALL \
  -e PULSO_ENV=produccion \
  -e PULSO_CHECKER_REGION=santiago \
  -e PULSO_CENTRAL_URL=https://su-dominio.example \
  -e PULSO_CHECKER_TOKEN=<el mismo token del servidor> \
  -e PULSO_REPORT_IP_SALT=no-se-usa-en-la-sonda \
  -e "PULSO_USER_AGENT=PulsoMonitor/1.0 (+https://su-dominio.example/metodologia)" \
  pulso python -m pulso.checker
```

La sonda solo hace peticiones salientes y no guarda datos. Con 3 ubicaciones o más, la regla de
consenso evita falsas alarmas.

## Costos estimados (USD/mes, precios de referencia)

| Ítem | Para empezar | Con tráfico (cientos de miles de visitas/mes) |
|---|---|---|
| Servidor central | 10–25 | 40–80 |
| 3–4 sondas en distintos países | 15–30 (≈ 5 c/u) | 20–40 |
| Dominio | ~1 | ~1 |
| CDN delante del sitio (caché de páginas públicas) | 0 (plan gratuito) | 0–20 |
| **Total** | **≈ 25–55** | **≈ 60–140** |

Revisar 300 servicios cada minuto desde 4 lugares son ≈ 20 peticiones por segundo: casi nada. El
costo que crece es el de las visitas en los días de grandes caídas. Para eso conviene poner las
páginas públicas detrás de un CDN con caché de 30–60 s: la API ya envía `Cache-Control`.

Ojo: si usa Cloudflare como CDN de Pulso y Cloudflare se cae, su página también caerá justo cuando
más la buscan. Considere servir la página principal desde dos proveedores.
