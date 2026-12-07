import { expect, test } from "bun:test";
import { Database } from "bun:sqlite";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { Conversations } from "./conversations.ts";
import { Delivery } from "../delivery/delivery.ts";
import { describeMessage } from "../messages/reply-context.ts";
import { guardedReply } from "./reply-guard.ts";
import { DiscordRestError, type Rest } from "../discord/rest.ts";
import { normal, T0, MIN, idAt, eyesPath, withStores, stage, fakeRest, reply, said } from "../fixtures/working.ts";

test("a deleted original with no follow-up table keeps the plain skip", async () => {
  await withStores(async (delivery, store) => {
    const gone = idAt(T0);
    const { rest } = fakeRest({ [gone]: null });
    const result = await reply(delivery, store, rest, gone, T0).result;
    expect([result.code, result.lines[0]?.startsWith("REPLY_SKIPPED")]).toEqual([4, true]);
  });
});

test("a clean reply is sent, closes the window and removes the 👀", async () => {
  await withStores(async (delivery, store) => {
    const anchor = idAt(T0);
    stage(delivery, anchor);
    store.openWorking(normal, "66", anchor, T0);
    store.claimWorking(normal, "66", anchor, T0);
    store.setReacted(anchor, true);
    const { rest, calls } = fakeRest({ [anchor]: "help" });
    const { result, sent } = reply(delivery, store, rest, anchor, T0 + 10_000);
    expect(await result).toEqual({ code: 0, lines: ["SENT 900"] });
    expect(sent).toEqual([[]]);
    expect(calls).toContain(eyesPath(anchor));
    expect([store.working(anchor)?.reacted, store.working(anchor)?.closed_at]).toEqual([0, T0 + 10_000]);
    expect(store.workingAnchor(normal, "66", idAt(T0 + 20_000))).toBeUndefined();
  });
});

test.each([true, false])("a direct reply clears only Helio's own 😴 reaction (owned: %s)", async me => {
  await withStores(async (delivery, store) => {
    const target = idAt(T0);
    stage(delivery, target);
    const deleted: string[] = [];
    const rest: Rest = async (path, init) => {
      if (init?.method === "DELETE") {
        deleted.push(decodeURIComponent(path));
        return JSON.parse("null");
      }
      if (path.includes("?after=")) return JSON.parse("[]");
      return JSON.parse(JSON.stringify({ content: "help", reactions: [{ me, emoji: { id: null, name: "😴" } }] }));
    };
    const { result } = reply(delivery, store, rest, target, T0);
    expect((await result).code).toBe(0);
    expect(deleted).toEqual(me ? [`/channels/${normal}/messages/${target}/reactions/😴/@me`] : []);
  });
});

test("a newer message holds the reply; covering it sends one reply and marks it handled", async () => {
  await withStores(async (delivery, store) => {
    const anchor = idAt(T0), addition = idAt(T0 + 5000);
    stage(delivery, anchor);
    stage(delivery, addition, { content: "also on mobile", attention: "review", addition_to: anchor });
    store.openWorking(normal, "66", anchor, T0);
    store.claimWorking(normal, "66", anchor, T0);
    store.setReacted(anchor, true);
    const { rest } = fakeRest({ [anchor]: "help" });

    const held = reply(delivery, store, rest, anchor, T0 + 10_000);
    const first = await held.result;
    expect(first.code).toBe(3);
    expect(first.lines[0]!.startsWith("REPLY_HELD ")).toBe(true);
    const report = JSON.parse(first.lines[0]!.slice("REPLY_HELD ".length));
    expect(report.newer.map((m: { message_id: string; addition_to: string }) => [m.message_id, m.addition_to])).toEqual([[addition, anchor]]);
    expect(held.sent).toEqual([]);

    const covered = reply(delivery, store, rest, anchor, T0 + 20_000, { covers: [addition] });
    expect(await covered.result).toEqual({ code: 0, lines: ["SENT 900", `REPLY_COVERED ${addition}`] });
    expect(covered.sent).toEqual([[]]);
    expect(delivery.status("inbound", addition).disposition).toBe("done");
    expect(delivery.status("inbound", anchor).disposition).toBe("pending");
  });
});

