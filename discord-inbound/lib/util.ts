import { readFileSync } from "node:fs";

export function startTicks(pid: number | "self" = "self"): string {
  const ticks = readFileSync(`/proc/${pid}/stat`, "utf8").split(") ").at(-1)?.split(" ")[19];
  if (!ticks) throw new TypeError("Process identity is unavailable");
  return ticks;
}

export function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** Bound live reads and retained pages. Callers apply results in input order. */
export async function* readBatches<T, R>(items: readonly T[], read: (item: T) => Promise<R>) {
  for (let i = 0; i < items.length; i += 4) {
    const batch = items.slice(i, i + 4);
    const results = await Promise.allSettled(batch.map(read));
    for (const [index, result] of results.entries()) {
      yield { item: batch[index]!, value() {
        if (result.status === "rejected") throw result.reason;
        return result.value;
      } };
    }
  }
}
