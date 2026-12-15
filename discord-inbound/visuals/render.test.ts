import { expect, test } from "bun:test";
import { mkdtempSync, mkdirSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { resolveImages } from "./cli.ts";
import { render, type Screen } from "./render.ts";

const PLAYER = "123456789012345678";

function screen(message: Record<string, any>, extra: Partial<Screen> = {}): Screen {
  return { title: "t", where: "Final match thread", message, files: [], ephemeral: false, invoked: null,
    names: { [PLAYER]: "PlayerOne" }, now: "2026-12-07T12:00:00Z", bot: { name: "Elo Bot", avatar: "assets/elo-bot.png" },
    ...extra };
}

function draw(value: Screen): { html: string; urls: string[] } {
  const urls: string[] = [];
  const html = render(value, (url) => { urls.push(url); return "data:image/png;base64,AA=="; });
  return { html, urls };
}

// Each case is a defect the owner saw in discord-html-transcripts, or Discord syntax the parser library lacks.
test.each([
  ["regular messages show masked GitHub labels inline", { content:
    "[PR #91](<https://github.com/o/r/pull/91>) for [Issue #90](<https://github.com/o/r/issues/90>) is ready." },
    "<a>PR #91</a> for <a>Issue #90</a> is ready.", "github.com"],
  ["a bold embed title is bold, not literal asterisks", { embeds: [{ title: "**Hitrate Leaderboard**" }] },
    "<strong>Hitrate Leaderboard</strong>", "**"],
  ["a slash command mention shows the command", { content: "Use </match base scout:1245032861245898783> now" },
    '<span class="mention">/match base scout</span>', "&lt;/match"],
  ["headings and subtext keep their elements", { content: "## Title\n-# small print" }, "<h2>Title</h2><small>small print</small>", "##"],
  ["numbered and bulleted lines become list items", { content: "1. first\n2. second\n- loose" },
    '<ol style="--total-characters:1"><li>first</li><li>second</li></ol><ul><li>loose</li></ul>', "1. first"],
  ["a fixture name resolves and an unknown id says so", { content: `<@${PLAYER}> vs <@876543210987654321>` },
    '<span class="mention">@PlayerOne</span> vs <span class="mention">@unknown-user</span>', "&lt;@"],
])("%s", (_name, message, present, absent) => {
  const { html } = draw(screen(message));
  expect(html).toContain(present);
  expect(html).not.toContain(absent);
});

test("a select shows its default option instead of the placeholder", () => {
  const { html } = draw(screen({ components: [{ type: 1, components: [{ type: 3, custom_id: "s", placeholder: "Pick a tier",
    options: [{ label: "Overall", value: "o" }, { label: "Good", value: "g", default: true }] }] }] }));
  expect(html).toContain('<span class="select-value"><span>Good</span></span>');
  expect(html).not.toContain("Pick a tier");
});

test("a message sent with SUPPRESS_EMBEDS shows no embeds", () => {
  const embeds = [{ title: "Preview card" }];
  expect(draw(screen({ content: "text", embeds })).html).toContain("Preview card");
  expect(draw(screen({ content: "text", embeds, flags: 1 << 2 })).html).not.toContain("Preview card");
  // An upload only the hidden embed referenced is still sent, so it shows as a plain attachment.
  const shown = draw(screen({ embeds: [{ image: { url: "attachment://chart.png" } }], flags: 1 << 2 }, { files: ["chart.png"] }));
  expect(shown.html).toContain('alt="chart.png"');
});

// Chrome in the sandbox has no emoji font: a glyph left as text renders as an empty box.
test("inline statistics keep their code span, Unicode star and literal custom markup", () => {
  const { html } = draw(screen({ content: "**Hitrate:** `2.00⭐ 97.00%` `<:star:123>`" }));
  expect(html).toContain('<code class="inline">2.00<img class="emoji plain" alt="⭐"');
  expect(html).toContain(' 97.00%</code>');
  expect(html).toContain('<code class="inline">&lt;:star:123&gt;</code>');
});

test("emoji in plain-text slots are drawn as images", () => {
  const { html } = draw(screen({ components: [{ type: 1, components: [
    { type: 3, custom_id: "s", placeholder: "🏆 Choose the QF1 winner", options: [{ label: "A", value: "a" }] },
    { type: 2, custom_id: "b", style: 1, label: "◀️️" }] }] }));
  expect(html).toContain('<img class="emoji plain" alt="🏆" src="data:image/svg+xml;base64,');
  expect(html).toContain('<img class="emoji plain" alt="◀️️" src="data:image/svg+xml;base64,');
  expect(html).not.toMatch(/>[^<]*(🏆|◀)/u);
});

test("a disabled button is drawn disabled and a V2 container keeps its accent", () => {
  const { html } = draw(screen({ flags: 1 << 15, components: [{ type: 17, accent_color: 0x5865f2, components: [
    { type: 10, content: "Season 13 Final" },
    { type: 1, components: [{ type: 2, style: 1, label: "Submit", custom_id: "x", disabled: true }] }] }] }));
  expect(html).toContain('class="button primary disabled"');
  expect(html).toContain('class="container has-accent" style="border-inline-start-color:#5865f2"');
});

test("a component the renderer does not know refuses with its type", () => {
  expect(() => draw(screen({ components: [{ type: 1, components: [{ type: 99 }] }] })))
    .toThrow("component type 99 is not rendered");
});

test("images resolve only from the capture or Discord's immutable CDN, and the page has no remote reference", async () => {
  const capture = mkdtempSync(join(tmpdir(), "visual-capture-"));
  mkdirSync(join(capture, "files"));
  writeFileSync(join(capture, "files", "chart.png"), Buffer.from("png"));
  const value = screen({ embeds: [{ image: { url: "attachment://chart.png" } }] }, { files: ["chart.png"] });
  const { urls } = draw(value);
  const images = await resolveImages(urls.filter((url) => url !== "capture:assets/elo-bot.png"), capture, "chart");
  const html = render(value, (url) => images.get(url) ?? "data:image/png;base64,AA==");
  expect(html).not.toMatch(/https?:\/\//);
  await expect(resolveImages(["https://raw.githubusercontent.com/o/r/main/assets/images/footer.png"], capture, "chart"))
    .rejects.toThrow("chart: https://raw.githubusercontent.com/o/r/main/assets/images/footer.png is not a capture file");
  await expect(resolveImages(["capture:../outside.png"], capture, "chart")).rejects.toThrow("points outside the capture");
});

test("timestamps render the same in every host time zone", () => {
  const value = screen({ content: "<t:1796644800:f> <t:1796648400:R>" });
  const here = draw(value).html;
  const tokyo = Bun.spawnSync(["bun", "-e", `import { render } from "./visuals/render.ts";
    process.stdout.write(render(${JSON.stringify(value)}, () => "data:image/png;base64,AA=="));`],
    { cwd: join(import.meta.dir, ".."), env: { ...process.env, TZ: "Asia/Tokyo" } });
  expect(tokyo.stdout.toString()).toBe(here);
  expect(here).toContain("December 7, 2026 at 12:00 PM");
  expect(here).toContain("in 1 hour");
});
