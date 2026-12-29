import { Database } from "bun:sqlite";
import { chmodSync, mkdirSync } from "node:fs";
import { dirname } from "node:path";

export function openWal(path: string, busyMs: number): Database {
  mkdirSync(dirname(path), { recursive: true, mode: 0o700 });
  const db = new Database(path, { create: true });
  try {
    chmodSync(path, 0o600);
    db.exec(`PRAGMA busy_timeout=${busyMs}`);
    // Concurrent first openers can get SQLITE_BUSY before the busy handler runs.
    const deadline = Date.now() + 5000;
    for (;;) {
      try { db.exec("PRAGMA journal_mode=WAL"); break; }
      catch (error) {
        if ((error as { code?: string })?.code !== "SQLITE_BUSY" || Date.now() >= deadline) throw error;
        Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 25);
      }
    }
    db.exec("PRAGMA synchronous=FULL");
    return db;
  } catch (error) { db.close(); throw error; }
}

/** Publish a version only after every table owned by the store is ready. */
export function migrate(db: Database, target: number, upgrade: () => void): void {
  const version = () => db.query<{ user_version: number }, []>("PRAGMA user_version").get()!.user_version;
  if (version() >= target) return;
  db.transaction(() => {
    if (version() >= target) return;
    upgrade();
    db.exec(`PRAGMA user_version=${target}`);
  }).immediate();
}
