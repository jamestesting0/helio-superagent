import { Database } from "bun:sqlite";
import { expect, test } from "bun:test";
import { writeFileSync } from "node:fs";
import { join } from "node:path";
import { executeProof } from "./backend.ts";
import { fixture, guildFixture, laneFixture } from "./fixtures/runtime.ts";
import { object, type AdminRecord, type Section } from "./protocol.ts";
import type { Panel } from "./panels.ts";
import { render } from "./render.ts";

function listFields(records: readonly AdminRecord[], section: Section = "lanes", selected?: string) {
  const panel: Panel = { id: "a".repeat(24), actor: "22222", guild: "99999", channel: "44444",
    application: "88888", message: "77777", token: "offline", expires: 600000, revision: 1, section,
    positions: { [section]: { ids: records.map(record => record.id), filters: {}, page: 0, ...(selected ? { selected } : {}) } },
    screen: selected ? "detail" : "list", contentPage: 0, snapshot: 0 };
  return render(panel, records, { version: 1, revision: "a".repeat(64),
    values: { DORI_DISCORD_OWNER_ID: "22222" }, timing: [] }).embeds[0]?.fields;
}

test.each([
  { state: "hibernated", linked: false, execution: "missing", title: "Issue 8 Elo facts rotation", job: "issue-8", summary: "Hibernated" },
  { state: "hibernated", linked: true, execution: "missing", title: "Issue #8 Elo facts rotation", job: "issue-8", summary: "Hibernated" },
  { state: "closed", linked: true, execution: "missing", title: "PR 1 live beta QA", summary: "Closed" },
  { state: "hibernated", linked: false, execution: "missing", title: "Handle scheduled match confirmation errors", job: "issue-10", summary: "Hibernated | Issue #10" },
  { state: "hibernated", linked: false, execution: "missing", title: "Handle errors", job: "issue-10", repo: "o/r",
    summary: "Hibernated | [Issue #10](<https://github.com/o/r/issues/10>)" },
  { state: "working", linked: true, execution: "working", title: "Issue 8 Elo facts rotation", job: "issue-8", summary: "Working" },
  { state: "working", linked: false, execution: "missing", title: "Issue 8 Elo facts rotation", job: "issue-8", summary: "Working | Session not linked" },
  { state: "working", linked: true, execution: "missing", title: "Issue 8 Elo facts rotation", job: "issue-8", summary: "Working | Session missing" },
  { state: "hibernated", linked: true, execution: "working", title: "Issue 8 Elo facts rotation", job: "issue-8", summary: "Hibernated | Session working" },
  { state: "working", linked: true, execution: "unavailable", title: "Issue 8 Elo facts rotation", job: "issue-8", summary: "Working | Session unavailable" },
])("lane lists show one work status and retain meaningful session differences: $state/$execution/$linked", async row => {
  const f = laneFixture();
  if (row.repo) f.publish("11111", "a".repeat(64), { HELIO_GITHUB_REPO: row.repo });
  const saved = object(await Bun.file(f.path).json());
  writeFileSync(f.path, JSON.stringify({ ...saved, title: row.title, status: row.state,
    ...(row.job ? { job: row.job } : {}), ...(row.linked ? { pane: "fixture-pane" } : {}),
    ...(row.state === "closed" ? { closedAt: "2026-11-06T12:00:00Z" } : {}) }));
  writeFileSync(join(f.home, "bin/herdr"), `#!${process.execPath}
const args=process.argv.slice(2), status=${JSON.stringify(row.execution)};
if(status==="unavailable") process.exit(1);
console.log(JSON.stringify({result:args[1]==="process-info" ? {process_info:{foreground_processes:[]}} :
{panes:status==="missing" ? [] : [{pane_id:"fixture-pane",agent_status:status}]}}));
`, { mode: 0o700 });

  const records = (await executeProof(f.proof({ kind: "read", section: "lanes", filters: {} }))).records;

  expect(listFields(records)).toEqual([{ name: row.title, value: row.summary }]);
  expect(records[0]?.state).toBe(row.state);
});

