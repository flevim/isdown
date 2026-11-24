# Diseño de isdown

## Sistema

- Dirección visual propia, **Network Observatory**. Una consola pública para saber qué servicio falla y consultar la evidencia en una sola visita.
- Base oscura, neutra y mate. Los datos y la búsqueda tienen prioridad visual. El grafo de portada relaciona isdown con los servicios que monitoriza.
- Technical Minimalism aporta la tipografía y el ritmo editorial de las fichas. Modern Operations Center aporta la densidad del directorio y la línea de tiempo.
- Mantener la marca isdown, la arquitectura FastAPI y Jinja y las rutas, formularios y señales existentes.

## Tokens

La fuente es `pulso/web/static/tokens.css`.

- Fondo `--bg`, superficies `--surface-1` a `--surface-3`, bordes `--line` y `--line-soft`. `--text` es el texto principal y `--muted` son metadatos.
- `--up` verde para funciona, `--warn` ámbar para degradación, `--down` rojo para caída, `--none` gris para cobertura insuficiente. `--signal` azul para monitoreo o foco. El estado siempre tiene texto y, donde hay símbolo, una forma equivalente.
- `--font-sans` para interfaz y titulares, `--font-mono` para cifras, latencia y horas. La escala de espacios sigue incrementos de 4 px. El contenedor limita el ancho a 1280 px.

## Componentes

- Controles con borde fino y radio de 6 px, foco inmediato y área táctil de al menos 44 px. Habrá una acción primaria por grupo y tendencia a filas divisorias en grupos densos.
- Separar mediciones de isdown, reportes de visitantes y avisos de proveedores con etiquetas textuales. Los vacíos, la antigüedad y los fallos de conexión se comunican junto a la información afectada.
- Priorizar líneas y gráficas con ejes y unidades, y mantener alternativas de lectura para los SVG. El diagrama de pagos comunica etapas conceptuales y alcance de la evidencia.

## Movimiento

- `--dur-1` para respuesta inmediata, `--dur-2` para controles, `--dur-3` para espacio visual y `--dur-4` para estados. Usar opacidad, transformación y color.
- Las animaciones de monitoreo ilustran actividad. Los estados y sus tiempos proceden de Pulso. Reducir movimiento, suspender fuera de pantalla y conservar el contenido y la navegación sin JavaScript.

## Exports

`pulso/web/static/tokens.css`, consumido desde `estilo.css` y los módulos de páginas.
