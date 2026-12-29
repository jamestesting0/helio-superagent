import { Database } from "bun:sqlite";
import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { readLanes } from "./lane-records.ts";
import { laneObservation } from "./lane-session.ts";

// This probe runs unprivileged in the existing workspace. Missing required stores fail closed.
export function blocker(state: string): string | undefined {
  const ready = JSON.parse(readFileSync(join(state, "intake-readiness.json"), "utf8"));
  if (ready.phase !== "ready" || !Number.isSafeInteger(ready.pid) ||
      readFileSync(`/proc/${ready.pid}/stat`, "utf8").split(") ").at(-1)?.split(" ")[19] !== ready.start_ticks) return "intake";
  const queue = join(state, "launch-queue.json");
  if (existsSync(queue)) {
    const jobs: unknown = JSON.parse(readFileSync(queue, "utf8"));
    if (!Array.isArray(jobs) || jobs.length) return "jobs";
  }
  if (readLanes(state, "", undefined, false).some(({ record }) => !["closed", "hibernated"].includes(record.state ?? ""))) return "workers";
  const checks = [
    ["discord-delivery", "delivery WHERE stream='inbound' AND payload IS NOT NULL", "inbound"],
    ["discord-delivery", "inbound_gaps WHERE acknowledged_at IS NULL", "gaps"],
    ["discord-conversations", "working WHERE closed_at IS NULL AND claimed_at IS NOT NULL", "claims"],
    ["discord-conversations", "followups WHERE status!='done'", "followups"],
    ["discord-questions", "questions WHERE status NOT IN ('done','cancelled','expired','withdrawn')", "questions"],
    ["discord-prompts", "prompts WHERE status NOT IN ('cancelled','expired','superseded','lapsed','used')", "approvals"],
    ["reply-sends", "reply_sends WHERE state!='sent'", "replies"],
    ["reply-sends", "reply_settlements WHERE delivered=0 OR outcomes IS NULL", "replies"],
    ["obligations", "obligations WHERE active=1 AND settled=0", "obligations"],
    ["merge-trains", "trains WHERE status NOT IN ('done','cancelled','expired','blocked')", "trains"],
    ["issue-updates", "pr_waits WHERE coalesce(json_extract(data, '$.status'),'')!='settled'", "pull-requests"],
  ] as const;
  for (const [file, query, reason] of checks) {
    const path = join(state, file + ".sqlite");
    if (!file.startsWith("discord-") && !existsSync(path)) continue;
    const db = new Database(path, { readonly: true });
    try {
      if (file === "issue-updates") {
        if (db.query("SELECT 1 FROM sqlite_master WHERE name='architect_reviews'").get() &&
            db.query("SELECT 1 FROM architect_reviews WHERE status IN ('queued','designing','handoff') LIMIT 1").get()) return "architect";
        if (!db.query("SELECT 1 FROM sqlite_master WHERE name='pr_waits'").get()) continue;
      }
      if (db.query("SELECT 1 FROM " + query + " LIMIT 1").get()) return reason;
    } finally { db.close(); }
  }
}

if (import.meta.main) {
  const state = join(process.env.HOME!, ".dori/elobot/state");
  const session = await laneObservation(process.argv[2]!, true);
  const reason = session.status === "idle" && session.version ? blocker(state) : "session";
  console.log(JSON.stringify({ reason, version: session.version }));
}
