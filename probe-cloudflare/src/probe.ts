// Sonda de isdown en Cloudflare Workers (Free por omisión; Paid con las variables ISDOWN_*). Contrato en docs/fase1-confiabilidad.md.
//
// Reglas de diseño:
// * El central decide qué medir (URL y hosts permitidos). Este código no acepta destinos propios.
// * Presupuesto duro de subsolicitudes (cada redirección cuenta) y concurrencia <= 4 por omisión (el plan
//   permite 6 conexiones simultáneas; ISDOWN_MAX_CONCURRENCIA lo sube en Paid).
// * Un fallo del propio Worker (presupuesto agotado, error interno, respuesta 52x de Cloudflare) NO
//   se informa como caída del servicio: se omite la medición y se cuenta en el latido.
// * Sin dependencias externas: solo fetch, AbortController y crypto.subtle (Web Crypto).

export type Kind = "ok" | "bloqueado" | "http_4xx" | "http_5xx" | "dns" | "timeout" | "conexion" | "tls"
  | "contenido" | "mantenimiento" | "otro";

export interface Contenido {
  debe_contener?: string[];
  no_debe_contener?: string[];
  mantenimiento?: string[];
  hosts_finales?: string[];
  min_bytes?: number;
}

export interface Target {
  id: number;
  slug: string;
  url: string;
  hosts: string[];
  contenido?: Contenido | null;
  render?: "http" | "browser";
}

export interface Plan {
  lote: Target[];
  limite_subsolicitudes: number;
  concurrencia: number;
  timeout_ms: number;
  plazo_ms: number;
}

export interface Result {
  service_id: number;
  kind: Kind;
  status_code: number | null;
  latency_ms: number | null;
  detail: string;
  medido_en: string;
}

export interface Env {
  ISDOWN_CENTRAL: string;        // https://isdown.duckdns.org
  ISDOWN_PROBE: string;          // cloudflare
  ISDOWN_PROBE_SECRET: string;   // wrangler secret put ISDOWN_PROBE_SECRET
  ISDOWN_FRAGMENTO?: string;     // "0" por omisión
  // Tope del plan, para Workers Paid (por omisión: los de Workers Free). Ver wrangler.toml.
  ISDOWN_LIMITE_PLAN?: string;       // subsolicitudes por invocación; 50 (Free)
  ISDOWN_MAX_LOTE?: string;          // servicios por ejecución; 10
  ISDOWN_MAX_CONCURRENCIA?: string;  // conexiones simultáneas; 4 (máx. práctico del plan: 6)
}

export interface Deps {
  fetch: typeof fetch;
  now: () => number;             // ms
  random: () => string;          // id aleatorio para nonce, lote y ejecución
  colo?: string;
}

export const MAX_REDIRECCIONES = 3;
export const RESERVA_CENTRAL = 3;   // objetivos + resultados + latido
export const LIMITE_PLAN = 50;      // subsolicitudes por invocación en Workers Free
export const MAX_LOTE = 10;
export const MAX_CONCURRENCIA = 4;
const TOPE_CONEXIONES = 6;          // conexiones simultáneas por invocación (ambos planes)
const TOPE_LIMITE_PLAN = 10_000;    // Workers Paid
const TOPE_LOTE = 100;              // el central acepta hasta 100 resultados por lote

/** Entero de una variable opcional; vacío, mal escrito o fuera de rango = valor por omisión. */
export function entero(valor: string | undefined, defecto: number, min: number, max: number): number {
  if (valor === undefined || !/^\d{1,6}$/.test(valor.trim())) return defecto;
  const n = Number(valor.trim());
  return n >= min && n <= max ? n : defecto;
}

