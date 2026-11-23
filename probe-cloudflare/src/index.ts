// Punto de entrada del Worker: solo el cron. No hay manejador HTTP, así que nadie desde Internet
// puede invocarlo ni gastar su cuota.
import { ejecutar, type Env } from "./probe.ts";

interface ScheduledController { cron: string; scheduledTime: number }
interface ExecutionContext { waitUntil(p: Promise<unknown>): void }

export default {
  async scheduled(_controller: ScheduledController, env: Env, ctx: ExecutionContext): Promise<void> {
    const random = () => crypto.randomUUID().replaceAll("-", "");
    ctx.waitUntil(ejecutar(env, { fetch: (input, init) => fetch(input, init), now: () => Date.now(), random })
      .then((r) => console.log(JSON.stringify({ sonda: env.ISDOWN_PROBE, ...r })))  // sin secretos
      .catch((e) => console.log(JSON.stringify({ sonda: env.ISDOWN_PROBE, error: String(e?.name ?? e) }))));
  },
};
