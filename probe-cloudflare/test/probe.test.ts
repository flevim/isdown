// Pruebas de la sonda de Cloudflare con red simulada: no consumen cuota de Cloudflare ni tocan sitios reales.
//   cd probe-cloudflare && node --test
import { test } from "node:test";
import assert from "node:assert/strict";
import {
  destinoPermitido, ejecutar, entero, enParalelo, firma, LIMITE_PLAN, obtenerColo, Presupuesto, revisar,
  type Deps, type Env, type Plan, type Target,
} from "../src/probe.ts";

const PLAN: Plan = { lote: [], limite_subsolicitudes: 40, concurrencia: 4, timeout_ms: 200, plazo_ms: 25_000 };
const T = (id: number, url = "https://www.banco.cl/", hosts = ["banco.cl", "www.banco.cl"],
           contenido?: Target["contenido"]): Target => ({ id, slug: `s${id}`, url, hosts, contenido });
let seq = 0;
const deps = (f: Deps["fetch"]): Deps => ({ fetch: f, now: () => Date.now(), random: () => `id${String(++seq).padStart(20, "0")}` });
const resp = (status: number, init: { location?: string; body?: string; html?: boolean } = {}) =>
  new Response(init.body ?? null, { status, headers: {
    ...(init.location ? { location: init.location } : {}),
    ...(init.html ? { "content-type": "text/html; charset=utf-8" } : {}),
  } });

test("la firma coincide con la del central (vector calculado con pulso/sondas.py)", async () => {
  const f = await firma("secreto-vector", "POST", "/api/interno/v2/resultados", "1700000000", "nonce-vector-0123456789",
                        new TextEncoder().encode('{"a":1}'));
  assert.equal(f, "fbeef653ae7d1e06cc4e074a63709feefdd2cf0c4188609e6179603a101ef506");
});

test("solo destinos públicos y autorizados (SSRF)", () => {
  const hosts = ["banco.cl", "www.banco.cl"];
  assert.ok(destinoPermitido("https://www.banco.cl/x", hosts));
  assert.ok(destinoPermitido("https://personas.banco.cl/", hosts));
  for (const malo of ["https://otro.cl/", "https://banco.cl.evil.com/", "http://127.0.0.1/", "https://10.0.0.1/",
                      "http://localhost/", "https://[::1]/", "ftp://banco.cl/", "https://banco.cl:8443/",
                      "https://user:pw@banco.cl/", "no es url"]) {
    assert.equal(destinoPermitido(malo, hosts), false, malo);
  }
});

test("clasificación de respuestas", async (t) => {
  const casos: [string, Response, string, number | null][] = [
    ["200", resp(200), "ok", 200],
    ["403 filtra robots", resp(403), "bloqueado", 403],
    ["429 límite", resp(429), "bloqueado", 429],
    ["503 común", resp(503, { body: "<title>503</title>nginx" }), "http_5xx", 503],
    ["503 anti-robots de Amazon", resp(503, { body: '<img src="http://g-ecx.images-amazon.com/images/G/01/website/errors/503/generic.png">' }), "bloqueado", 503],
    ["404", resp(404), "http_4xx", 404],
  ];
  for (const [nombre, r, kind, code] of casos) {
    await t.test(nombre, async () => {
      const x = await revisar(T(1), PLAN, new Presupuesto(40), deps(async () => r.clone()), Date.now() + 10_000);
      assert.equal(x.result?.kind, kind);
      assert.equal(x.result?.status_code, code);
    });
  }
});

test("200 con reto, mantenimiento o contenido inesperado", async (t) => {
  const reto = await revisar(T(1), PLAN, new Presupuesto(40),
    deps(async () => resp(200, { html: true, body: "<title>Just a moment...</title>" })), Date.now() + 10_000);
  assert.equal(reto.result?.kind, "bloqueado");

  const retoHeader = await revisar(T(1), PLAN, new Presupuesto(40),
    deps(async () => new Response("ok", { status: 200, headers: { "cf-mitigated": "challenge" } })), Date.now() + 10_000);
  assert.equal(retoHeader.result?.kind, "bloqueado");

  const mant = await revisar(T(1, "https://www.banco.cl/", ["banco.cl", "www.banco.cl"],
    { mantenimiento: ["Mantenimiento programado"] }), PLAN, new Presupuesto(40),
    deps(async () => resp(200, { html: true, body: "<h1>Mantenimiento programado</h1>" })), Date.now() + 10_000);
  assert.equal(mant.result?.kind, "mantenimiento");

  const malo = await revisar(T(1, "https://www.banco.cl/", ["banco.cl", "www.banco.cl"],
    { debe_contener: ["Banco"] }), PLAN, new Presupuesto(40),
    deps(async () => resp(200, { html: true, body: "<title>Application Error</title>" })), Date.now() + 10_000);
  assert.equal(malo.result?.kind, "contenido");
});

