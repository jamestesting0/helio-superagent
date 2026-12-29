// bun visuals/cli.ts render CAPTURES OUT   one PNG per capture directory (CAPTURES/<key>/screen.json -> OUT/<key>.png)
// bun visuals/cli.ts fonts                 fetch Discord's gg sans and gg mono into private/fonts (never committed)
// bun visuals/cli.ts compare SCREEN REFERENCE.png OUT.png   render one capture and report its pixel difference
// render and compare need HELIO_CHROME and HELIO_CHROME_PKG (scripts/helio-browser.py's CHROME and PKG).
import { existsSync, mkdirSync, readdirSync, readFileSync, renameSync, rmSync, writeFileSync } from "node:fs";
import { createHash } from "node:crypto";
import { homedir } from "node:os";
import { basename, dirname, extname, join, resolve } from "node:path";
import sharp from "sharp";
import { FONTS, page, render, type Screen } from "./render.ts";
import { shoot, type Browser, type Page } from "./shoot.ts";

export const FONT_DIR = join(import.meta.dir, "private", "fonts");
const MIME: Record<string, string> = { ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
  ".webp": "image/webp", ".svg": "image/svg+xml" };
// Only immutable Discord CDN images may be fetched: emoji IDs and default avatars never change, so the cache never
// goes stale. Everything else must be a file in the capture.
const CDN = /^https:\/\/cdn\.discordapp\.com\/(emojis\/\d+\.(?:png|gif)\?size=96|embed\/avatars\/[0-5]\.png)$/;

function cacheDir(): string {
  return join(process.env.DORI_STATE_DIR ?? join(homedir(), ".dori/elobot/state"), "visual-cache");
}

function dataUri(bytes: Buffer, name: string): string {
  const type = MIME[extname(name.replace(/\?.*$/, "")).toLowerCase()];
  if (!type) throw new Error(`${name}: not an image type a render can show`);
  return `data:${type};base64,${bytes.toString("base64")}`;
}

