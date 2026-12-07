import { expect, test } from "bun:test";
import { existsSync, mkdtempSync, readFileSync } from "node:fs";
import { tmpdir, userInfo } from "node:os";
import { join } from "node:path";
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