test("meta refresh se sigue y el destino caído es la evidencia", async () => {
  const f = deps(async (u) => String(u).endsWith("/caido")
    ? resp(503, { html: true, body: "sin servicio" })
    : resp(200, { html: true, body: '<meta http-equiv="refresh" content="0; url=/caido">' }));
  const r = await revisar(T(1), PLAN, new Presupuesto(40), f, Date.now() + 10_000);
  assert.equal(r.result?.kind, "http_5xx");
  assert.equal(r.result?.status_code, 503);
});

test("un 52x de Cloudflare no es evidencia: se omite", async () => {
  const x = await revisar(T(1), PLAN, new Presupuesto(40), deps(async () => resp(522)), Date.now() + 10_000);
  assert.equal(x.result, null);
  assert.match(x.nota, /52/);
});

test("redirecciones: subdominio permitido, destino ajeno y bucle", async () => {
  const cadena = deps(async (u) => String(u).includes("personas") ? resp(200) : resp(302, { location: "https://personas.banco.cl/" }));
  assert.equal((await revisar(T(1), PLAN, new Presupuesto(40), cadena, Date.now() + 10_000)).result?.kind, "ok");
  const ajeno = deps(async () => resp(301, { location: "https://phishing.example/" }));
  const r2 = await revisar(T(1), PLAN, new Presupuesto(40), ajeno, Date.now() + 10_000);
  assert.equal(r2.result?.kind, "bloqueado");
  assert.match(r2.result!.detail, /fuera del dominio/);
  const bucle = deps(async () => resp(302, { location: "https://www.banco.cl/" }));
  const p = new Presupuesto(40);
  const r3 = await revisar(T(1), PLAN, p, bucle, Date.now() + 10_000);
  assert.equal(r3.result?.kind, "bloqueado");
  assert.equal(p.usadas, 4); // 1 + 3 redirecciones: cada una cuenta como subsolicitud
});

test("timeout y error de red son evidencia; presupuesto agotado no", async () => {
  const lento = deps((_u, init) => new Promise((_ok, ko) => init!.signal!.addEventListener("abort", () => ko(Object.assign(new Error("x"), { name: "AbortError" })))));
  assert.equal((await revisar(T(1), PLAN, new Presupuesto(40), lento, Date.now() + 10_000)).result?.kind, "timeout");
  const caido = deps(async () => { throw new TypeError("Network connection lost"); });
  assert.equal((await revisar(T(1), PLAN, new Presupuesto(40), caido, Date.now() + 10_000)).result?.kind, "conexion");
  const sin = await revisar(T(1), PLAN, new Presupuesto(0), deps(async () => resp(200)), Date.now() + 10_000);
  assert.equal(sin.result, null);
});

test("concurrencia limitada (menos de 6 conexiones)", async () => {
  let activas = 0, maximo = 0;
  await enParalelo([...Array(12).keys()], 4, async () => {
    activas++; maximo = Math.max(maximo, activas);
    await new Promise((r) => setTimeout(r, 5));
    activas--;
  });
  assert.equal(maximo, 4);
});

// ------------------------------------------------------------------ una ejecución completa
const ENV: Env = { ISDOWN_CENTRAL: "https://isdown.example", ISDOWN_PROBE: "cloudflare", ISDOWN_PROBE_SECRET: "s3cr3t" };

function central(plan: Partial<Plan>, sitio: (u: string) => Response | Promise<Response>, objetivosStatus = 200) {
  const llamadas: { url: string; method: string; headers: Record<string, string>; body?: unknown }[] = [];
  let simultaneas = 0, maxSimultaneas = 0;
  const f: Deps["fetch"] = async (input, init) => {
    const url = String(input);
    simultaneas++; maxSimultaneas = Math.max(maxSimultaneas, simultaneas);
    try {
      if (url.startsWith(ENV.ISDOWN_CENTRAL)) {
        const body = init?.body ? JSON.parse(new TextDecoder().decode(init.body as Uint8Array)) : undefined;
        llamadas.push({ url, method: init!.method!, headers: init!.headers as Record<string, string>, body });
        if (url.includes("/objetivos")) return new Response(JSON.stringify({ ...PLAN, ...plan }), { status: objetivosStatus });
        return new Response("{}", { status: 200 });
      }
      await new Promise((r) => setTimeout(r, 2));
      return await sitio(url);
    } finally { simultaneas--; }
  };
  return { f, llamadas, max: () => maxSimultaneas };
}