function cacheName(url: string): string {
  return url.replace(/^https:\/\/cdn\.discordapp\.com\//, "").replace(/\?.*$/, "").replace(/\//g, "_");
}

export async function resolveImages(urls: Iterable<string>, capture: string, key: string): Promise<Map<string, string>> {
  const images = new Map<string, string>();
  for (const url of urls) {
    if (url.startsWith("attachment://") || url.startsWith("capture:")) {
      const path = url.startsWith("capture:") ? join(capture, url.slice("capture:".length))
        : join(capture, "files", url.slice("attachment://".length));
      if (!resolve(path).startsWith(resolve(capture) + "/")) throw new Error(`${key}: ${url} points outside the capture`);
      images.set(url, dataUri(readFileSync(path), path));
      continue;
    }
    if (!CDN.test(url)) throw new Error(`${key}: ${url} is not a capture file; point the screen at a local file`);
    const cached = join(cacheDir(), cacheName(url));
    if (!existsSync(cached)) {
      const response = await fetch(url);
      if (!response.ok) throw new Error(`${key}: ${url} answered ${response.status}`);
      mkdirSync(cacheDir(), { recursive: true });
      writeFileSync(cached, Buffer.from(await response.arrayBuffer()));
    }
    images.set(url, dataUri(readFileSync(cached), cached));
  }
  return images;
}

export async function renderCapture(capture: string, key: string): Promise<string> {
  const screen = JSON.parse(readFileSync(join(capture, "screen.json"), "utf8")) as Screen;
  const prefix = `asset-${crypto.randomUUID()}-`;
  const urls: string[] = [];
  const body = render(screen, url => prefix + (urls.push(url) - 1));
  const images = await resolveImages(new Set(urls), capture, key);
  return page(body.replace(new RegExp(prefix + "(\\d+)", "g"), (_, i) => images.get(urls[Number(i)]!)!), requireFonts());
}

function requireFonts(): string {
  const missing = FONTS.filter((name) => !existsSync(join(FONT_DIR, `${name}.woff2`)));
  if (missing.length) throw new Error(`fonts missing (${missing.join(", ")}): run bun visuals/cli.ts fonts`);
  return FONT_DIR;
}

function browser(): Browser {
  const chrome = process.env.HELIO_CHROME, pkg = process.env.HELIO_CHROME_PKG;
  if (!chrome || !pkg) throw new Error("HELIO_CHROME and HELIO_CHROME_PKG must name Helio's Chrome and its package root");
  return { chrome, pkg };
}

// The Python caller supplies an expiring, capture-specific directory. Hash the final
// HTML so changes to resolved CDN files, CSS, embedded fonts and emoji all invalidate.
export async function renderPages(pages: Page[], browser: Browser, slot?: string): Promise<void> {
  if (!slot) return shoot(pages, browser);
  const version = Bun.spawnSync([browser.chrome, "--version"], {
    env: { ...process.env, LD_LIBRARY_PATH: join(browser.pkg, "usr/lib/x86_64-linux-gnu") }, timeout: 5000,
  });
  if (!version.success || !version.stdout.length) return shoot(pages, browser);
  const renderer = createHash("sha256").update(version.stdout).update(JSON.stringify(browser))
    .update(readFileSync(import.meta.path)).update(readFileSync(join(import.meta.dir, "shoot.ts"))).digest();
  const missing = new Map<Page, string>();
  for (const page of pages) {
    const key = createHash("sha256").update(renderer).update(page.html).digest("hex");
    const path = join(slot, key + ".shot");
    try {
      const file = readFileSync(path);
      const png = file.subarray(32);
      if (png.length && createHash("sha256").update(key).update(png).digest().equals(file.subarray(0, 32))) {
        writeFileSync(page.out, png);
        continue;
      }
    } catch { /* Missing or unreadable cache entry. */ }
    missing.set(page, path);
  }
  if (!missing.size) return;
  await shoot([...missing.keys()], browser);
  for (const [page, path] of missing) {
    const png = readFileSync(page.out);
    const digest = createHash("sha256").update(basename(path, ".shot")).update(png).digest();
    const temp = path + "." + crypto.randomUUID();
    try {
      writeFileSync(temp, Buffer.concat([digest, png]), { flag: "wx", mode: 0o600 });
      renameSync(temp, path);
    } catch { // A concurrent expiry or full cache cannot invalidate a successful shot.
      try { rmSync(temp, { force: true }); } catch { /* Expires with the slot. */ }
    }
  }
}

async function renderAll(captures: string, out: string, slot?: string): Promise<void> {
  mkdirSync(out, { recursive: true });
  const keys = readdirSync(captures).filter((key) => existsSync(join(captures, key, "screen.json"))).sort();
  const pages = [];
  for (const key of keys) pages.push({ html: await renderCapture(join(captures, key), key), out: join(out, `${key}.png`) });
  await renderPages(pages, browser(), slot);
  for (const item of pages) console.log(`VISUAL_RENDERED ${basename(item.out)}`);
}

// Discord's web client serves its fonts publicly; the stylesheet that declares them names the current files.
async function fetchFonts(): Promise<void> {
  const origin = "https://discord.com";
  const agent = { headers: { "user-agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0 Safari/537.36" } };
  const app = await (await fetch(`${origin}/app`, agent)).text();
  const sheets = [...new Set(app.match(/\/assets\/[^"]+\.css/g) ?? [])];
  const faces = new Map<string, string>();
  for (const sheet of sheets) {
    const css = await (await fetch(origin + sheet, agent)).text();
    for (const face of css.matchAll(/@font-face\{([^}]*)\}/g)) {
      const family = /font-family:"?(gg sans|gg mono)"?;/.exec(face[1])?.[1];
      const weight = /font-weight:(\d{3})/.exec(face[1])?.[1];
      const italic = /font-style:italic/.test(face[1]);
      const url = /url\("?([^")]+\.woff2)"?\)/.exec(face[1])?.[1];
      if (family && weight && url) faces.set(`${family.replace(" ", "-")}-${weight}${italic ? "-italic" : ""}`, url);
    }
    if (FONTS.every((name) => faces.has(name))) break;
  }
  const missing = FONTS.filter((name) => !faces.has(name));
  if (missing.length) throw new Error(`Discord's stylesheets no longer declare: ${missing.join(", ")}`);
  mkdirSync(FONT_DIR, { recursive: true });
  for (const name of FONTS) {
    const url = faces.get(name)!;
    const bytes = Buffer.from(await (await fetch(url.startsWith("http") ? url : origin + url, agent)).arrayBuffer());
    if (bytes.subarray(0, 4).toString() !== "wOF2") throw new Error(`${name}: ${url} is not a woff2 font`);
    writeFileSync(join(FONT_DIR, `${name}.woff2`), bytes);
  }
  console.log(`VISUAL_FONTS ${FONTS.length} files in ${FONT_DIR}`);
}

// Pixels that differ by more than a small per-channel tolerance (anti-aliasing), as a share of the reference.
async function compare(capture: string, reference: string, out: string): Promise<void> {
  const rendered = join(dirname(out), `${basename(out, ".png")}.render.png`);
  await shoot([{ html: await renderCapture(capture, basename(capture)), out: rendered }], browser());
  const expected = await sharp(reference).ensureAlpha().raw().toBuffer({ resolveWithObject: true });
  // Renders shrink to their content, so lay the render on the reference's canvas (chat background) instead of scaling it.
  const { width, height } = expected.info;
  const size = await sharp(rendered).metadata();
  const actual = await sharp(rendered)
    .extract({ left: 0, top: 0, width: Math.min(size.width!, width), height: Math.min(size.height!, height) })
    .extend({ right: Math.max(0, width - size.width!), bottom: Math.max(0, height - size.height!), background: "#323339" })
    .ensureAlpha().raw().toBuffer();
  const diff = Buffer.alloc(actual.length);
  let differing = 0;
  for (let index = 0; index < actual.length; index += 4) {
    const delta = Math.max(...[0, 1, 2].map((channel) => Math.abs(actual[index + channel] - expected.data[index + channel])));
    const off = delta > 24;
    differing += Number(off);
    diff[index] = off ? 255 : expected.data[index] >> 2;
    diff[index + 1] = off ? 0 : expected.data[index + 1] >> 2;
    diff[index + 2] = off ? 0 : expected.data[index + 2] >> 2;
    diff[index + 3] = 255;
  }
  await sharp(diff, { raw: { width, height, channels: 4 } }).png().toFile(out);
  console.log(`VISUAL_COMPARE ${basename(capture)} differing=${(100 * differing / (actual.length / 4)).toFixed(2)}% `
    + `render=${size.width}x${size.height} reference=${width}x${height} diff=${out}`);
}

if (import.meta.main) {
  const [command, ...args] = Bun.argv.slice(2);
  try {
    if (command === "render" && (args.length === 2 || args.length === 3)) await renderAll(args[0], args[1], args[2]);
    else if (command === "fonts" && args.length === 0) await fetchFonts();
    else if (command === "compare" && args.length === 3) await compare(args[0], args[1], args[2]);
    else throw new Error("usage: cli.ts render CAPTURES OUT | fonts | compare CAPTURE REFERENCE.png OUT.png");
  } catch (error) {
    console.error(`VISUAL_REFUSED ${(error as Error).message}`);
    process.exit(1);
  }
}
