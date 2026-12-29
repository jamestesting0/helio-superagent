import { expect, test } from "bun:test";
import { existsSync, mkdtempSync, readFileSync, readdirSync, writeFileSync, rmSync } from "node:fs";
import { tmpdir, userInfo } from "node:os";
import { join } from "node:path";
import { renderPages } from "./cli.ts";
import { shoot } from "./shoot.ts";

// The hermetic preload replaces HOME, so Helio's Chrome is found from the account's real home.
const pkg = join(userInfo().homedir, ".local/share/helio-chrome/pkg");
const browser = { chrome: join(pkg, "opt/google/chrome/chrome"), pkg };
const present = existsSync(browser.chrome);

test.skipIf(!present)("the screenshot is the screen element at twice its CSS size", async () => {
  const out = join(mkdtempSync(join(tmpdir(), "visual-shot-")), "screen.png");
  await shoot([{ html: '<body style="margin:0"><div class="screen" style="width:720px;height:150px;background:#323339"></div>'
    + '<div style="height:2000px"></div></body>', out }], browser);
  const png = readFileSync(out);
  expect([png.readUInt32BE(16), png.readUInt32BE(20)]).toEqual([1440, 300]);
});

test.skipIf(!present)("a page that reaches for the network is refused", async () => {
  const out = join(mkdtempSync(join(tmpdir(), "visual-shot-")), "remote.png");
  await expect(shoot([{ html: '<div class="screen"><img src="https://example.com/avatar.png"></div>', out }], browser))
    .rejects.toThrow("the page requested https://example.com/avatar.png");
  expect(existsSync(out)).toBe(false);
});

test.skipIf(!present)("multi-page concurrent rendering captures every screen and still rejects remote requests", async () => {
  const dir = mkdtempSync(join(tmpdir(), "visual-shot-multi-"));
  const pages = Array.from({ length: 6 }, (_, i) => ({
    html: `<body style="margin:0"><div class="screen" style="width:${300 + i * 20}px;height:120px;background:#323339"></div></body>`,
    out: join(dir, `screen-${i}.png`),
  }));
  await shoot(pages, browser);
  for (let i = 0; i < 6; i++) {
    const png = readFileSync(pages[i]!.out);
    expect([png.readUInt32BE(16), png.readUInt32BE(20)]).toEqual([(300 + i * 20) * 2, 240]);
  }
  const badDir = mkdtempSync(join(tmpdir(), "visual-shot-bad-"));
  const mixed = [
    { html: '<body style="margin:0"><div class="screen" style="width:200px;height:100px"></div></body>', out: join(badDir, "ok.png") },
    { html: '<div class="screen"><img src="https://example.com/bad.png"></div>', out: join(badDir, "bad.png") },
  ];
  await expect(shoot(mixed, browser)).rejects.toThrow("the page requested https://example.com/bad.png");
  expect(existsSync(join(badDir, "bad.png"))).toBe(false);
});

test.skipIf(!present)("resolved page cache repairs corrupt PNGs and never serves changed pages", async () => {
  const dir = mkdtempSync(join(tmpdir(), "visual-retry-"));
  const out = join(dir, "page.png");
  const pages = [{ html: '<div class="screen" style="width:160px;height:120px"></div>', out }];
  try {
    await renderPages(pages, browser, dir);
    const original = readFileSync(out);
    const entry = join(dir, readdirSync(dir).find(name => name.endsWith(".shot"))!);
    rmSync(out);
    await renderPages(pages, browser, dir);
    expect(readFileSync(out)).toEqual(original);
    writeFileSync(entry, "broken");
    await renderPages(pages, browser, dir);
    expect(readFileSync(entry).subarray(32)).toEqual(original);
    pages[0]!.html = pages[0]!.html.replace("160px", "210px");
    await renderPages(pages, browser, dir);
    expect(readFileSync(out).readUInt32BE(16)).toBe(420);
  } finally { rmSync(dir, { recursive: true, force: true }); }
}, 30000);