test("ejecución normal: pide objetivos, mide, envía un lote firmado y un latido", async () => {
  const c = central({ lote: [T(1), T(2), T(3)] }, () => resp(200));
  const r = await ejecutar(ENV, deps(c.f));
  assert.equal(r.estado, "ok");
  assert.equal(r.revisados, 3);
  assert.deepEqual(c.llamadas.map((x) => x.url.replace(ENV.ISDOWN_CENTRAL, "")),
                   ["/api/interno/v2/objetivos?fragmento=0", "/api/interno/v2/resultados", "/api/interno/v2/latido"]);
  const envio = c.llamadas[1];
  assert.equal((envio.body as { resultados: unknown[] }).resultados.length, 3);
  const h = envio.headers;
  const esperado = await firma("s3cr3t", "POST", "/api/interno/v2/resultados", h["X-Isdown-Ts"], h["X-Isdown-Nonce"],
                               new TextEncoder().encode(JSON.stringify(envio.body)));
  assert.equal(h["X-Isdown-Signature"], esperado);
  assert.notEqual(c.llamadas[0].headers["X-Isdown-Nonce"], h["X-Isdown-Nonce"]);
  assert.ok(!JSON.stringify(c.llamadas).includes("s3cr3t"), "el secreto nunca viaja");
});

test("peor caso: 10 servicios con 3 redirecciones no superan 50 subsolicitudes ni 6 conexiones", async () => {
  const lote = [...Array(10).keys()].map((i) => T(i + 1));
  const c = central({ lote }, (u) => resp(302, { location: u + "x" }));
  const r = await ejecutar(ENV, deps(c.f));
  assert.ok(r.subsolicitudes <= LIMITE_PLAN, `usó ${r.subsolicitudes}`);
  assert.ok(c.max() <= 6, `conexiones simultáneas ${c.max()}`);
});

test("central caído: latido de error y ninguna medición inventada", async () => {
  const c = central({}, () => resp(200), 500);
  const r = await ejecutar(ENV, deps(c.f));
  assert.equal(r.estado, "error");
  assert.ok(c.llamadas.every((x) => !x.url.includes("/resultados")));
  assert.equal((c.llamadas.at(-1)!.body as { estado: string }).estado, "error");
});

test("si todo se omite (52x de Cloudflare), no se envían resultados", async () => {
  const c = central({ lote: [T(1), T(2)] }, () => resp(522));
  const r = await ejecutar(ENV, deps(c.f));
  assert.equal(r.estado, "error");
  assert.equal(r.omitidos, 2);
  assert.ok(c.llamadas.every((x) => !x.url.includes("/resultados")));
});

test("configuración incompleta no llama a nadie", async () => {
  const c = central({}, () => resp(200));
  const r = await ejecutar({ ...ENV, ISDOWN_PROBE_SECRET: "" }, deps(c.f));
  assert.equal(r.estado, "error");
  assert.equal(c.llamadas.length, 0);
  const r2 = await ejecutar({ ...ENV, ISDOWN_CENTRAL: "http://isdown.example" }, deps(c.f));
  assert.equal(r2.estado, "error");
});

test("un plan del central con más de 10 servicios se recorta", async () => {
  const lote = [...Array(30).keys()].map((i) => T(i + 1));
  const c = central({ lote }, () => resp(200));
  const r = await ejecutar(ENV, deps(c.f));
  assert.equal(r.revisados, 10);
});

// ------------------------------------------------------------------ Workers Paid (variables ISDOWN_*)
const PAID: Env = { ...ENV, ISDOWN_LIMITE_PLAN: "1000", ISDOWN_MAX_LOTE: "50", ISDOWN_MAX_CONCURRENCIA: "6" };

test("lote ancho de 41 con concurrencia 6 (Paid): mide los 41 sin pasar de 6 conexiones", async () => {
  const lote = [...Array(41).keys()].map((i) => T(i + 1));
  const c = central({ lote, limite_subsolicitudes: 41 * 4 + 8, concurrencia: 6, plazo_ms: 50_000 }, () => resp(200));
  const r = await ejecutar(PAID, deps(c.f));
  assert.equal(r.estado, "ok");
  assert.equal(r.revisados, 41);
  assert.equal(r.subsolicitudes, 2 + 41);  // objetivos + resultados (el latido se cuenta después)
  assert.ok(c.max() <= 6 && c.max() > 4, `conexiones simultáneas ${c.max()}`);
  const envio = c.llamadas.find((x) => x.url.includes("/resultados"))!;
  assert.equal((envio.body as { resultados: unknown[] }).resultados.length, 41);
});