test("what others said in the channel since the request holds the reply until it has been read", async () => {
  await withStores(async (delivery, store) => {
    const request = idAt(T0), objection = idAt(T0 + 1000), addition = idAt(T0 + 8000), botPost = idAt(T0 + 9000),
      pointer = idAt(T0 + 30_000);
    stage(delivery, request);
    stage(delivery, addition, { content: "there are a lot of commands now", attention: "review", addition_to: request });
    store.claimWorking(normal, "66", request, T0 + 30_000);
    const channel = [
      said(objection, "67", "Don't do it Helio"),
      said(addition, "66", "there are a lot of commands now"),
      said(botPost, "55", "Match 12 started", { author: { id: "55", username: "elobot", bot: true } }),
      said(pointer, "67", "The app lists them in the match hosting thread"),
    ];
    const { rest } = fakeRest({ [request]: "help" }, new Set(), channel);

    const held = await reply(delivery, store, rest, request, T0 + MIN).result;
    expect(held.code).toBe(3);
    const report = JSON.parse(held.lines[0]!.slice("REPLY_HELD ".length));
    expect(report.newer.map((m: { message_id: string }) => m.message_id)).toEqual([addition]);
    expect(report.said_since.map((m: { message_id: string; author_id: string; content: string }) => [m.message_id, m.author_id, m.content]))
      .toEqual([[objection, "67", "Don't do it Helio"], [pointer, "67", "The app lists them in the match hosting thread"]]);

    const sent = reply(delivery, store, rest, request, T0 + MIN + 10_000, { covers: [addition], seen: [objection, pointer] });
    expect(await sent.result).toEqual({ code: 0, lines: ["SENT 900", `REPLY_COVERED ${addition}`] });
  });
});

test("after the claim showed the channel, only what was said later holds the reply", async () => {
  await withStores(async (delivery, store) => {
    const request = idAt(T0), shown = idAt(T0 + 5000), later = idAt(T0 + 40_000);
    stage(delivery, request);
    store.claimWorking(normal, "66", request, T0 + 10_000);
    store.markReviewed(normal, "66", request, shown);
    const channel = [said(shown, "67", "Don't do it Helio"), said(later, "66", "nvm, found it in the hosting thread")];
    const { rest } = fakeRest({ [request]: "help" }, new Set(), channel);

    const held = await reply(delivery, store, rest, request, T0 + MIN).result;
    expect(held.code).toBe(3);
    expect(JSON.parse(held.lines[0]!.slice("REPLY_HELD ".length)).said_since.map((m: { message_id: string }) => m.message_id))
      .toEqual([later]);
    expect((await reply(delivery, store, rest, request, T0 + MIN + 5000, { seen: [later] }).result).lines).toEqual(["SENT 900"]);
  });
});

test("a follow-up still preparing its files holds the reply and is never covered before it is ready", async () => {
  await withStores(async (delivery, store) => {
    const request = idAt(T0), screenshot = idAt(T0 + 5000);
    stage(delivery, request);
    stage(delivery, screenshot, { content: "here is the error", addition_to: request, preparation_complete: false });
    store.claimWorking(normal, "66", request, T0);
    const { rest } = fakeRest({ [request]: "help" });
    const attempt = (at: number) => reply(delivery, store, rest, request, at, { covers: [screenshot] }).result;

    const held = await attempt(T0 + 10_000);
    expect(JSON.parse(held.lines[0]!.slice("REPLY_HELD ".length)).newer.map((m: { preparing?: true }) => m.preparing)).toEqual([true]);
    expect((await attempt(T0 + 20_000)).code).toBe(3);
    expect((await attempt(T0 + 30_000)).lines).toContain(`REPLY_NOTE still preparing, left as their own turns: ${screenshot}`);
    expect(delivery.status("inbound", screenshot).disposition).toBe("pending");
  });
});

