// Punto de entrada del Worker: solo el cron. No hay manejador HTTP, así que nadie desde Internet
// puede invocarlo ni gastar su cuota.
import { ejecutar, obtenerColo, type Env } from "./probe.ts";

interface ScheduledController { cron: string; scheduledTime: number }
interface ExecutionContext { waitUntil(p: Promise<unknown>): void }

export default {
  async scheduled(_controller: ScheduledController, env: Env, ctx: ExecutionContext): Promise<void> {
    const random = () => crypto.randomUUID().replaceAll("-", "");
    const f: typeof fetch = (input, init) => fetch(input, init);
    // El colo es solo informativo (latido): con 2 s de tope y sin lanzar, no afecta a las mediciones.
    ctx.waitUntil(obtenerColo(f).then((colo) => ejecutar(env, { fetch: f, now: () => Date.now(), random, colo }))
      .then((r) => console.log(JSON.stringify({ sonda: env.ISDOWN_PROBE, ...r })))  // sin secretos
      .catch((e) => console.log(JSON.stringify({ sonda: env.ISDOWN_PROBE, error: String(e?.name ?? e) }))));
  },
};