test("same-titled historical lanes remain separate selectable records", async () => {
  const f = laneFixture();
  const saved = object(await Bun.file(f.path).json());
  for (const key of ["lane-one", "lane-two"]) writeFileSync(join(f.state, "lanes", `${key}.json`),
    JSON.stringify({ ...saved, key, title: "PR 1 live beta QA", closedAt: "2026-11-06T12:00:00Z" }));

  const records = (await executeProof(f.proof({ kind: "read", section: "lanes", filters: {} }))).records;

  expect(records.map(record => record.id).sort()).toEqual(["lane-one", "lane-two"]);
  expect(listFields(records)).toEqual([
    { name: "PR 1 live beta QA", value: "Closed" }, { name: "PR 1 live beta QA", value: "Closed" },
  ]);
});

test("trusted-user list rows avoid repeating the name but retain the user link in details", async () => {
  const f = fixture();
  f.publish("33333");
  guildFixture(true);

  const records = (await executeProof(f.proof({ kind: "read", section: "trusted", filters: {} }, "read-trusted", "22222"))).records;

  expect(listFields(records, "trusted")).toEqual([{ name: "Offline fixture user", value: "Contributor access" }]);
  expect(listFields(records, "trusted", "33333")?.find(field => field.name === "User")?.value)
    .toBe("**[Offline fixture user](<https://discord.com/users/33333?tab=wishlist>)**");
});

test("channel list rows show the policy once and retain the channel link in details", async () => {
  const f = fixture();
  guildFixture(true);

  const records = (await executeProof(f.proof({ kind: "read", section: "channels", filters: {} }))).records;

  expect(listFields(records, "channels")?.map(field => field.value)).toEqual(["Normal", "Normal"]);
  expect(records[0]?.fields?.find(field => field.name === "Channel")?.value).toBe("<#44444>");
});

test("blocked-user list rows keep the reason and source without repeating the user", async () => {
  const f = fixture();
  guildFixture(true);
  await executeProof(f.proof({ kind: "mutate", action: "blocks.add", target: "33333", expected: "",
    input: { reason: "Repeated unrelated pings" } }, "block-user", "22222"));

  const records = (await executeProof(f.proof({ kind: "read", section: "blocks", filters: {} }, "read-blocks"))).records;

  expect(listFields(records, "blocks")).toEqual([{ name: "Offline fixture user", value: "Manual | Repeated unrelated pings" }]);
  expect(listFields(records, "blocks", "33333")?.find(field => field.name === "User")?.value)
    .toBe("**[Offline fixture user](<https://discord.com/users/33333?tab=wishlist>)**");
});

test("compact lane lists retain work, session and completion evidence in the opened item", async () => {
  const f = laneFixture();
  const saved = object(await Bun.file(f.path).json());
  writeFileSync(f.path, JSON.stringify({ ...saved, status: "hibernated", pane: "fixture-pane", job: "issue-8",
    claim: { evidence: "Checks passed at the saved revision" },
    receipt: { cleanup: ["Worktree retained"], checks: [{ signal: "command verify", ok: true, detail: "Recorded verification passed" }] } }));
  writeFileSync(join(f.home, "bin/herdr"), `#!${process.execPath}\nconsole.log(JSON.stringify({result:{panes:[]}}));\n`, { mode: 0o700 });

  const record = (await executeProof(f.proof({ kind: "read", section: "lanes", target: "lane-one", filters: {} }))).records[0];

  expect(record?.fields?.find(field => field.name === "Work status")?.value).toBe("Hibernated");
  expect(record?.fields?.find(field => field.name === "Session")?.value).toBe("Missing");
  const details = record?.fields?.map(field => field.value).join("\n");
  for (const value of [saved.done, "issue-8", "Checks passed at the saved revision", "Worktree retained", "Recorded verification passed"]) {
    expect(details).toContain(String(value));
  }
});

