# Diseño de isdown

## Sistema

- Material **Vantage** de Hallmark (elegido por el dueño el 24-11-2026) sobre la estructura Network Observatory. Una consola pública para saber qué servicio falla y consultar la evidencia en una sola visita.
- Vantage aporta: suelo azul-negro, tinta de acero, Geologica liviana con esquinas afiladas (alojada en el sitio), marcos con solo las esquinas marcadas (`.ticks`), cifras con su unidad y puntos en vez de líneas.
- Base oscura, neutra y mate. Los datos y la búsqueda tienen prioridad visual. El grafo de portada relaciona isdown con los servicios que monitoriza.
- Technical Minimalism aporta la tipografía y el ritmo editorial de las fichas. Modern Operations Center aporta la densidad del directorio y la línea de tiempo.
- Mantener la marca isdown, la arquitectura FastAPI y Jinja y las rutas, formularios y señales existentes.

## Tokens

La fuente es `pulso/web/static/tokens.css`.

- Fondo `--bg`, superficies `--surface-1` a `--surface-3`, bordes `--line` y `--line-soft`. `--text` es el texto principal y `--muted` son metadatos.
- `--signal` **cobalto eléctrico** (color de marca elegido por el dueño): logo, acción principal (botón en píldora), foco y lo que está en vivo (pulsos). Texto en cobalto con `--signal-ink`. Nunca un estado ni un dato.
- Cada sección es un bloque: superficie `--surface-1`, borde superior de 2 px que la abre (cobalto si es la sección enlazada) y más espacio entre bloques que dentro.
- `--up` verde azulado para funciona, `--warn` ámbar para degradación, `--down` rojo para caída, `--none` gris para cobertura insuficiente. `--signal` azul para monitoreo o foco. El estado siempre tiene texto y, donde hay símbolo, una forma equivalente.
- `--font-sans` (Geologica): títulos en 300 con `"SHRP" 100`, texto en 300, cifras en 400 tabular con la unidad (`.u`) en tenue. `--font-mono` apunta a Geologica; `--font-code` es la única monoespaciada, solo para código. La escala de espacios sigue incrementos de 4 px. El contenedor limita el ancho a 1280 px.

## Componentes

- Botones en píldora: primario cobalto con texto blanco, secundario de línea fina, terciario solo texto (`btn--quiet`). Entradas con radio de 4 px. Controles foco inmediato y área táctil de al menos 44 px. Habrá una acción primaria por grupo y tendencia a filas divisorias en grupos densos.
- Separar mediciones de isdown, reportes de visitantes y avisos de proveedores con etiquetas textuales. Los vacíos, la antigüedad y los fallos de conexión se comunican junto a la información afectada.
- Priorizar líneas y gráficas con ejes y unidades, y mantener alternativas de lectura para los SVG. El diagrama de pagos comunica etapas conceptuales y alcance de la evidencia.

## Movimiento

- `--dur-1` para respuesta inmediata, `--dur-2` para controles, `--dur-3` para espacio visual y `--dur-4` para estados. Usar opacidad, transformación y color.
- Las animaciones de monitoreo ilustran actividad. Los estados y sus tiempos proceden de Pulso. Reducir movimiento, suspender fuera de pantalla y conservar el contenido y la navegación sin JavaScript.

## Exports

`pulso/web/static/tokens.css`, consumido desde `estilo.css` y los módulos de páginas.
