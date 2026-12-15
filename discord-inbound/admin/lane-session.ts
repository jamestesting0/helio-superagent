import { readFile } from "node:fs/promises";
import { homedir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { AdminError, object, text } from "./protocol.ts";

// The launcher may leave its original home shell next to the lead tab.
export function defaultShell(pane: Record<string, unknown>, info: Record<string, unknown>, home: string, children: string): string | undefined {
  const processes = info.foreground_processes;
  if (typeof pane.pane_id !== "string" || !/^w\d+:p1$/.test(pane.pane_id) ||
      pane.tab_id !== pane.pane_id.replace(":p1", ":t1") || pane.focused !== false || pane.cwd !== home ||
      !Number.isSafeInteger(pane.revision) || info.pane_id !== pane.pane_id || children.trim() ||
      !Array.isArray(processes) || processes.length !== 1) return;
  const shell = object(processes[0]);
  if (shell.pid === info.shell_pid && Number.isSafeInteger(shell.pid) && shell.cwd === home &&
      Array.isArray(shell.argv) && shell.argv.length === 1 && shell.argv[0] === "/bin/bash") {
    return `${pane.pane_id}:${shell.pid}:${pane.revision}`;
  }
}

async function runHerdr(argv: readonly string[]) {
  const child = Bun.spawn([...argv], { env: { ...process.env, HERDR_SESSION: "elobot" },
    stdin: "ignore", stdout: "pipe", stderr: "pipe", timeout: 8000 });
  const [out, err, code] = await Promise.all([new Response(child.stdout).text(),
    new Response(child.stderr).text(), child.exited]);
  return { out, err, code };
}

export async function listHerdrPanes(): Promise<readonly Record<string, unknown>[]> {
  const reply = await runHerdr(["herdr", "pane", "list"]);
  if (reply.code !== 0) throw new AdminError("unavailable", "The lane session state is unavailable");
  const panes = object(object(JSON.parse(reply.out)).result).panes;
  if (!Array.isArray(panes)) throw new AdminError("unavailable", "The lane session registry is unreadable");
  return panes.map(object);
}

export async function laneObservation(pane: string, strict = false,
  prefetchedPanes?: readonly Record<string, unknown>[]): Promise<{ readonly status: string; readonly version?: string; readonly reason?: string }> {
  const run = runHerdr;
  const panes = prefetchedPanes ?? await listHerdrPanes();
  let companion = "";
  if (strict && panes.length !== 1) {
    const extra = panes.find(value => value.pane_id !== pane);
    if (panes.length !== 2 || !extra || typeof extra.pane_id !== "string") return { status: "extra-panes" };
    const result = await run(["herdr", "pane", "process-info", "--pane", extra.pane_id]);
    if (result.code !== 0) return { status: "extra-panes" };
    const info = object(object(object(JSON.parse(result.out)).result).process_info);
    const pid = info.shell_pid;
    if (!Number.isSafeInteger(pid)) return { status: "extra-panes" };
    const children = await readFile(`/proc/${pid}/task/${pid}/children`, "utf8");
    const shell = defaultShell(extra, info, process.env.HOME ?? homedir(), children);
    if (!shell) return { status: "extra-panes" };
    companion = ":" + shell;
  }
  const current = panes.find(value => value.pane_id === pane);
  if (!current) return { status: "missing", reason: "No linked process" };
  const path = join(process.env.HOME ?? homedir(), ".dori/elobot/vendor/dori-mode/scripts/src/session-state.ts");
  const module = object(await import(pathToFileURL(path).href));
  if (typeof module.paneExecution !== "function") throw new AdminError("unavailable", "The session observer is unavailable");
  const observed: unknown = await module.paneExecution(run, pane);
  if (observed !== undefined) {
    const execution = object(observed);
    if (execution.status === "unknown") throw new AdminError("unavailable", "Current session execution could not be verified");
    return { status: text(execution.status, 100), ...(typeof execution.version === "string" ? { version: execution.version + companion } : {}),
      ...(typeof execution.reason === "string" ? { reason: text(execution.reason, 2000) } : {}) };
  }
  if (strict) return { status: "unknown" };
  return { status: text(current.agent_status, 100), reason: "Herdr process observation" };
}

export async function laneSession(pane: string): Promise<string> {
  return (await laneObservation(pane)).status;
}
