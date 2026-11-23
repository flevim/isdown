# Piloto privado de Webpay Plus

El panel de isdown muestra el diagnóstico en `/admin/piloto-pagos`. Empieza con una o dos tiendas
que hayan aceptado compartir conteos. Para comparar un incidente con un período normal, se pueden
importar ambos como CSV y elegir dos ventanas de 15 minutos en el panel.

## Qué entrega cada tienda

Una fila por bloque de cinco minutos y etapa de **producción**. `crear` mide la llamada de la tienda
para abrir una transacción. `confirmar` mide la llamada para obtener el resultado al regresar de
Webpay. Cada etapa tiene su propio número de intentos. La referencia técnica de los dos puntos es
la [documentación de Transbank](https://github.com/TransbankDevelopers/transbank-developers-docs/blob/master/referencia/webpay/README.md).

- Usa la hora de inicio del bloque en ISO 8601 con zona horaria. Los minutos deben ser múltiplos de
  cinco. El CSV admite coma o punto y coma como separador.
- Cuenta cada intento lógico una vez dentro de su etapa, aunque haya reintentos internos. Clasifica
  el resultado técnico, el rechazo o el pendiente en grupos excluyentes. Un rechazo normal, un
  abandono y una operación pendiente se distinguen del error técnico. Si la tienda no llegó a
  intentar confirmar, ese caso queda fuera del denominador de `confirmar`.
- Envía un bloque de ceros si la medición estaba operativa y no hubo intentos. Omite el bloque si
  se desconoce qué ocurrió. Las tres filas son necesarias para evaluar una ventana de 15 minutos.
- Las correcciones usan una revisión mayor sobre el mismo inicio y etapa. Un reenvío idéntico
  conserva los conteos y una revisión anterior se ignora.
- Comparte solo este esquema de conteos. La deduplicación de intentos y los datos de pedidos y pagos
  se quedan en la tienda.

```csv
inicio,etapa,ambiente,intentos,errores_tecnicos,rechazos,pendientes,revision
2026-11-19T14:00:00-03:00,crear,produccion,40,8,0,1,1
2026-11-19T14:00:00-03:00,confirmar,produccion,30,2,3,0,1
```

## Importar y automatizar

En la instalación de isdown, registra un alias por tienda y el nombre canónico del plugin o
integración que usa. Usa el mismo nombre para todas las tiendas con la misma integración.

```bash
python -m pulso.cli piloto-pagos registrar tienda-a --integracion woocommerce-webpay
python -m pulso.cli piloto-pagos importar tienda-a conteos.csv
```

Para automatizar, emite una credencial de envío independiente para la tienda y guárdala en un
archivo fuera del repositorio. El comando de emisión y los registros contienen solo el alias.
La credencial puede rotarse con otro archivo o revocarse con `token tienda-a --revocar`.

```bash
python -m pulso.cli piloto-pagos token tienda-a --archivo credencial-tienda-a.txt
```

Desde una instalación autorizada con el archivo de conteos y la credencial, el remitente los envía
por HTTPS. El plugin o el sistema del comercio debe generar los conteos según las operaciones que
permita observar.

```bash
python -m pulso.cli piloto-pagos enviar tienda-a conteos.csv \
  --url https://isdown.duckdns.org --token-archivo credencial-tienda-a.txt
```

El endpoint `POST /api/piloto/pagos/{tienda}` admite `Authorization: Bearer` con la credencial de esa
tienda y un cuerpo JSON `{"mediciones": [...]}`. Cada medición usa las mismas columnas del CSV, con
los conteos y la revisión como enteros. Acepta hasta 200 filas por lote y responde con las cantidades
recibidas y guardadas. Un lote inválido se rechaza completo.

## Cómo leer el diagnóstico

- Cada etapa se compara por tienda con su tasa histórica a la misma hora de Chile, usando al menos
  ocho ventanas comparables y veinte intentos por ventana. Los estados de cobertura indican cuándo
  todavía es pronto para inferir una anomalía. La referencia manual sirve para comparar dos períodos
  con datos aunque todavía falte historial automático.
- El umbral inicial pide al menos tres errores técnicos y una tasa que alcance el mayor de estos
  valores: 5 %, el doble de la tasa habitual, o tres puntos porcentuales sobre la tasa habitual.
  Estos parámetros se ajustan después de observar tiendas reales.
- Las coincidencias en tiendas con una misma integración conservan al plugin entre las explicaciones
  posibles. Las coincidencias entre integraciones distintas aportan evidencia de un problema común.
  Los reportes del mismo síntoma de usuarios de isdown aparecen al lado del diagnóstico.
- La vista registra la primera detección de una ventana y la primera lectura de los avisos de
  producción de Transbank. Para medir anticipación, compara esas horas solo si el aviso y la señal
  describen el mismo incidente. El panel y las señales del piloto son privados.
