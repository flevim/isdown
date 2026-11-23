// Ensayo del contrato contra el backend real en local (sin Cloudflare ni sitios reales).
// Requiere el backend en http://127.0.0.1:8765 con PULSO_PROBE_SECRETS={"cloudflare":"<ENSAYO_SECRETO>"}.
//   ENSAYO_SECRETO=... node scripts/ensayo-local.ts
import { ejecutar } from "../src/probe.ts";

const real = globalThis.fetch;
let seq = 0;
const fetcher: typeof fetch = async (input, init) => {
  const url = String(input);
  if (url.startsWith("https://isdown.local")) return real(url.replace("https://isdown.local", "http://127.0.0.1:8765"), init);
  return new Response(null, { status: url.includes("khipu") ? 200 : 503 }); // sitios simulados
};
const env = { ISDOWN_CENTRAL: "https://isdown.local", ISDOWN_PROBE: "cloudflare", ISDOWN_PROBE_SECRET: process.env.ENSAYO_SECRETO ?? "" };
const deps = { fetch: fetcher, now: () => Date.now(), random: () => crypto.randomUUID().replaceAll("-", "") + String(seq++) };
console.log("correcto:", JSON.stringify(await ejecutar(env, deps)));
console.log("secreto equivocado:", JSON.stringify(await ejecutar({ ...env, ISDOWN_PROBE_SECRET: "secreto-equivocado-000000" }, deps)));