test("peor caso Paid: 41 servicios con 3 redirecciones caben en el presupuesto", async () => {
  const lote = [...Array(41).keys()].map((i) => T(i + 1));
  const c = central({ lote, limite_subsolicitudes: 41 * 4 + 8, concurrencia: 6, plazo_ms: 50_000 }, (u) => resp(302, { location: u + "x" }));
  const r = await ejecutar(PAID, deps(c.f));
  assert.equal(r.omitidos, 0);
  assert.ok(r.subsolicitudes <= 1000 && r.subsolicitudes === 2 + 41 * 4, `usó ${r.subsolicitudes}`);
  assert.ok(c.max() <= 6);
});

test("sin variables (Free) un plan ancho del central se recorta a 10, 4 conexiones y no pasa de 50 subsolicitudes", async () => {
  const lote = [...Array(41).keys()].map((i) => T(i + 1));
  const c = central({ lote, limite_subsolicitudes: 500, concurrencia: 6 }, (u) => resp(302, { location: u + "x" }));
  const r = await ejecutar(ENV, deps(c.f));
  assert.equal(r.revisados + r.omitidos, 10);
  assert.ok(r.subsolicitudes <= LIMITE_PLAN, `usó ${r.subsolicitudes}`);
  assert.ok(c.max() <= 4, `conexiones simultáneas ${c.max()}`);
});

test("variables mal escritas o fuera de rango vuelven a los valores de Free", () => {
  assert.equal(entero(undefined, 10, 1, 100), 10);
  for (const malo of ["", "abc", "-5", "0", "1e3", "101", "5.5"]) assert.equal(entero(malo, 10, 1, 100), 10, malo);
  assert.equal(entero(" 50 ", 10, 1, 100), 50);
  assert.equal(entero("6", 4, 1, 6), 6);
  assert.equal(entero("7", 4, 1, 6), 4);
});

test("el tope del plan recorta el presupuesto aunque el central pida más", async () => {
  const lote = [...Array(20).keys()].map((i) => T(i + 1));
  const c = central({ lote, limite_subsolicitudes: 500 }, (u) => resp(302, { location: u + "x" }));
  const r = await ejecutar({ ...ENV, ISDOWN_MAX_LOTE: "20", ISDOWN_LIMITE_PLAN: "60" }, deps(c.f));
  assert.equal(r.subsolicitudes, 2 + 57, "revisión limitada a 60 - 3; más objetivos y resultados");
  assert.ok(r.omitidos > 0);
});

// ------------------------------------------------------------------ colo (informativo)
const TRACE = "fl=1\nh=www.cloudflare.com\nip=1.2.3.4\ncolo=SCL\nhttp=http/2\n";

test("colo: lee colo= de cdn-cgi/trace", async () => {
  let url = "";
  assert.equal(await obtenerColo(async (u) => { url = String(u); return new Response(TRACE); }), "SCL");
  assert.equal(url, "https://www.cloudflare.com/cdn-cgi/trace");
});

test("colo: nunca falla (error, HTTP 500, texto raro, sin respuesta en 2 s)", async () => {
  assert.equal(await obtenerColo(async () => { throw new TypeError("red caída"); }), "");
  assert.equal(await obtenerColo(async () => new Response(TRACE, { status: 500 })), "");
  assert.equal(await obtenerColo(async () => new Response("colo=<script>\n")), "");
  const t0 = Date.now();
  assert.equal(await obtenerColo(() => new Promise<Response>(() => {}), 50), "");  // fetch que nunca responde
  assert.ok(Date.now() - t0 < 1000);
});

test("la falla de trace no afecta las mediciones; el colo va al latido y no gasta presupuesto", async () => {
  const c = central({ lote: [T(1), T(2)] }, () => resp(200));
  const colo = await obtenerColo(async () => { throw new Error("sin trace"); });
  const r = await ejecutar(ENV, { ...deps(c.f), colo });
  assert.equal(r.estado, "ok");
  assert.equal(r.subsolicitudes, 4);  // 2 revisiones + objetivos + resultados: trace no cuenta
  assert.equal((c.llamadas.at(-1)!.body as { colo: string }).colo, "");
  const c2 = central({ lote: [T(1)] }, () => resp(200));
  await ejecutar(ENV, { ...deps(c2.f), colo: await obtenerColo(async () => new Response(TRACE)) });
  assert.equal((c2.llamadas.at(-1)!.body as { colo: string }).colo, "SCL");
});
