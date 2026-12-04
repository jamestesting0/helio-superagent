import { expect, test } from "bun:test";
import { closureText } from "./closure.ts";

const issue = "https://github.com/o/r/issues/67";

test.each([
  ["issue", issue, "**Peak base** is now tracked in [Issue #67](<https://github.com/o/r/issues/67>). I'll ping you when it's live."],
  ["duplicate", issue, "**Peak base** was closed as a duplicate. [Issue #67](<https://github.com/o/r/issues/67>)"],
  ["not-a-bug", null, "**Peak base** was looked into: it works as intended, so nothing will change."],
  ["declined", issue, "**Peak base** was closed without a change. [Issue #67](<https://github.com/o/r/issues/67>)"],
  ["answered", null, "**Peak base** was answered."],
  ["irrelevant", null, "**Peak base** was closed."],
  ["timed_out", null, "**Peak base** was closed."],
] as const)("closure notes read as plain sentences, never outcome codes: %s", (outcome, link, expected) => {
  // Requesters once read "was closed as irrelevant" or "as declined", and a timed-out topic was called resolved.
  expect(closureText({ topic: "Peak *base*", outcome, issue: link })).toBe(expected);
});
