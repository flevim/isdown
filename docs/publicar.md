# Publicar Pulso con costo cero (Fase 1)

Resultado: Pulso en internet con HTTPS, tres sondas en lugares distintos, avisos por Telegram,
respaldo diario y un monitor externo que te avisa si Pulso mismo se cae. Costo: US$0 a ~US$5 al
mes (más el dominio, si quieres uno propio).

| Pieza | Dónde | Costo |
|---|---|---|
| Servidor central + sonda "santiago" | Oracle Cloud Always Free, región Santiago | US$0 |
| Sonda "eeuu" | Google Cloud, e2-micro gratuita (us-west1, us-central1 o us-east1) | US$0 |
| Tercera sonda | Tu computador, o un VPS de ~US$4 | US$0 a 4 |
| Dirección | Subdominio gratuito de DuckDNS | US$0 |
| Avisos | Bot de Telegram | US$0 |
| Monitor externo | UptimeRobot (plan gratuito) | US$0 |

Los planes gratuitos cambian: revisa sus condiciones al crear las cuentas. Ambos piden tarjeta
para verificar identidad.

---

## 1. Bot de Telegram (5 minutos)

1. En Telegram, abre **@BotFather**, escribe `/newbot` y sigue los pasos. Te entrega un **token**
   (algo como `123456789:AAH…`). Es secreto: no lo compartas.
2. Abre el chat con tu bot nuevo y escríbele cualquier cosa (por ejemplo «hola»).
3. En el navegador abre `https://api.telegram.org/bot<TOKEN>/getUpdates` (reemplaza `<TOKEN>`).
   Busca `"chat":{"id":` y anota ese número: es tu **chat id**.
4. Guarda ambos: van en `PULSO_TELEGRAM_BOT_TOKEN` y `PULSO_TELEGRAM_CHAT_ID`.

Para habilitar «Seguir por Telegram» en las fichas, define también `PULSO_TELEGRAM_BOT_USERNAME`
con el nombre del mismo bot, por ejemplo `PulsoAlertsBot`. El programador lee los comandos con
`getUpdates`, así que ese bot debe estar libre de webhooks y de otros procesos que lean la misma cola.
`/mis_servicios` permite dar de baja servicios individuales y `/parar` cancela todo. Si dos sondas
comparten red de salida, asígnales la misma etiqueta en `PULSO_ALERT_PROBE_NETWORKS`.

## 2. Servidor central en Oracle Cloud

1. Crea la cuenta en https://www.oracle.com/cloud/free/ y elige **Chile Central (Santiago)** como
   región principal (Always Free solo funciona en esa región y no se puede cambiar después).
2. **Compute → Instances → Create instance**:
   - Imagen: **Ubuntu 24.04**.
   - Forma: **VM.Standard.A1.Flex** (Ampere, 2 OCPU y 12 GB alcanzan de sobra) o
     **VM.Standard.E2.1.Micro** si la anterior no tiene capacidad.
   - Sube tu **llave SSH pública** (si no tienes, créala con `ssh-keygen -t ed25519`).
3. Reserva la **IP pública** (Networking → IP Management → Reserved Public IPs) para que no
   cambie.
4. Abre los puertos **80 y 443**: en la VCN de la instancia → Security Lists → Add Ingress
   Rules para `0.0.0.0/0`, TCP 80 y TCP 443. Deja el 22 (SSH) solo para tu IP si puedes.
5. Entra por SSH y prepara el servidor:

```bash
ssh ubuntu@IP_DEL_SERVIDOR
```

```bash
sudo apt-get update -y && sudo apt-get install -y docker.io docker-compose-v2 unattended-upgrades
```

```bash
sudo iptables -I INPUT 6 -p tcp --dport 80 -j ACCEPT && sudo iptables -I INPUT 6 -p tcp --dport 443 -j ACCEPT && sudo netfilter-persistent save
```

(Las imágenes Ubuntu de Oracle traen un firewall propio además de la Security List.)

## 3. Dirección gratuita (DuckDNS)

1. Entra a https://www.duckdns.org con tu cuenta de Google o GitHub.
2. Crea un subdominio (por ejemplo `pulso-cl`) y pon la **IP reservada** del servidor.
3. Tu dirección será `pulso-cl.duckdns.org`. (Más adelante puedes comprar un dominio propio y
   apuntarlo a la misma IP; solo cambias `PULSO_DOMINIO` y `PULSO_PUBLIC_URL`.)

## 4. Instalar Pulso en el servidor central

Desde tu computador, copia el proyecto (sin `.venv`, `.env` ni datos locales):

```bash
cd ~/Documents && tar --exclude=Pulso/.venv --exclude=Pulso/.env --exclude=Pulso/data --exclude=Pulso/.hallmark -czf pulso.tgz Pulso && scp pulso.tgz ubuntu@IP_DEL_SERVIDOR:~
```

