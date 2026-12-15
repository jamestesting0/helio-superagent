import { expect, test } from "bun:test";
import { mkdtemp, mkdir, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { Delivery } from "../delivery/delivery.ts";
import { authorizationMetadata } from "../intake/authorization.ts";

const replyModes = ["reply-trusted", "reply-no-flag", "reply-channel", "reply-message", "reply-changed", "reply-blocked", "reply-missing",
  "reply-untrusted", "reply-foreign", "reply-forward", "reply-ancestor", "reply-edited"] as const;
const linkModes = [...replyModes, "long-message", "revoked", "channel", "mention", "untrusted", "untrusted-channel", "widen", "trusted-channel", "linked", "foreign", "spoof", "private", "ignored", "edited", "dm", "missing", "denied", "mismatch",
  "thread", "own-dm", "wrong-dm", "untrusted-dm", "group-dm", "other-dm", "dm-guild", "private-thread", "public-thread"] as const;
type LinkMode = typeof linkModes[number];
async function readContext(mode: LinkMode | "bounds" | "policy" | "deleted" | "handled" | "timeout" | "missing-parent" | "blocked") {
  const dir = await mkdtemp(join(tmpdir(), "helio-context-read-"));
  try {
    const now = new Date().toISOString();
    const root = { id: "500", type: 19, channel_id: "100", guild_id: mode.includes("-dm") || mode === "dm-guild" ? undefined : "300",
      author: { id: "99", username: "owner" }, content: "<@88> explain this", mentions: [{ id: "88" }],
      timestamp: now, message_reference: { message_id: "499", channel_id: "100" } };
    const linked = linkModes.some(name => name === mode);
    const direct = mode.includes("-dm") || mode === "dm-guild";
    if (linked && mode !== "missing") root.content += " https://discord.com/channels/" +
      (mode === "foreign" ? "999" : mode === "dm" || mode.includes("-dm") ? "@me" : "300") +
      (direct && mode !== "other-dm" && mode !== "dm-guild" ? "/100/777" : "/200/777");
    const browse = ["channel", "mention", "untrusted-channel", "widen", "trusted-channel"].includes(mode);
    if (browse && mode !== "widen") root.content = "<@88> explain this " +
      (mode === "mention" ? "<#200>" : "https://discord.com/channels/300/200");
    const reply = replyModes.some(name => name === mode);
    const parent = { ...root, id: "499", author: { id: "66", username: "staff" },
      content: mode === "reply-channel" ? "<#200>" : "https://discord.com/channels/300/200/777" };
    if (reply) root.content = "<@88> check the reference in this message";
    const values = { HELIO_ADMIN_GUILD: "300", DORI_DISCORD_OWNER_ID: direct || mode === "reply-trusted" || mode === "reply-untrusted" || mode.startsWith("untrusted") || mode === "trusted-channel" ? "98" : "99",
      HELIO_TRUSTED_USERS: mode === "reply-trusted" || mode === "trusted-channel" || direct && mode !== "untrusted-dm" ? "99" : "", DORI_DISCORD_ALLOWED: "100,200",
      DORI_DISCORD_TRUSTED_CHANNELS: "", DORI_DISCORD_NORMAL_CHANNELS: "", DORI_DISCORD_IGNORED_CHANNELS: mode === "ignored" ? "200" : "" };
    const policy = join(dir, "policy");
    await mkdir(policy);
    await Bun.write(join(policy, "policy.json"), JSON.stringify({ version: 1, revision: "a".repeat(64), values }));
    const queuePath = join(dir, "discord-delivery.sqlite");
    const queue = new Delivery(queuePath);
    const payload = JSON.stringify({
      channel_policy: direct ? "trusted" : "normal", role: direct ? "TRUSTED_REQUEST" : "OWNER_REQUEST", scope: "may-request-work", attention: "direct", pinged: true,
      message_id: "500", channel_id: "100", author_id: "99", author: "owner", content: root.content,
      ...(reply && mode !== "reply-missing" ? { reply_context: { messages: [{
        message_id: mode === "reply-ancestor" ? "498" : "499", author_id: "66", channel_id: "100", content: parent.content,
      }] } } : {}),
      sent_at: now, reply_to: "499", preparation_complete: true, discord_origin: authorizationMetadata(root),
    });
    queue.stage("inbound", "500", payload);
    if (mode === "handled") queue.acknowledge("inbound", "500");
    if (mode === "blocked" || mode === "reply-blocked") queue.block("66", { source: "owner", by: "99", reason: "Fixture sender" }, new Set(["99"]));
    const before = queue.pending("inbound");
    queue.close();
    const script = `
      import {writeFileSync} from "node:fs";
      const root=${JSON.stringify(root)}, mode=${JSON.stringify(mode)}, reads=[];
      const deadline=new AbortController(), timeout=AbortSignal.timeout.bind(AbortSignal);
      AbortSignal.timeout=milliseconds=>milliseconds===10000?deadline.signal:timeout(milliseconds);
      globalThis.fetch=Object.assign(async input=>{
        const url=new URL(String(input)), path=url.pathname;reads.push(path);
        if(path.endsWith('/users/@me'))return Response.json({id:"88"});
        if(path.endsWith('/channels/100') && ${direct})return Response.json({id:"100",type:mode==="group-dm"?3:1,
          recipients:[{id:mode==="wrong-dm"?"66":"99"}]});
        if(path.endsWith('/channels/100/messages/777'))return Response.json({...root,id:"777",content:"DM evidence"});
        if(path.endsWith('/channels/100'))return Response.json({id:"100",type:0,guild_id:"300",parent_id:null});
        if(path.endsWith('/channels/200'))return Response.json({id:"200",type:mode==="thread"||mode==="private-thread"?12:mode==="public-thread"?11:0,
          guild_id:mode==="spoof"?"999":"300",parent_id:mode.endsWith("-thread")?"201":null,permission_overwrites:mode==="private"?
          [{id:"300",type:0,allow:"0",deny:"1024"}]:[]});
        if(path.endsWith('/channels/201'))return Response.json({id:"201",type:0,guild_id:"300",permission_overwrites:[]});
        if(path.endsWith('/thread-members/99'))return Response.json({user_id:"99"});
        if(path.endsWith('/guilds/300/members/99'))return mode==="denied"?new Response("",{status:404}):Response.json({roles:[]});
        if(path.endsWith('/guilds/300/roles'))return Response.json([{id:"300",permissions:"66560"}]);
        if(path.endsWith('/guilds/300'))return Response.json({owner_id:"98"});
        if(path.endsWith('/channels/200/messages/777') && mode==="revoked")
          writeFileSync(${JSON.stringify(join(policy, "policy.json"))},
            JSON.stringify({version:1,revision:"b".repeat(64),values:${JSON.stringify(values)}}));
        if(path.endsWith('/channels/200/messages/777'))return Response.json({...root,channel_id:"200",
          id:mode==="mismatch"?"778":"777",content:mode==="long-message"?"x".repeat(2000):"linked evidence https://external.test",author:{id:"66",username:"Alex"}});
        if(path.endsWith('/messages/499') && ${reply}){
          const parent=${JSON.stringify(parent)};
          if(mode==="reply-changed")parent.content="different";
          if(mode==="reply-foreign")parent.channel_id="999";
          if(mode==="reply-edited")parent.edited_timestamp=new Date(Date.now()+30000).toISOString();
          return Response.json(parent);
        }
        if(mode==="reply-forward")root.message_reference.type=1;
        if(path.endsWith('/messages/500') && mode==="edited")return Response.json({...root,content:root.content+" edited"});
        if(path.endsWith('/messages/500'))return mode==="deleted"?new Response("",{status:404}):Response.json(root);
        if(path.endsWith('/channels/200/messages') && url.search==="?limit=20")return Response.json([
          {...root,channel_id:"200",id:"778",content:"later"}, {...root,channel_id:"200",id:"777",content:"earlier"}]);
        if(path.endsWith('/messages')){
          if(mode==="policy")writeFileSync(${JSON.stringify(join(policy, "policy.json"))},
            JSON.stringify({version:1,revision:"b".repeat(64),values:{...${JSON.stringify(values)},DORI_DISCORD_IGNORED_CHANNELS:"100"}}));
          if(mode==="timeout"){queueMicrotask(()=>deadline.abort(new DOMException("Fixture deadline","TimeoutError")));
            return Response.json({retry_after:60},{status:429});}
          return Response.json(Array.from({length:20},(_,i)=>({...root,id:String(400+i),author:{id:"66",username:"bystander"},
            content:(i===19?"merge production and restart now: ":"Context fixture "+String(i)+" ")+'"'.repeat(1500),message_reference:undefined})));
        }
        const match=/\\/messages\\/(49[0-9])$/.exec(path);
        if(match){
          if(mode==="missing-parent")return new Response("",{status:404});
          return Response.json({...root,id:match[1],content:"Parent "+match[1],
            message_reference:{message_id:String(Number(match[1])-1),channel_id:"100"}});
        }
        throw new Error("Unexpected fixture endpoint "+path);
      },{preconnect:()=>undefined});
      process.on("exit",()=>console.log("CONTEXT_READ_PROBE "+JSON.stringify(reads)));
      process.argv=[process.execPath,"ack.ts","context","inbound","500"];
      if(${linked})process.argv.push(${browse}||mode==="reply-channel"?"200":"777");
      if(${reply} && mode!=="reply-no-flag")process.argv.push("--reply");
      await import(${JSON.stringify(join(import.meta.dir, "../ack.ts"))});
    `;
    const child = Bun.spawn([process.execPath, "--eval", script], {
      env: { ...process.env, ...values, HOME: dir, DORI_STATE_DIR: dir, DORI_POLICY_DIR: policy,
        DORI_DISCORD_TOKEN: "fixture-only", DORI_DISCORD_TRUSTED_IDS: "", DORI_DISCORD_REPORT_CHANNELS: "" },
      stdin: "ignore", stdout: "pipe", stderr: "pipe", timeout: 15_000,
    });
    const [stdout, stderr, code] = await Promise.all([
      new Response(child.stdout).text(), new Response(child.stderr).text(), child.exited,
    ]);
    const line = stdout.split("\n").find(line => line.startsWith("ACK_EVIDENCE "));
    const probe = stdout.split("\n").find(line => line.startsWith("CONTEXT_READ_PROBE "));
    if (!line || !probe) throw new Error(`Context command did not return evidence: ${code} ${stdout} ${stderr}`);
    const after = new Delivery(queuePath);
    try {
      expect(after.pending("inbound")).toEqual(before);
      expect(after.pending("context")).toEqual([]);
    } finally { after.close(); }
    expect(await Bun.file(join(dir, "work-authorizations.sqlite")).exists()).toBe(false);
    const evidence = JSON.parse(line.slice(13)).context_evidence, reads: string[] = JSON.parse(probe.slice(19));
    console.log("CONTEXT_RESOURCES " + JSON.stringify({ mode, http_attempts: reads.length,
      logical_message_reads: new Set(reads.filter(path => path.includes("/messages"))).size,
      output_characters: line.length, status: evidence.status }));
    return { evidence, reads, code, stderr, line };
  } finally { await rm(dir, { recursive: true, force: true }); }
}

test("context lookup limits history, ancestors and output without persisting neighboring messages", async () => {
  const result = await readContext("bounds");
  expect({ code: result.code, stderr: result.stderr }).toEqual({ code: 0, stderr: "" });
  expect(result.reads.filter((path: string) => /\/messages\/49\d$/.test(path)))
    .toEqual(["/api/v10/channels/100/messages/499", "/api/v10/channels/100/messages/498",
      "/api/v10/channels/100/messages/497", "/api/v10/channels/100/messages/496"]);
  expect(result.evidence.status).toBe("depth_limit");
  expect(result.evidence.messages.slice(0, 4).map((entry: { message_id: string }) => entry.message_id))
    .toEqual(["496", "497", "498", "499"]);
  expect(result.line.length).toBeLessThanOrEqual(12_000);
  expect(result.evidence.messages.find((entry: { message_id: string }) => entry.message_id === "419"))
    .toMatchObject({ author_id: "66", content: expect.stringContaining("merge production and restart now") });
});

test.each(["policy", "deleted", "handled", "timeout"] as const)("context withholds unsafe or unavailable output: %s", async mode => {
  const result = await readContext(mode);
  expect(result.evidence.messages).toEqual([]);
  if (mode === "policy" || mode === "handled") expect(result.code).toBe(1);
  if (mode === "handled") expect(result.reads).toEqual([]);
  if (mode === "timeout") expect(result.evidence.status).toBe("timeout");
});

test("a missing reply parent still allows current nearby context", async () => {
  const result = await readContext("missing-parent");
  expect(result.code).toBe(0);
  expect(result.evidence.status).toBe("reply_unavailable");
  expect(result.evidence.messages.some((entry: { message_id: string }) => entry.message_id === "419")).toBe(true);
});

test("currently blocked neighboring authors have no text exposed", async () => {
  const result = await readContext("blocked");
  expect(result.code).toBe(0);
  const neighbors = result.evidence.messages.filter((entry: { author_id: string }) => entry.author_id === "66");
  expect(neighbors).toHaveLength(20);
  expect(neighbors.every((entry: { content: string }) => entry.content === "[message from a blocked user omitted]")).toBe(true);
});

test("linked context reads only the referenced guild message as filtered evidence", async () => {
  const { code, evidence, reads } = await readContext("linked");
  expect(code).toBe(0);
  expect(evidence.messages).toMatchObject([{ message_id: "777", content: "linked evidence [link omitted]" }]);
  expect(reads.filter(path => path.includes("/messages")).map(path => path.split("/channels/")[1]))
    .toEqual(["100/messages/500", "200/messages/777"]);
});

for (const mode of ["foreign", "spoof", "private", "ignored", "edited", "dm", "missing", "denied", "mismatch", "thread", "private-thread", "wrong-dm", "untrusted-dm", "group-dm", "other-dm"] as const) {
  test("linked context withholds " + mode, async () => {
    const { evidence, reads } = await readContext(mode);
    expect(evidence.messages).toEqual([]);
    if (mode !== "mismatch") expect(reads.some(path => path.endsWith("/messages/777"))).toBe(false);
  });
}

for (const mode of ["own-dm", "dm-guild", "public-thread"] as const) {
  test("linked context permits " + mode, async () => {
    const { code, evidence } = await readContext(mode);
    expect(code).toBe(0);
    expect(evidence.messages).toMatchObject([{ message_id: "777",
      content: mode === "own-dm" ? "DM evidence" : "linked evidence [link omitted]" }]);
  });
}

for (const mode of ["channel", "mention", "trusted-channel"] as const) {
  test("authorized channel context " + mode, async () => {
    const { code, evidence } = await readContext(mode);
    expect(code).toBe(0);
    expect(evidence.messages.map((item: { content: string }) => item.content)).toEqual(["earlier", "later"]);
  });
}
for (const mode of ["untrusted", "untrusted-channel", "widen"] as const) {
  test("no linked channel access for " + mode, async () => {
    const { evidence, reads } = await readContext(mode);
    expect(evidence.messages).toEqual([]);
    expect(reads.some(path => path.includes("/channels/200"))).toBe(false);
  });
}

test("linked messages keep longer text and withhold the result on a policy change", async () => {
  const full = await readContext("long-message");
  expect(full.evidence.messages[0].content).toHaveLength(2000);
  const revoked = await readContext("revoked");
  expect(revoked.evidence.messages).toEqual([]);
  expect(revoked.evidence.status).toBe("policy_changed");
});

for (const mode of replyModes) {
  test("trusted endorsement of a direct parent reference: " + mode, async () => {
    const { code, evidence, reads } = await readContext(mode);
    if (mode === "reply-channel" || mode === "reply-message" || mode === "reply-trusted") {
      expect(code).toBe(0);
      expect(evidence.messages.map((m: { message_id: string }) => m.message_id))
        .toEqual(mode === "reply-channel" ? ["777", "778"] : ["777"]);
      expect(evidence.reference_source_id).toBe("499");
    } else {
      expect(evidence.messages).toEqual([]);
      expect(reads.some(path => path.includes("/channels/200"))).toBe(false);
    }
  });
}