test("a failed channel read withholds a reply Helio has not checked the channel for, and is only noted after a claim's read", async () => {
  await withStores(async (delivery, store) => {
    const request = idAt(T0);
    stage(delivery, request);
    store.claimWorking(normal, "66", request, T0);
    const { rest: base } = fakeRest({ [request]: "help" });
    const rest: Rest = async (path, init) => {
      if (path.includes("?after=")) throw new DiscordRestError(503, "GET", path, "unavailable");
      return base(path, init);
    };
    expect((await reply(delivery, store, rest, request, T0 + MIN).result).lines[0]).toStartWith("REPLY_WITHHELD");
    store.markReviewed(normal, "66", request, idAt(T0 + 1000));
    const sent = await reply(delivery, store, rest, request, T0 + MIN).result;
    expect([sent.code, sent.lines.some(line => line.startsWith("REPLY_NOTE the channel could not be rechecked"))]).toEqual([0, true]);
  });
});

test("covering another person's related message lets the reply ping them, and nobody else", async () => {
  await withStores(async (delivery, store) => {
    const anchor = idAt(T0), sameForMe = idAt(T0 + 5000);
    stage(delivery, anchor);
    stage(delivery, sameForMe, { author_id: "67", content: "<@88> same for me" });
    const { rest } = fakeRest({ [anchor]: "help" });
    const { result, sent } = reply(delivery, store, rest, anchor, T0 + 10_000, { covers: [sameForMe] });
    expect((await result).code).toBe(0);
    expect(sent).toEqual([["67"]]);
  });
});

test("holding stops after two holds, then the reply goes out and names what was left", async () => {
  await withStores(async (delivery, store) => {
    const anchor = idAt(T0), next = idAt(T0 + 5000);
    stage(delivery, anchor);
    stage(delivery, next, { author_id: "67", content: "<@88> different question" });
    store.ensureWorking(normal, "66", anchor);
    store.claimWorking(normal, "66", anchor, T0);
    store.setReacted(anchor, true);
    const { rest } = fakeRest({ [anchor]: "help" });
    expect((await reply(delivery, store, rest, anchor, T0 + 10_000).result).code).toBe(3);
    expect((await reply(delivery, store, rest, anchor, T0 + 20_000).result).code).toBe(3);
    expect(await reply(delivery, store, rest, anchor, T0 + 30_000).result).toEqual({
      code: 0, lines: ["SENT 900", `REPLY_NOTE newer messages left as their own turns: ${next}`],
    });
    expect(delivery.status("inbound", next).disposition).toBe("pending");
  });
});

test("a hold older than two minutes no longer holds", async () => {
  await withStores(async (delivery, store) => {
    const anchor = idAt(T0), next = idAt(T0 + 5000);
    stage(delivery, anchor);
    stage(delivery, next, { author_id: "67" });
    const { rest } = fakeRest({ [anchor]: "help" });
    expect((await reply(delivery, store, rest, anchor, T0 + 10_000).result).code).toBe(3);
    expect((await reply(delivery, store, rest, anchor, T0 + 10_000 + 2 * MIN).result).code).toBe(0);
  });
});

test("a deleted original is skipped without sending; an edit holds once until it is acknowledged", async () => {
  await withStores(async (delivery, store) => {
    const deleted = idAt(T0), edited = idAt(T0, 1);
    stage(delivery, deleted);
    stage(delivery, edited);
    store.openWorking(normal, "66", deleted, T0);
    const { rest } = fakeRest({ [deleted]: null, [edited]: "help, it is the queue button" });

    const skip = reply(delivery, store, rest, deleted, T0 + 10_000);
    expect((await skip.result).code).toBe(4);
    expect(skip.sent).toEqual([]);
    expect(store.working(deleted)?.closed_at).toBe(T0 + 10_000);

    const held = await reply(delivery, store, rest, edited, T0 + 10_000).result;
    expect(held.code).toBe(3);
    expect(JSON.parse(held.lines[0]!.slice("REPLY_HELD ".length)).edited_content).toBe("help, it is the queue button");
    expect((await reply(delivery, store, rest, edited, T0 + 20_000, { seen: [edited] }).result).code).toBe(0);
  });
});