En el servidor:

```bash
tar -xzf pulso.tgz && cd Pulso/deploy/central && cp env.ejemplo .env && mkdir -p data respaldos && sudo chown 10001 data
```

Edita `.env` (`nano .env`) y completa:
- `PULSO_DOMINIO=pulso-cl.duckdns.org` y `PULSO_PUBLIC_URL=https://pulso-cl.duckdns.org`
- `POSTGRES_PASSWORD`, `PULSO_SECRET_KEY`, `PULSO_CHECKER_TOKEN`, `PULSO_REPORT_IP_SALT`: un
  valor aleatorio distinto cada uno (`python3 -c "import secrets; print(secrets.token_urlsafe(32))"`)
- `PULSO_TELEGRAM_BOT_TOKEN` y `PULSO_TELEGRAM_CHAT_ID` del paso 1
- `PULSO_CONTACT_EMAIL` y `PULSO_USER_AGENT` con tu dirección

Levanta todo:

```bash
sudo docker compose up -d --build
```

Crea la contraseña del panel y pégala en `PULSO_ADMIN_PASSWORD_HASH`:

```bash
sudo docker compose run --rm web python -m pulso.cli hash-clave
```

```bash
sudo docker compose up -d
```

Comprueba:
- `https://pulso-cl.duckdns.org` carga con candado (Caddy saca el certificado en el primer minuto).
- `https://pulso-cl.duckdns.org/api/salud` responde `"ok": true` tras uno o dos minutos.
- Llega a Telegram el primer aviso cuando se abra algún incidente.

## 5. Segunda sonda en Google Cloud

1. Crea la cuenta en https://cloud.google.com/free y un proyecto.
2. **Compute Engine → VM instances → Create**: región **us-west1, us-central1 o us-east1**,
   tipo **e2-micro**, disco estándar de 30 GB, **Ubuntu 24.04**. Así queda dentro del plan gratuito.
3. Copia el proyecto igual que en el paso 4 (`scp pulso.tgz usuario@IP_GOOGLE:~`) y en la máquina:

```bash
tar -xzf pulso.tgz && cd Pulso/deploy/sonda && chmod +x instalar.sh && ./instalar.sh https://pulso-cl.duckdns.org eeuu TOKEN_DE_LAS_SONDAS 120
```

Usa **120 segundos** en la máquina gratuita para no pasarte del tráfico de salida gratuito
(~1 GB/mes). La sonda no abre puertos: no hace falta tocar el firewall.

## 6. Tercera sonda

En tu computador (con Docker Desktop), desde la carpeta del proyecto:

```bash
cd deploy/sonda && bash instalar.sh https://pulso-cl.duckdns.org casa TOKEN_DE_LAS_SONDAS 60
```

Si tu computador se apaga, esa ubicación deja de reportar y Pulso sigue con las otras dos. Para
algo estable, usa el mismo comando en un VPS barato de otro país (São Paulo o México).

## 7. Monitor externo de Pulso

1. Crea una cuenta gratuita en https://uptimerobot.com.
2. Nuevo monitor **HTTP(s)** con la URL `https://pulso-cl.duckdns.org/api/salud`, cada 5 minutos.
3. Alerta por correo o Telegram. Avisará si el servidor se cae o si las sondas dejan de reportar
   (`/api/salud` responde 503).

## 8. Semanas de observación (antes de difundir)

- Cada aviso de Telegram: abre la página del servicio y decide si era una caída real.
- Anota las falsas alarmas y me las pasas: se ajustan reglas como se hizo con OVH y Prime Video.
- Cuando pase una semana sin falsas alarmas, compártelo.

## Mantenimiento

| Qué | Cómo |
|---|---|
| Ver registros | `sudo docker compose logs -f --tail 100` en `deploy/central` |
| Actualizar Pulso | copiar el proyecto nuevo y `sudo docker compose up -d --build` |
| Respaldos | `deploy/central/respaldos/` (14 días). Bájalos de vez en cuando: `scp ubuntu@IP:~/Pulso/deploy/central/respaldos/* .` |
| Restaurar | `gunzip -c respaldo.sql.gz \| sudo docker compose exec -T db psql -U pulso pulso` |
| Base de ubicación | se actualiza sola cada mes |
| Probar alertas | el simulacro (abajo), en tu computador, después de cada cambio importante |

## Simulacro de caída (en tu computador)

```bash
docker compose --profile simulacro up -d
```

```bash
docker compose exec web python -m pulso.simulacro --completo
```

Necesita `PULSO_SIMULACRO_HOST=objetivo` en el `.env` local. **Nunca** definas esa variable en
producción.
