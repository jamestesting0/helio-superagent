import { expect, test } from "bun:test";
import { Database } from "bun:sqlite";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { blocker } from "./idle.ts";
import { Conversations } from "../conversations/conversations.ts";
import { Delivery } from "../delivery/delivery.ts";

test("sleep requires verified intake, empty queues and no pending follow-ups", () => {
  const state = mkdtempSync(join(tmpdir(), "idle-probe-"));
  try {
    const receipt = join(state, "intake-readiness.json");
    writeFileSync(receipt, JSON.stringify({ phase: "starting" }));
    expect(blocker(state)).toBe("intake");
    writeFileSync(receipt, JSON.stringify({ phase: "ready", pid: process.pid,
      start_ticks: readFileSync("/proc/self/stat", "utf8").split(") ").at(-1)!.split(" ")[19] }));
    const db = (name: string, sql: string) => {
      const connection = new Database(join(state, name + ".sqlite"));
      try { connection.exec(sql); } finally { connection.close(); }
    };
    new Delivery(join(state, "discord-delivery.sqlite")).close();
    new Conversations(join(state, "discord-conversations.sqlite")).dispose();
    db("discord-prompts", "CREATE TABLE prompts(status TEXT)");
    db("discord-questions", "CREATE TABLE questions(status TEXT)");
    expect(blocker(state)).toBeUndefined();
    db("issue-updates", "CREATE TABLE architect_reviews(status TEXT); INSERT INTO architect_reviews VALUES ('designing')");
    expect(blocker(state)).toBe("architect");
    db("issue-updates", "UPDATE architect_reviews SET status='needs_decision'");
    expect(blocker(state)).toBeUndefined();
    db("discord-conversations", "INSERT INTO followups(repo,issue,anchor_message_id,status,created_at) VALUES ('r',1,'10','open',1)");
    expect(blocker(state)).toBe("followups");
    db("discord-delivery", "INSERT INTO delivery(stream,id,payload) VALUES ('inbound','1','{}')");
    expect(blocker(state)).toBe("inbound");
  } finally { rmSync(state, { recursive: true, force: true }); }
});

test("only the untouched default shell with no jobs can accompany a sleeping lead", async () => {
  const { defaultShell } = await import("./lane-session.ts");
  const pane = { pane_id: "w7:p1", tab_id: "w7:t1", cwd: "/home/james", focused: false, revision: 3 };
  const shell = { pid: 31, argv: ["/bin/bash"], cwd: "/home/james" };
  const info = { shell_pid: 31, pane_id: pane.pane_id, foreground_processes: [shell] };
  expect(defaultShell(pane, info, "/home/james", "")).toBe("w7:p1:31:3");
  expect(defaultShell(pane, info, "/home/james", "42")).toBeUndefined();
  expect(defaultShell({ ...pane, focused: true }, info, "/home/james", "")).toBeUndefined();
  expect(defaultShell({ ...pane, tab_id: "w7:t2" }, info, "/home/james", "")).toBeUndefined();
  expect(defaultShell(pane, { ...info, foreground_processes: [{ ...shell, pid: 42 }] }, "/home/james", "")).toBeUndefined();
});