test("a reply sent without any 👀 shown says so, so the skipped first step is visible", async () => {
  await withStores(async (delivery, store) => {
    const anchor = idAt(T0);
    stage(delivery, anchor);
    const { rest } = fakeRest({ [anchor]: "help" });
    const { result } = reply(delivery, store, rest, anchor, T0 + 10_000);
    expect((await result).lines).toEqual(["SENT 900", "REPLY_NOTE no claim was recorded for this turn; run ack working first when you pick a turn up"]);
  });
});

test("a named issue requires review but only explicit binding links later conversation discussion", async () => {
  await withStores(async (delivery, store, path) => {
    const reviews = join(dirname(path), "issue-sync.sqlite");
    const url = "https://github.com/o/r/issues/8";
    const due = `ISSUE_REVIEW_DUE issue=${url} read="helio issue show 8"`;
    const first = idAt(T0 - MIN), second = idAt(T0), third = idAt(T0, 1);
    const { rest } = fakeRest({ [first]: "help", [second]: "help", [third]: "help" });
    const send = (target: string, text: string) => guardedReply({
      delivery, store, rest, channel: normal, target, covers: [], seen: [], send: async () => "900",
      cleanup: async () => {}, now: () => T0, warn: () => {}, issues: { text, path: reviews },
    });
    const reviewed = (seconds: number) => {
      const db = new Database(reviews);
      try { db.query("UPDATE reviews SET reviewed_at=?").run(seconds); } finally { db.close(); }
    };
    stage(delivery, first);
    store.open(normal, "66", first, "season rules", T0 - MIN);
    expect((await send(first, `Noted for <${url}>.`)).lines).toContain(due);
    expect(store.get(normal, "66")?.issue).toBeNull();
    store.setState(normal, "66", { issue: url, job: "issue-8" }, first);
    expect(store.get(normal, "66")?.issue).toBe(url);
    reviewed(Math.floor((T0 - MIN / 2) / 1000));
    stage(delivery, second);
    store.claim(normal, "66", describeMessage({
      id: second, channel_id: normal, author: { id: "66", username: "66" }, content: "help",
      message_reference: { message_id: first }, timestamp: new Date(T0).toISOString(),
    }, 1000).entry, T0);
    expect((await send(second, "Thanks, confirmed.")).lines).toContain(due);
    reviewed(Math.floor(T0 / 1000) + 1);
    stage(delivery, third);
    store.claim(normal, "66", describeMessage({
      id: third, channel_id: normal, author: { id: "66", username: "66" }, content: "help",
      message_reference: { message_id: first }, timestamp: new Date(T0).toISOString(),
    }, 1000).entry, T0);
    expect((await send(third, "Thanks.")).lines).not.toContain(due);
  });
});

test("a reply records Helio's response in each covered conversation before gateway delivery", async () => {
  await withStores(async (delivery, store) => {
    const anchor = idAt(T0), covered = idAt(T0 + 1000);
    stage(delivery, anchor);
    stage(delivery, covered, { author_id: "67" });
    for (const [user, id] of [["66", anchor], ["67", covered]]) {
      if (!user || !id) throw new Error("Missing fixture identity");
      store.open(normal, user, id, "request", T0);
      store.claim(normal, user, describeMessage({
        id, channel_id: normal, author: { id: user, username: user }, content: "help",
        timestamp: new Date(T0).toISOString(),
      }, 1000).entry, T0);
    }
    const { rest } = fakeRest({ [anchor]: "help" });
    const result = await guardedReply({
      delivery, store, rest, channel: normal, target: anchor, covers: [covered], seen: [],
      send: async () => "900", cleanup: async () => {}, now: () => T0 + 2000, warn: () => {},
      replyEntry: { author_id: "88", author: "Helio", bot: true, content: "answer", attachment_count: 0 },
    });
    expect(result.code).toBe(0);
    expect(["66", "67"].map((user) => store.transcript(normal, user).at(-1)?.author_id)).toEqual(["88", "88"]);
    expect(store.list().map((row) => store.state(row))).toEqual(["waiting_on_helio", "waiting_on_helio"]);
    expect(store.list().map((row) => row.question_started_at)).toEqual([null, null]);
  });
});