test.each([
  { pending: false, version: "4fca092", summary: "Up to date" },
  { pending: true, version: "4fca092", summary: "Lead restart pending" },
  { pending: false, version: undefined, summary: "Version not recorded" },
])("deployment rows retain restart and missing-version notices: $pending/$version", async ({ pending, version, summary }) => {
  const f = fixture();
  writeFileSync(join(f.home, ".dori/elobot/deploy-state.json"), JSON.stringify({
    version, lead_version: version, lead_restart_pending: pending,
  }));

  const records = (await executeProof(f.proof({ kind: "read", section: "settings", filters: {} }))).records;
  const deployment = records.find(record => record.id === "deployment");

  expect(deployment?.summary).toBe(summary);
  expect(deployment?.fields?.filter(field => field.value === (version ?? "Unrecorded"))).toHaveLength(2);
});

test("active conversations exclude quiet and held topics without hiding them from review", async () => {
  const f = fixture();
  guildFixture(true);
  const read = async (state: string) => (await executeProof(f.proof({
    kind: "read", section: "conversations", filters: { state },
  }))).records.map(row => row.title);
  await read("all");
  const { Conversations, DAY_MS } = await import("../conversations/conversations.ts");
  const store = new Conversations(join(f.state, "discord-conversations.sqlite"));
  try {
    store.open("44444", "11111", "10001", "Quiet", Date.now() - 8 * DAY_MS);
    store.open("44444", "22222", "10002", "Deferred", Date.now());
    store.hold("44444", "22222", "Waiting");
    store.open("44444", "33333", "10003", "Current", Date.now());
  } finally { store.dispose(); }
  expect(await read("active")).toEqual(["Current"]);
  expect(await read("needs_review")).toEqual(["Quiet"]);
  expect(await read("on_hold")).toEqual(["Deferred"]);
});

test("owner lane details include the issue design without exposing it to channel readers or counting another lane", async () => {
  const f = laneFixture();
  f.publish("11111", "a".repeat(64), { HELIO_GITHUB_REPO: "o/r" });
  writeFileSync(f.path, JSON.stringify({ ...object(await Bun.file(f.path).json()), job: "issue-87" }));
  using db = new Database(join(f.state, "issue-updates.sqlite"));
  db.exec("CREATE TABLE architect_reviews(repo TEXT,issue INTEGER,mode,status,updated,revision,detail,result,summary,synced)");
  db.query("INSERT INTO architect_reviews VALUES ('o/r',87,'enforced','ready',1000,'abc123','Sent to worker',?,'Example',1)")
    .run(JSON.stringify({ decision: "Reuse the sort menu", impact: "Paging", verification: "Page two" }));
  const detail = async (actor: string) => (await executeProof(f.proof({
    kind: "read", section: "lanes", target: "lane-one", filters: {},
  }, "inspect", actor))).records;
  const owner = await detail("22222");
  expect(owner).toHaveLength(1);
  expect(JSON.stringify(owner)).toContain("Reuse the sort menu");
  expect(JSON.stringify(owner)).toContain("Issue updated");
  expect(JSON.stringify(await detail("11111"))).not.toContain("Reuse the sort menu");
});

test("overview explains held issue edits and shows when the conflict happened", async () => {
  const { syncWarning } = await import("./github-status.ts");
  const f = laneFixture();
  using db = new Database(join(f.state, "issue-sync.sqlite"));
  db.exec("CREATE TABLE tracked(repo,issue,last_outcome,attempted_at,failure_kind,failure_stage,review_required)");
  db.exec("INSERT INTO tracked VALUES ('o/r',17,'failed',1000,'human_edit_conflict','issue_review',1)");
  expect(syncWarning(f.state, "o/r")).toBe("https://github.com/o/r/issues/17 needs review · Description changed <t:1000:R>. Sync paused.");
});