/** Centro de datos que atiende al Worker (`colo=XXX` de /cdn-cgi/trace). Nunca lanza: sin respuesta, "". */
export async function obtenerColo(f: typeof fetch, timeoutMs = 2000): Promise<string> {
  const ctrl = new AbortController();
  let timer: ReturnType<typeof setTimeout> | undefined;
  const limite = new Promise<string>((ok) => { timer = setTimeout(() => { ctrl.abort(); ok(""); }, timeoutMs); });
  const pedir = (async () => {
    const r = await f("https://www.cloudflare.com/cdn-cgi/trace", { signal: ctrl.signal });
    if (!r.ok) return "";
    const m = /^colo=([A-Za-z0-9]{2,8})\s*$/m.exec((await r.text()).slice(0, 4096));
    return m ? m[1] : "";
  })().catch(() => "");
  try { return await Promise.race([pedir, limite]); } finally { clearTimeout(timer); }
}
const BLOQUEO = new Set([401, 403, 406, 429, 451]);
const MAX_CUERPO = 8 * 1024;
const ANTI_ROBOTS = [
  /images-amazon\.com\/images\/G\/\d+\/website\/errors\/503/i,
  /to discuss automated access to amazon data/i,
  /Request unsuccessful\. Incapsula incident/i,
  /Pardon Our Interruption/i,
  /(cf-chl-|challenge-platform|Just a moment\.\.\.<\/title>)/i,
  /(captcha-delivery\.com|geo\.captcha|px-captcha|_Incapsula_Resource)/i,
];
const META = /<meta[^>]+http-equiv\s*=\s*["']?refresh["']?[^>]*>/i;
const META_URL = /content\s*=\s*["']?\s*(\d+)\s*[;,]\s*url\s*=\s*['"]?\s*([^"'>\s]+)/i;

/** Destino de un meta refresh inmediato (≤5 s), o null. Ignora los de <noscript>. */
export function metaRefresh(body: string): string | null {
  const limpio = body.replace(/<noscript\b[\s\S]*?(?:<\/noscript\s*>|$)/gi, "");
  for (const tag of limpio.match(/<meta[^>]+>/gi) ?? []) {
    if (!META.test(tag)) continue;
    const m = META_URL.exec(tag);
    if (m && Number(m[1]) <= 5) return m[2];
  }
  return null;
}

function hostPermitido(host: string, permitidos: string[]): boolean {
  const h = host.toLowerCase().replace(/\.$/, "");
  return permitidos.some((p) => {
    const x = p.toLowerCase().replace(/\.$/, "");
    return x.length > 0 && (h === x || h.endsWith("." + x));
  });
}

/** Comprueba el contenido esperado de la página final. Devuelve kind/detalle o null si está bien. */
export function revisarContenido(body: string, finalHost: string, c: Contenido | null | undefined):
    { kind: Kind; detail: string } | null {
  if (!c) return null;
  const bajo = body.toLowerCase();
  for (const m of c.mantenimiento ?? []) {
    if (bajo.includes(m.toLowerCase())) return { kind: "mantenimiento", detail: "página de mantenimiento" };
  }
  const faltan = (c.debe_contener ?? []).filter((m) => !bajo.includes(m.toLowerCase()));
  const sobran = (c.no_debe_contener ?? []).filter((m) => bajo.includes(m.toLowerCase()));
  const problemas: string[] = [];
  if (faltan.length) problemas.push("falta " + faltan.slice(0, 3).map((x) => JSON.stringify(x)).join(", "));
  if (sobran.length) problemas.push("aparece " + sobran.slice(0, 3).map((x) => JSON.stringify(x)).join(", "));
  if ((c.min_bytes ?? 0) > 0 && body.length < (c.min_bytes ?? 0)) problemas.push(`cuerpo de ${body.length} bytes`);
  if ((c.hosts_finales ?? []).length && !hostPermitido(finalHost, c.hosts_finales ?? []))
    problemas.push(`destino ${finalHost || "desconocido"}`);
  return problemas.length ? { kind: "contenido", detail: ("contenido inesperado: " + problemas.join("; ")).slice(0, 200) } : null;
}

// ------------------------------------------------------------------ firma (igual que pulso/sondas.py)
const hex = (buf: ArrayBuffer) => [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, "0")).join("");

export async function sha256Hex(data: Uint8Array): Promise<string> {
  return hex(await crypto.subtle.digest("SHA-256", data));
}

export async function firma(secreto: string, metodo: string, ruta: string, ts: string, nonce: string,
                            cuerpo: Uint8Array): Promise<string> {
  const key = await crypto.subtle.importKey("raw", new TextEncoder().encode(secreto),
                                            { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const mensaje = [metodo.toUpperCase(), ruta, ts, nonce, await sha256Hex(cuerpo)].join("\n");
  return hex(await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(mensaje)));
}

// ------------------------------------------------------------------ presupuesto de subsolicitudes
export class Presupuesto {
  usadas = 0;
  limite: number;
  constructor(limite: number) { this.limite = limite; }
  tomar(): boolean {
    if (this.usadas >= this.limite) return false;
    this.usadas += 1;
    return true;
  }
}

// ------------------------------------------------------------------ destinos permitidos
export function destinoPermitido(url: string, hosts: string[]): boolean {
  let u: URL;
  try { u = new URL(url); } catch { return false; }
  if (u.protocol !== "https:" && u.protocol !== "http:") return false;
  if (u.username || u.password) return false;
  if (u.port && u.port !== "443" && u.port !== "80") return false;
  const host = u.hostname.toLowerCase().replace(/\.$/, "");
  if (!host || host === "localhost" || /^[\d.]+$/.test(host) || host.includes(":") || host.startsWith("[")) return false;
  // El mismo host autorizado o un subdominio de él (www.bancoestado.cl -> personas.bancoestado.cl).
  return hosts.some((h) => host === h || host.endsWith("." + h.replace(/^www\./, "")));
}

// ------------------------------------------------------------------ una revisión
async function leerInicio(res: Response): Promise<string> {
  if (!res.body) return "";
  const reader = res.body.getReader();
  const partes: Uint8Array[] = [];
  let n = 0;
  try {
    while (n < MAX_CUERPO) {
      const { done, value } = await reader.read();
      if (done || !value) break;
      partes.push(value);
      n += value.length;
    }
  } finally {
    await reader.cancel().catch(() => {});
  }
  const todo = new Uint8Array(n);
  let o = 0;
  for (const p of partes) { todo.set(p.subarray(0, Math.min(p.length, n - o)), o); o += p.length; if (o >= n) break; }
  return new TextDecoder().decode(todo.subarray(0, MAX_CUERPO));
}

export type Revision = { result: Result | null; nota: string };

export async function revisar(t: Target, plan: Plan, presupuesto: Presupuesto, deps: Deps,
                              plazoGlobal: number): Promise<Revision> {
  const inicio = deps.now();
  const medido = () => new Date(deps.now()).toISOString();
  const res = (kind: Kind, status: number | null, detail: string): Revision => ({
    result: { service_id: t.id, kind, status_code: status,
              latency_ms: ["ok", "bloqueado", "contenido", "mantenimiento"].includes(kind) ? Math.round(deps.now() - inicio) : null,
              detail: detail.slice(0, 200), medido_en: medido() },
    nota: "",
  });
  const omitir = (nota: string): Revision => ({ result: null, nota });

  // El Worker no ejecuta un navegador: deja esos servicios a las sondas Python que sí pueden.
  if (t.render === "browser") return omitir("requiere navegador (sonda Python)");
  let actual = t.url;
  if (!destinoPermitido(actual, t.hosts)) return omitir("destino no autorizado por el central");
  for (let salto = 0; salto <= MAX_REDIRECCIONES; salto++) {
    const restante = plazoGlobal - deps.now();
    if (restante < 1000) return omitir("plazo de la ejecución agotado");
    if (!presupuesto.tomar()) return omitir("presupuesto de subsolicitudes agotado");
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), Math.min(plan.timeout_ms, restante));
    let r: Response;
    try {
      r = await deps.fetch(actual, {
        method: "GET", redirect: "manual", signal: ctrl.signal,
        headers: { "User-Agent": "isdownMonitor/1.0 (+https://isdown.duckdns.org/monitor; sonda cloudflare)",
                   "Accept": "text/html,*/*;q=0.5", "Accept-Language": "es-CL,es;q=0.9" },
      });
    } catch (e) {
      clearTimeout(timer);
      const nombre = (e as Error)?.name ?? "";
      if (nombre === "AbortError" || nombre === "TimeoutError") return res("timeout", null, `sin respuesta en ${Math.round(plan.timeout_ms / 1000)} s`);
      const msg = String((e as Error)?.message ?? e).toLowerCase();
      if (msg.includes("subrequest") || msg.includes("too many")) return omitir("límite de Cloudflare alcanzado");
      if (msg.includes("dns") || msg.includes("resolve")) return res("dns", null, "el nombre no resuelve (DNS)");
      if (msg.includes("ssl") || msg.includes("tls") || msg.includes("certificate")) return res("tls", null, "error de certificado/TLS");
      return res("conexion", null, "conexión rechazada o red inalcanzable");
    }
    clearTimeout(timer);
    const s = r.status;
    // Un reto puede llegar con 200, 403 o 503. La cabecera es la señal fiable.
    if ((r.headers.get("cf-mitigated") ?? "").toLowerCase() === "challenge") {
      await r.body?.cancel().catch(() => {});
      return res("bloqueado", s, `HTTP ${s}: reto de Cloudflare (cf-mitigated)`);
    }
    if ([301, 302, 303, 307, 308].includes(s)) {
      const loc = r.headers.get("location");
      await r.body?.cancel().catch(() => {});
      if (!loc) return res("bloqueado", s, `HTTP ${s} sin destino`);
      let siguiente: string;
      try { siguiente = new URL(loc, actual).toString(); } catch { return res("bloqueado", s, "redirección inválida"); }
      // Como los navegadores: https -> http del mismo host se intenta por https.
      const a = new URL(actual), b = new URL(siguiente);
      if (a.protocol === "https:" && b.protocol === "http:" && a.hostname === b.hostname) { b.protocol = "https:"; siguiente = b.toString(); }
      if (!destinoPermitido(siguiente, t.hosts)) return res("bloqueado", s, "redirige fuera del dominio autorizado");
      actual = siguiente;
      continue;
    }
    if (s >= 520 && s <= 530) {
      // Errores 52x generados por Cloudflare: no distinguen el sitio de la red de Cloudflare.
      await r.body?.cancel().catch(() => {});
      return omitir(`respuesta ${s} de Cloudflare (no concluyente)`);
    }
    if (s < 400) {
      const ctype = (r.headers.get("content-type") ?? "").toLowerCase();
      // El cuerpo es necesario para detectar un reto con 200, una página de paso o el contenido esperado.
      const cuerpo = (t.contenido || ctype.includes("html")) ? await leerInicio(r).catch(() => "") : "";
      if (!cuerpo) await r.body?.cancel().catch(() => {});
      if (cuerpo && ANTI_ROBOTS.some((p) => p.test(cuerpo))) {
        return res("bloqueado", s, `HTTP ${s}: página anti-robots`);
      }
      const destino = cuerpo ? metaRefresh(cuerpo) : null;
      if (destino) {
        let siguiente: string;
        try { siguiente = new URL(destino, actual).toString(); } catch { return res("bloqueado", s, "redirección inválida"); }
        if (!destinoPermitido(siguiente, t.hosts)) return res("bloqueado", s, "redirige fuera del dominio autorizado");
        actual = siguiente;
        continue;
      }
      const mal = revisarContenido(cuerpo, new URL(actual).hostname, t.contenido);
      if (mal) return res(mal.kind, s, mal.detail);
      return res("ok", s, `HTTP ${s}`);
    }
    if (BLOQUEO.has(s)) {
      await r.body?.cancel().catch(() => {});
      // Pistas de cabeceras: no todo 403 es un reto de Cloudflare; se anota lo que el sitio dijo.
      const pistas: string[] = [];
      if ((r.headers.get("server") ?? "").toLowerCase().includes("cloudflare")) pistas.push("sitio protegido por Cloudflare");
      const ra = (r.headers.get("retry-after") ?? "").trim();
      if (/^\d{1,6}$/.test(ra)) pistas.push(`Retry-After ${ra}`);
      return res("bloqueado", s, `HTTP ${s}: filtra robots` + (pistas.length ? ` (${pistas.join("; ")})` : ""));
    }
    const cuerpo = await leerInicio(r).catch(() => "");
    if (ANTI_ROBOTS.some((p) => p.test(cuerpo))) return res("bloqueado", s, `HTTP ${s}: página anti-robots`);
    if (s === 503 && t.contenido) {
      const bajo = cuerpo.toLowerCase();
      if ((t.contenido.mantenimiento ?? []).some((m) => bajo.includes(m.toLowerCase())))
        return res("mantenimiento", s, `HTTP ${s}: página de mantenimiento`);
    }
    return res(s >= 500 ? "http_5xx" : "http_4xx", s, `HTTP ${s}`);
  }
  return res("bloqueado", null, "redirige en bucle a los robots");
}

// ------------------------------------------------------------------ concurrencia limitada
export async function enParalelo<T, R>(items: T[], limite: number, fn: (x: T) => Promise<R>): Promise<R[]> {
  const out: R[] = new Array(items.length);
  let i = 0;
  const trabajadores = Array.from({ length: Math.max(1, Math.min(limite, items.length)) }, async () => {
    while (i < items.length) {
      const k = i++;
      out[k] = await fn(items[k]);
    }
  });
  await Promise.all(trabajadores);
  return out;
}

// ------------------------------------------------------------------ una ejecución del cron
export interface Resumen {
  estado: "ok" | "parcial" | "error";
  revisados: number;
  omitidos: number;
  subsolicitudes: number;
  duracion_ms: number;
  error: string;
}

export async function ejecutar(env: Env, deps: Deps): Promise<Resumen> {
  const inicio = deps.now();
  const base = env.ISDOWN_CENTRAL.replace(/\/+$/, "");
  const central = new Presupuesto(RESERVA_CENTRAL);
  let usadasRevision = 0;
  const llamar = async (metodo: "GET" | "POST", ruta: string, cuerpo?: unknown): Promise<Response> => {
    if (!central.tomar()) throw new Error("sin presupuesto para el central");
    const body = cuerpo === undefined ? new Uint8Array() : new TextEncoder().encode(JSON.stringify(cuerpo));
    const ts = String(Math.floor(deps.now() / 1000));
    const nonce = deps.random();
    const headers: Record<string, string> = {
      "X-Isdown-Probe": env.ISDOWN_PROBE, "X-Isdown-Ts": ts, "X-Isdown-Nonce": nonce,
      "X-Isdown-Signature": await firma(env.ISDOWN_PROBE_SECRET, metodo, ruta, ts, nonce, body),
    };
    if (metodo === "POST") headers["Content-Type"] = "application/json";
    return deps.fetch(base + ruta, { method: metodo, headers, body: metodo === "POST" ? body : undefined });
  };
  const resumen = (estado: Resumen["estado"], revisados: number, omitidos: number, error: string): Resumen => ({
    estado, revisados, omitidos, subsolicitudes: central.usadas + usadasRevision,
    duracion_ms: Math.round(deps.now() - inicio), error: error.slice(0, 200),
  });
  const latido = async (r: Resumen) => {
    try {
      await llamar("POST", "/api/interno/v2/latido", {
        ejecucion: deps.random(), estado: r.estado, revisados: r.revisados, subsolicitudes: r.subsolicitudes,
        duracion_ms: r.duracion_ms, error: r.error, colo: (deps.colo ?? "").slice(0, 8),
      });
    } catch { /* sin central: no hay a quién avisar; el central lo verá por la falta de latido */ }
  };

  if (!env.ISDOWN_PROBE_SECRET || !/^https:\/\//.test(base)) {
    return resumen("error", 0, 0, "configuración incompleta (secreto o URL https del central)");
  }
  let plan: Plan;
  try {
    const fragmento = /^\d{1,2}$/.test(env.ISDOWN_FRAGMENTO ?? "0") ? (env.ISDOWN_FRAGMENTO ?? "0") : "0";
    const r = await llamar("GET", `/api/interno/v2/objetivos?fragmento=${fragmento}`);
    if (!r.ok) {
      const res = resumen("error", 0, 0, `objetivos: HTTP ${r.status}`);
      await latido(res);
      return res;
    }
    plan = await r.json() as Plan;
  } catch (e) {
    const res = resumen("error", 0, 0, `objetivos: ${(e as Error).name}`);
    await latido(res);
    return res;
  }
  const limitePlan = entero(env.ISDOWN_LIMITE_PLAN, LIMITE_PLAN, RESERVA_CENTRAL + 1, TOPE_LIMITE_PLAN);
  const maxLote = entero(env.ISDOWN_MAX_LOTE, MAX_LOTE, 1, TOPE_LOTE);
  const maxConcurrencia = entero(env.ISDOWN_MAX_CONCURRENCIA, MAX_CONCURRENCIA, 1, TOPE_CONEXIONES);
  const limite = Math.min(plan.limite_subsolicitudes, limitePlan - RESERVA_CENTRAL);
  const presupuesto = new Presupuesto(limite);
  const plazo = inicio + Math.min(plan.plazo_ms, 60_000);
  const lote = plan.lote.slice(0, maxLote);
  const revisiones = await enParalelo(lote, Math.min(plan.concurrencia, maxConcurrencia), (t) =>
    revisar(t, plan, presupuesto, deps, plazo).catch((): Revision => ({ result: null, nota: "error interno del Worker" })));
  usadasRevision = presupuesto.usadas;
  const resultados = revisiones.map((x) => x.result).filter((x): x is Result => x !== null);
  const omitidos = revisiones.length - resultados.length;
  const notas = [...new Set(revisiones.map((x) => x.nota).filter(Boolean))].join("; ");
  let estado: Resumen["estado"] = omitidos ? "parcial" : "ok";
  let error = notas;
  if (resultados.length) {
    try {
      const r = await llamar("POST", "/api/interno/v2/resultados", {
        lote_id: deps.random(), medido_en: new Date(deps.now()).toISOString(), resultados,
      });
      if (!r.ok) { estado = "error"; error = `resultados: HTTP ${r.status}`; }
    } catch (e) {
      estado = "error";
      error = `resultados: ${(e as Error).name}`;
    }
  } else if (lote.length) {
    estado = "error";
  }
  const res = resumen(estado, resultados.length, omitidos, error);
  await latido(res);
  return res;
}
