// Revisión reproducible en Edge o Chromium, con Node 22 o posterior.
// node docs/rediseno/verificar.mjs http://127.0.0.1:8091 docs/rediseno/despues ancho,ancho
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { mkdir, mkdtemp, readFile, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';

const [origin = 'http://127.0.0.1:8091', dest = 'docs/rediseno/despues', sizes = '360,390,768,1024,1440,1920', profile = 'normal'] = process.argv.slice(2);
const widths = sizes.split(',').map(Number);
const browser = process.env.PULSO_BROWSER || 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe';
const dir = await mkdtemp(join(tmpdir(), 'pulso-browser-'));
const child = spawn(browser, ['--headless=new', '--no-first-run', '--no-proxy-server', '--remote-debugging-port=0', `--user-data-dir=${dir}`, 'about:blank'], { windowsHide: true, stdio: 'ignore' });
const routes = [
  ['portada', '/'], ['pagos', '/pagos/chile'], ['directorio', '/servicios'],
  ['servicio', '/s/bancoestado'], ['webpay', '/s/transbank'], ['incidentes', '/incidentes'],
  ['radar', '/mi-radar'], ['metodologia', '/metodologia'], ['widgets', '/widgets'],
  ['api', '/desarrolladores'], ['correccion', '/corregir?servicio=bancoestado'], ['terminos', '/terminos'],
  ['error', '/servicio-inexistente'], ['admin', '/admin/ingresar'], ['embed', '/embed/bancoestado'],
];

let ws;
try {
  let port;
  for (let attempt = 0; !port && attempt < 50; attempt++) {
    try { port = Number((await readFile(join(dir, 'DevToolsActivePort'), 'utf8')).split('\n')[0]); }
    catch { await delay(120); }
  }
  if (!port) throw new Error('El navegador no abrió su puerto de depuración.');
  const tabs = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
  const tab = tabs.find(t => t.type === 'page' && t.url === 'about:blank') || tabs.find(t => t.type === 'page');
  ws = new WebSocket(tab.webSocketDebuggerUrl);
  await once(ws, 'open');
  let seq = 0;
  const waiting = new Map();
  const errors = [];
  ws.addEventListener('message', event => {
    const msg = JSON.parse(event.data);
    if (msg.method === 'Runtime.exceptionThrown') errors.push(msg.params.exceptionDetails.exception?.description || msg.params.exceptionDetails.text);
    if (!waiting.has(msg.id)) return;
    const { resolve, reject, timeout } = waiting.get(msg.id);
    waiting.delete(msg.id);
    clearTimeout(timeout);
    if (msg.error) reject(new Error(msg.error.message)); else resolve(msg.result);
  });
  function send(method, params = {}) {
    return new Promise((resolve, reject) => {
      const id = ++seq;
      const timeout = setTimeout(() => { waiting.delete(id); reject(new Error(`Tiempo excedido en ${method}`)); }, 12000);
      waiting.set(id, { resolve, reject, timeout });
      ws.send(JSON.stringify({ id, method, params }));
    });
  }
  async function evaluate(expression) {
    const result = await send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true });
    if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
    return result.result.value;
  }
  async function go(route) {
    const url = new URL(route, origin).href;
    const navigation = await send('Page.navigate', { url });
    if (navigation.errorText) throw new Error(`${url}: ${navigation.errorText}`);
    for (let attempt = 0; attempt < 75; attempt++) {
      if (await evaluate(`location.href === ${JSON.stringify(url)} && document.readyState === 'complete'`)) return;
      await delay(80);
    }
    throw new Error(`La página ${route} no terminó de cargar (${await evaluate('location.href + " " + document.readyState')})`);
  }
  await send('Page.enable');
  await send('Runtime.enable');
  await send('Network.enable');
  await send('Network.setCacheDisabled', { cacheDisabled: true });
  if (profile === 'reducido') await send('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-reduced-motion', value: 'reduce' }] });
  await send('Page.addScriptToEvaluateOnNewDocument', { source: `
    window.__lcp = null;
    new PerformanceObserver(entries => {
      for (const entry of entries.getEntries()) window.__lcp = entry.startTime;
    }).observe({type:'largest-contentful-paint',buffered:true});` });
  await mkdir(dest, { recursive: true });
  const metrics = [];
  for (const width of widths) {
    const height = width < 600 ? 884 : 920;
    await send('Emulation.setDeviceMetricsOverride', { width, height, deviceScaleFactor: 1, mobile: width < 600 });
    for (const [name, route] of routes) {
      errors.length = 0;
      await go(route);
      await evaluate('document.fonts.ready.then(() => true)');
      if (width === 390 || width === 1440) {
        const shots = new Set(['portada', 'pagos', 'directorio', 'servicio', 'webpay']);
        if (shots.has(name)) {
          const frame = await send('Page.captureScreenshot', { format: 'jpeg', quality: 84, fromSurface: true });
          await writeFile(join(dest, `${name}-${width}.jpg`), Buffer.from(frame.data, 'base64'));
        }
      }
      const m = await evaluate(`(() => {
        const nav = performance.getEntriesByType('navigation')[0];
        const heading = document.querySelector('main h1, h1');
        const fold = document.querySelector('main .search button[type="submit"]');
        const resources = performance.getEntriesByType('resource');
        return { heading: heading?.textContent.trim() || '', viewport: innerWidth, document: document.documentElement.scrollWidth,
          ttfb: Math.round(nav.responseStart), dom: Math.round(nav.domContentLoadedEventEnd), status: nav.responseStatus,
          lcp: Math.round(window.__lcp) || null, bytes: nav.transferSize + resources.reduce((sum, r) => sum + r.transferSize, 0),
          peticiones: resources.length + 1, buscador_visible: fold ? fold.getBoundingClientRect().bottom <= innerHeight : null };
      })()`);
      metrics.push({ ruta: route, ancho: width, ...m, errores: errors.slice() });
    }
    console.log(`${width}px: ${routes.length} rutas`);
  }
  await writeFile(join(dest, 'metricas.json'), JSON.stringify(metrics, null, 2) + '\n');
  const overflow = metrics.filter(m => m.document > m.viewport);
  const faulty = metrics.filter(m => m.errores.length || m.status >= 500);
  console.log(JSON.stringify({ total: metrics.length, desbordes: overflow.map(m => [m.ancho, m.ruta]), errores: faulty.map(m => [m.ancho, m.ruta, m.errores]) }));
  if (faulty.length || overflow.length) process.exitCode = 1;
} finally {
  if (ws?.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify({ id: 100000, method: 'Browser.close' }));
    ws.close();
  }
  if (child.exitCode === null) await Promise.race([once(child, 'exit'), delay(2000)]);
  if (child.exitCode === null) child.kill();
}
