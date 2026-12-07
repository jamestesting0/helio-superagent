import { expect, test } from "bun:test";
import type { Rest } from "../discord/rest.ts";
import { CHANNEL_PAGE, channelSince } from "./channel-since.ts";

const channel = "100";
const message = (id: number, extra: Record<string, unknown> = {}) => ({
  id: String(id), type: 0, channel_id: channel, author: { id: "66", username: "staff" }, content: `message ${id}`,
  timestamp: "2026-11-02T12:00:00Z", ...extra,
});
const page = (items: unknown[]): Rest => (async () => JSON.parse(JSON.stringify(items))) as Rest;

test("only people's own messages are read, link-free and oldest first, and the read reaches the newest message seen", async () => {
  const read = await channelSince(page([
    message(14, { author: { id: "55", username: "elobot", bot: true } }),
    message(13, { content: "see https://example.com/guide" }),
    message(12, { webhook_id: "9", author: { id: "9", username: "hook" } }),
    message(11, { type: 7 }),
    message(10, { type: 19, message_reference: { message_id: "5" }, attachments: [{}, {}] }),
    message(5),
  ]), channel, "5");
  expect(read.messages.map(item => [item.message_id, item.content, item.attachment_count]))
    .toEqual([["10", "message 10", 2], ["13", "see [link omitted]", 0]]);
  expect(read.messages[0]?.reply_to).toBe("5");
  expect([read.through, read.more]).toEqual(["14", false]);
});

test("a full page says newer messages may remain unread", async () => {
  const full = Array.from({ length: CHANNEL_PAGE }, (_, n) => message(6 + n));
  expect((await channelSince(page(full), channel, "5")).more).toBe(true);
});
