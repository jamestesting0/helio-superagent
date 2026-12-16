import { Database } from "bun:sqlite";
import { existsSync } from "node:fs";
import { join } from "node:path";
import { AdminError, object, type RuntimeResult } from "./protocol.ts";

export function syncWarning(state: string, repo: string): string | undefined {
  const path = join(state, "issue-sync.sqlite");
  if (!existsSync(path)) return undefined;
  using db = new Database(path, { readonly: true });
  const columns = db.query<{ name: string }, []>("PRAGMA table_info(tracked)").all().map(row => row.name);
  if (!columns.includes("last_outcome")) return "GitHub synchronization has no durable outcome history.";
  const row = db.query<{ issue: number; last_outcome: string; attempted_at: number;
    failure_kind?: string; failure_stage?: string; review_required?: number }, [string]>(
    "SELECT * FROM tracked WHERE repo=? AND last_outcome IN ('failed','partial','uncertain') ORDER BY attempted_at DESC,issue LIMIT 1").get(repo);
  if (!row) return undefined;
  const url = `https://github.com/${repo}/issues/${row.issue}`;
  const when = row.attempted_at ? ` <t:${row.attempted_at}:R>` : "";
  if (row.review_required) {
    const reason = row.failure_kind === "human_edit_conflict" && row.failure_stage === "issue_review" ?
      "Description changed" : "Review required";
    return `${url} needs review · ${reason}${when}. Sync paused.`;
  }
  const status = row.last_outcome === "failed" ? "failed" : row.last_outcome === "partial" ? "partially completed" : "could not be verified";
  return `${url} sync ${status}${when}. Helio will retry.`;
}

export async function probeGithub(home: string): Promise<RuntimeResult> {
  const child = Bun.spawn(["python3", join(home, "helio-agent/scripts/helio_github_status.py"), "--json"], {
    env: process.env, stdin: "ignore", stdout: "pipe", stderr: "pipe", timeout: 60_000,
  });
  const [output, error, code] = await Promise.all([new Response(child.stdout).text(), new Response(child.stderr).text(), child.exited]);
  if (code !== 0) throw new AdminError("unavailable", error.slice(-300) || "GitHub diagnostics are unavailable");
  const data = object(JSON.parse(output));
  const fields = Object.entries(data).map(([name, value]) => ({ name, value: typeof value === "string" ? value : JSON.stringify(value) }));
  return { records: [{ id: "github", title: "GitHub", summary: "Read-only isolated-runtime observation",
    revision: String(Date.now()), fields }] };
}

interface Review {
  issue: number;
  mode: string;
  status: string;
  updated: number;
  revision: string;
  detail: string;
  result: string;
  summary: string;
  synced: number;
}

const reviewNames: Record<string, string> = {
  designing: "Designing", queued: "Queued", needs_evidence: "Needs evidence", needs_decision: "Needs decision",
  unavailable: "Unavailable", handoff: "Starting worker", dispatch_failed: "Launch failed", ready: "Ready",
  waiting: "Waiting for patch", superseded: "Superseded", cancelled: "Cancelled",
};

// Private design evidence is available only in the owner's panel, never in the lane action list.
export function architectStatus(state: string, repo: string, issue?: string) {
  const path = join(state, "issue-updates.sqlite");
  if (!existsSync(path)) return [];
  using db = new Database(path, { readonly: true });
  if (!db.query("SELECT 1 FROM sqlite_master WHERE name='architect_reviews'").get()) return [];
  const query = issue ? "issue=? ORDER BY updated DESC LIMIT 2" :
    "((status NOT IN ('ready','cancelled','superseded') AND mode!='advisory') OR status IN ('queued','designing')) ORDER BY updated DESC LIMIT 3";
  const reviews = db.query<Review, [string] | [string, string]>(
    "SELECT issue,mode,status,updated,revision,detail,result,summary,synced FROM architect_reviews WHERE repo=? AND " + query
  ).all(...(issue ? [repo, issue] as const : [repo] as const));
  return reviews.flatMap(row => {
    const title = row.mode === "requested" ? "Requested review" : row.mode === "advisory" ? "Architect · Pilot" : "Architect";
    const status = reviewNames[row.status] ?? "Unknown";
    const info = [status, row.revision.slice(0, 8), `<t:${Math.floor(row.updated)}:R>`].filter(Boolean).join(" · ");
    if (!issue) return [{ name: `${title} · #${row.issue}`, value: info }];
    const result = object(JSON.parse(row.result));
    const sync = row.summary ? row.synced ? "Issue updated" : "Issue update pending" : "";
    const fields = [{ name: title, value: [info, [row.detail, sync].filter(Boolean).join(" · ")].filter(Boolean).join("\n") }];
    for (const [label, key] of [["Decision", "decision"], ["Impact", "impact"], ["Verification", "verification"]] as const) {
      const value = result[key];
      if (typeof value === "string" && value) fields.push({ name: label, value });
    }
    return fields;
  });
}
