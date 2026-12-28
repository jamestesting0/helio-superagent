import { expect, test } from "bun:test";
import { createHash } from "node:crypto";
import { cpSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { createServer, type Socket } from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { listPanes } from "../src/panes.ts";
import { freshnessTick } from "../src/freshness.ts";
import type { Runner } from "../src/run.ts";
import { syncRegistry } from "../src/sync.ts";
import { depsFor, fakeClock, newWorld } from "./fakes.ts";

test.each([
  { label: "passive monitors", state: "waiting_background", streaming: false, expected: "idle", stopReady: true },
  { label: "paused goal", state: "waiting_human", streaming: false, expected: "blocked", stopReady: true },
  { label: "paused goal with queued input", state: "waiting_human", streaming: false, queued: 1, expected: "blocked" },
  { label: "paused goal with children", state: "waiting_human", streaming: false, children: 1, expected: "blocked" },
  { label: "paused goal with a tool running", state: "waiting_human", streaming: false, background: "eval", expected: "blocked" },
  { label: "active turn", state: "running", streaming: true, expected: "working" },
  { label: "queued input", state: "waiting_background", streaming: false, queued: 1, expected: "blocked" },
  { label: "pending child", state: "waiting_children", streaming: false, children: 1, expected: "blocked" },
  { label: "unfinished background tool", state: "waiting_background", streaming: false, background: "eval", expected: "blocked" },
  { label: "unanswered question", state: "waiting_human", streaming: false, human: "question", expected: "blocked" },
  { label: "a reused pane session", state: "waiting_background", streaming: false,
    responseSession: "22222222-2222-4222-8222-222222222222", expected: "unknown" },
  { label: "a different endpoint owner", state: "waiting_background", streaming: false, owner: 124, expected: "unknown" },
  { label: "an unknown lifecycle state", state: "unrecognized", streaming: false, expected: "unknown" },
])("a Senpi pane uses current engine activity for $label", async ({ state, streaming, expected, queued, children, background, human, responseSession, owner, stopReady }) => {
  const home = mkdtempSync(join(tmpdir(), "dori-state-"));
  const previous = process.env.HOME;
  const socket = join(home, "control.sock");
  const secret = Buffer.alloc(32, 7);
  const session = "11111111-1111-4111-8111-111111111111";
  const sessionFile = join(home, `session_${session}.jsonl`);
  const directory = join(home, ".omo/agent/rpc-host-daemon",
    createHash("sha256").update(socket).digest("hex").slice(0, 16));
  mkdirSync(directory, { recursive: true });
  writeFileSync(join(directory, "endpoint.json"), JSON.stringify({ socket, endpoint_kind: "tui" }));
  writeFileSync(join(directory, "host.pid"), JSON.stringify({ instance_id: session }));
  mkdirSync(join(directory, "generations", session), { recursive: true });
  writeFileSync(join(directory, "generations", session, "host.pid"), JSON.stringify({ pid: owner ?? 123 }));
  writeFileSync(`${socket}.secret`, secret, { mode: 0o600 });
  // A new sandbox can reuse a PID while an older, disconnected endpoint remains on disk.
  const stale = join(directory, "..", "0123456789abcdef");
  cpSync(directory, stale, { recursive: true });
  writeFileSync(join(stale, "endpoint.json"), JSON.stringify({ socket: socket + ".old", endpoint_kind: "tui" }));
  writeFileSync(socket + ".old.secret", secret, { mode: 0o600 });
  const connections = new Set<Socket>();
  const server = createServer(connection => {
    connections.add(connection);
    connection.once("close", () => connections.delete(connection));
    let input = Buffer.alloc(0);
    connection.on("data", chunk => {
      input = Buffer.concat([input, typeof chunk === "string" ? Buffer.from(chunk) : chunk]);
      if (input.length < 32 || !input.subarray(32).includes(10)) return;
      if (!input.subarray(0, 32).equals(secret)) { connection.destroy(); return; }
      const request = JSON.parse(input.subarray(32).toString());
      connection.write(JSON.stringify({ id: request.id, type: "response", command: "get_state", success: true,
        data: { sessionId: responseSession ?? session,
          sessionFile: responseSession ? join(home, `session_${responseSession}.jsonl`) : sessionFile,
          isStreaming: streaming, isCompacting: false, pendingMessageCount: queued ?? 0,
          lifecycle: { state, seq: 1, since: "2026-11-01T00:00:00Z", restoring: false, persisted: true,
            waitingOn: { children: children ?? 0, background: [{ source: background ?? "terminal-monitors", activeCount: 1 }],
              human: state === "waiting_human" ? [{ kind: human ?? "goal_paused" }] : [] } } } }) + "\n");
    });
  });
  const run: Runner = async argv => ({ code: 0, err: "", out: argv[0] === "ps" ?
    `123 122 bun /senpi/dist/bundle/cli.js --session ${sessionFile}` : JSON.stringify({ result:
    argv[2] === "list" ? { panes: [{ pane_id: "worker", workspace_id: "w", agent: "pi", agent_status: "working" }] } :
      { process_info: { shell_pid: 122, foreground_processes: [{ pid: 123, argv: ["bun", "/senpi/dist/bundle/cli.js", "--session", sessionFile] }] } } }) });
  try {
    await new Promise<void>(resolve => server.listen(socket, resolve));
    process.env.HOME = home;
    expect(await listPanes(run)).toMatchObject([{ agent_status: expected,
      ...(expected === "unknown" ? {} : { execution: { stopReady: stopReady ?? false } }) }]);
    if (state === "waiting_background" && expected === "idle") {
      const deps = { ...depsFor(newWorld(), fakeClock(0), home), run };
      await deps.registry.write({ key: "owned", title: "owned", pane: "worker", thread: "none",
        brief: "/b", done: "file /b", openedAt: new Date(0).toISOString(), session });
      const observed = await syncRegistry(deps, false);
      expect(observed.drift).toEqual([]);
      expect(observed.rows[0]).toMatchObject({ status: "working",
        execution: { status: "idle", id: session, session: sessionFile } });
      expect((await deps.registry.read("owned"))?.session).toBe(session);
    }
    if (state === "waiting_human" && human === undefined) {
      const deps = { ...depsFor(newWorld(), fakeClock(0), home), run };
      await deps.registry.write({ key: "paused", title: "paused", pane: "worker", thread: "none",
        brief: "/b", done: "file /b", openedAt: new Date(0).toISOString(), session,
        status: "paused", pausedSeenWorking: true, lastFreshnessNote: "working-while-paused" });
      expect(await freshnessTick(deps, home)).toEqual([]);
      expect(await freshnessTick(deps, home)).toEqual([]);
      expect(await deps.registry.read("paused")).toMatchObject({ status: "paused" });
      expect((await deps.registry.read("paused"))?.lastFreshnessNote).toBeUndefined();
    }
  } finally {
    if (previous === undefined) delete process.env.HOME; else process.env.HOME = previous;
    for (const connection of connections) connection.destroy();
    await new Promise<void>((resolve, reject) => server.close(error => error ? reject(error) : resolve()));
    rmSync(home, { recursive: true, force: true });
  }
});

test.each([
  { label: "no host records", hosts: false, expected: "free" },
  { label: "a live host serving the session", expected: "running" },
  { label: "a live host serving the session by file path", byPath: true, expected: "running" },
  { label: "a live host serving another session", served: "22222222-2222-4222-8222-222222222222", expected: "free" },
  { label: "an exited host", pid: 999_999_999, expected: "free" },
  { label: "a live host with no listening socket", listen: false, expected: "free" },
  { label: "a live host that refuses observation", refuse: true, expected: "unknown" },
])("whether a lane's session still runs is read from every omo host record: $label", async (
  { hosts, served, pid, listen, refuse, byPath, expected }) => {
  const { sessionHostState } = await import("../src/session-state.ts");
  const agent = mkdtempSync(join(tmpdir(), "dori-hosts-"));
  const previous = process.env.PI_CODING_AGENT_DIR;
  const session = "11111111-1111-4111-8111-111111111111";
  const socket = join(agent, "control.sock");
  const secret = Buffer.alloc(32, 7);
  const server = createServer(connection => connection.on("data", chunk => {
    const request = JSON.parse(Buffer.from(chunk).subarray(32).toString());
    const id = served ?? session;
    connection.end(JSON.stringify({ id: request.id, success: !refuse,
      data: { sessionId: id, sessionFile: join(agent, `2026-12-06_${id}.jsonl`) } }) + "\n");
  }));
  try {
    if (hosts !== false) {
      const directory = join(agent, "rpc-host-daemon", "0123456789abcdef");
      mkdirSync(join(directory, "generations", "instance"), { recursive: true });
      writeFileSync(join(directory, "endpoint.json"), JSON.stringify({ socket, endpoint_kind: "tui" }));
      writeFileSync(join(directory, "host.pid"), JSON.stringify({ instance_id: "instance" }));
      writeFileSync(join(directory, "generations", "instance", "host.pid"), JSON.stringify({ pid: pid ?? process.pid }));
      writeFileSync(`${socket}.secret`, secret, { mode: 0o600 });
      if (listen !== false) await new Promise<void>(resolve => server.listen(socket, resolve));
    }
    process.env.PI_CODING_AGENT_DIR = agent;
    expect(await sessionHostState(byPath ? join(agent, `2026-12-06_${session}.jsonl`) : session)).toBe(expected);
  } finally {
    if (previous === undefined) delete process.env.PI_CODING_AGENT_DIR; else process.env.PI_CODING_AGENT_DIR = previous;
    if (server.listening) await new Promise<void>(resolve => server.close(() => resolve()));
    rmSync(agent, { recursive: true, force: true });
  }
});

test("standalone omo foreground process is matched while bundled helper children and CLI subcommands are ignored", async () => {
  const home = mkdtempSync(join(tmpdir(), "dori-standalone-"));
  const previous = process.env.HOME;
  const socket = join(home, "control.sock");
  const secret = Buffer.alloc(32, 9);
  const session = "33333333-3333-4333-8333-333333333333";
  const sessionFile = join(home, `session_${session}.jsonl`);
  const directory = join(home, ".omo/agent/rpc-host-daemon",
    createHash("sha256").update(socket).digest("hex").slice(0, 16));
  mkdirSync(join(directory, "generations", session), { recursive: true });
  writeFileSync(join(directory, "endpoint.json"), JSON.stringify({ socket, endpoint_kind: "tui" }));
  writeFileSync(join(directory, "host.pid"), JSON.stringify({ instance_id: session }));
  writeFileSync(join(directory, "generations", session, "host.pid"), JSON.stringify({ pid: 200 }));
  writeFileSync(`${socket}.secret`, secret, { mode: 0o600 });
  const server = createServer(connection => connection.on("data", chunk => {
    const request = JSON.parse(Buffer.from(chunk).subarray(32).toString());
    connection.end(JSON.stringify({ id: request.id, type: "response", command: "get_state", success: true,
      data: { sessionId: session, sessionFile, isStreaming: false, isCompacting: false, pendingMessageCount: 0,
        lifecycle: { state: "waiting_background", seq: 2, since: "2026-12-28T00:00:00Z", restoring: false, persisted: true,
          waitingOn: { children: 0, background: [{ source: "terminal-monitors", activeCount: 1 }], human: [] } } } }) + "\n");
  }));
  const runWith = (foreground: unknown[]): Runner => async argv => ({ code: 0, err: "", out: JSON.stringify({ result:
    argv[2] === "list" ? { panes: [{ pane_id: "worker", workspace_id: "w", agent: "pi", agent_status: "idle" }] } :
      { process_info: { shell_pid: 199, foreground_processes: foreground } } }) });
  try {
    await new Promise<void>(resolve => server.listen(socket, resolve));
    process.env.HOME = home;
    const standalone = await listPanes(runWith([
      { pid: 200, argv: ["/home/james/.omo/binary-runtime/5.1.201/omo", "--session-id", session, "--no-ask-user"] },
      { pid: 201, argv: ["/home/james/.omo/binary-runtime/5.1.201/omo", "/home/james/.omo/binary-runtime/5.1.201/plugin/runtime/ast-grep-mcp/cli.js", "mcp"] },
      { pid: 202, argv: ["/home/james/.omo/binary-runtime/5.1.201/omo", "__device-service-bootstrap", "--json"] },
      { pid: 203, argv: ["/home/james/.omo/binary-runtime/5.1.201/omo", "-e", "lookup"] },
    ]));
    expect(standalone).toMatchObject([{ agent_status: "idle", execution: { status: "idle", id: session, pid: 200, stopReady: true } }]);

    const nonSession = await listPanes(runWith([
      { pid: 204, argv: ["/home/james/.local/bin/omo", "doctor"] },
    ]));
    expect(nonSession[0]?.execution).toBeUndefined();
  } finally {
    if (previous === undefined) delete process.env.HOME; else process.env.HOME = previous;
    await new Promise<void>(resolve => server.close(() => resolve()));
    rmSync(home, { recursive: true, force: true });
  }
});
