// Pruebas de la sonda de Cloudflare con red simulada: no consumen cuota de Cloudflare ni tocan sitios reales.
//   cd probe-cloudflare && node --test
import { test } from "node:test";
import assert from "node:assert/strict";
import {
  destinoPermitido, ejecutar, enParalelo, firma, LIMITE_PLAN, Presupuesto, revisar,
  type Deps, type Env, type Plan, type Target,
} from "../src/probe.ts";

const PLAN: Plan = { lote: [], limite_subsolicitudes: 40, concurrencia: 4, timeout_ms: 200, plazo_ms: 25_000 };
const T = (id: number, url = "https://www.banco.cl/", hosts = ["banco.cl", "www.banco.cl"]): Target =>
  ({ id, slug: `s${id}`, url, hosts });
let seq = 0;
const deps = (f: Deps["fetch"]): Deps => ({ fetch: f, now: () => Date.now(), random: () => `id${String(++seq).padStart(20, "0")}` });
const resp = (status: number, init: { location?: string; body?: string } = {}) =>
  new Response(init.body ?? null, { status, headers: init.location ? { location: init.location } : {} });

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
