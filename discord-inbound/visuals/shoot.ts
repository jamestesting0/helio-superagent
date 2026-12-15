// Screenshots rendered pages with Helio's headless Chrome over the DevTools protocol (no Playwright). The network is
// mapped away and any non-file request fails the shot: a render that needs the network is a broken render.
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

export type Page = { html: string; out: string };
export type Browser = { chrome: string; pkg: string };

const SCALE = 2;
const LIMIT_BYTES = 8 * 1024 * 1024;  // GitHub refuses images over 10 MB; keep a margin
const TIMEOUT_MS = 30_000;

function deadline<T>(promise: Promise<T>, what: string): Promise<T> {
  let timer: Timer;
  return Promise.race([promise, new Promise<T>((_, reject) => {
    timer = setTimeout(() => reject(new Error(`${what} took longer than ${TIMEOUT_MS / 1000} s`)), TIMEOUT_MS);
  })]).finally(() => clearTimeout(timer));
}

export async function shoot(pages: Page[], browser: Browser): Promise<void> {
  const work = mkdtempSync(join(tmpdir(), "helio-visuals-"));
  const proc = Bun.spawn([browser.chrome, "--headless=new", `--user-data-dir=${join(work, "profile")}`,
    "--remote-debugging-port=0", "--host-resolver-rules=MAP * ~NOTFOUND", "--no-first-run", "--no-default-browser-check",
    "--hide-scrollbars", "--force-color-profile=srgb", "about:blank"], {
    env: { ...process.env, LD_LIBRARY_PATH: `${browser.pkg}/usr/lib/x86_64-linux-gnu` }, stdout: "ignore", stderr: "pipe" });
  let log = "";
  const endpoint = new Promise<string>((resolve, reject) => {
    (async () => {
      const decoder = new TextDecoder();
      for await (const chunk of proc.stderr) {
        log += decoder.decode(chunk);
        const found = log.match(/DevTools listening on (ws:\/\/\S+)/);
        if (found) resolve(found[1]);
      }
      reject(new Error(`Chrome exited before it was ready: ${log.slice(-800)}`));
    })();
  });
  try {
    const socket = new WebSocket(await deadline(endpoint, "starting Chrome"));
    await deadline(new Promise((resolve, reject) => { socket.onopen = resolve; socket.onerror = reject; }), "connecting to Chrome");
    let id = 0;
    const pending = new Map<number, { resolve: (value: any) => void; reject: (error: Error) => void }>();
    const listeners = new Set<(event: any) => void>();
    let closedReason: string | undefined;
    const failPending = (reason: string) => {
      closedReason ??= reason;
      for (const [, waiter] of pending) waiter.reject(new Error(reason));
      pending.clear();
    };
    socket.onclose = () => failPending("Chrome DevTools connection closed");
    socket.onerror = () => failPending("Chrome DevTools connection failed");
    socket.onmessage = (event) => {
      const data = JSON.parse(String(event.data));
      const waiter = data.id ? pending.get(data.id) : undefined;
      if (waiter) {
        pending.delete(data.id);
        if (data.error) waiter.reject(new Error(`${data.error.message} (${data.error.code})`));
        else waiter.resolve(data.result);
        return;
      }
      for (const listener of listeners) listener(data);
    };
    const send = (method: string, params: object = {}, sessionId?: string): Promise<any> => {
      if (closedReason !== undefined || socket.readyState !== WebSocket.OPEN) {
        return Promise.reject(new Error(closedReason ?? "Chrome DevTools connection closed"));
      }
      const call = ++id;
      try {
        socket.send(JSON.stringify({ id: call, method, params, sessionId }));
      } catch (error) {
        return Promise.reject(error instanceof Error ? error : new Error(String(error)));
      }
      return new Promise((resolve, reject) => pending.set(call, { resolve, reject }));
    };
    const remoteBySession = new Map<string, string[]>();
    listeners.add((event) => {
      if (event.sessionId && event.method === "Network.requestWillBeSent") {
        const list = remoteBySession.get(event.sessionId);
        if (!list) return;
        const url: string = event.params.request.url;
        if (!/^(file|data):/.test(url)) list.push(url);
      }
    });
    let aborted = false;
    const renderOne = async (
      page: (method: string, params?: object) => Promise<any>,
      sessionId: string,
      index: number,
      item: Page,
    ): Promise<void> => {
      const remote: string[] = [];
      remoteBySession.set(sessionId, remote);
      const file = join(work, `page-${index}.html`);
      writeFileSync(file, item.html);
      let loadListener: ((event: any) => void) | undefined;
      const loaded = new Promise((resolve) => {
        loadListener = (event: any) => {
          if (event.sessionId === sessionId && event.method === "Page.loadEventFired") {
            listeners.delete(loadListener!);
            resolve(null);
          }
        };
        listeners.add(loadListener);
      });
      try {
        let png: Buffer | null = null;
        for (const scale of [SCALE, 1]) {
          if (aborted) return;
          await page("Emulation.setDeviceMetricsOverride", { width: 760, height: 900, deviceScaleFactor: scale, mobile: false });
          if (scale === SCALE) {
            await page("Page.navigate", { url: `file://${file}` });
            await deadline(loaded, `loading ${item.out}`);
          }
          const { result } = await deadline(page("Runtime.evaluate", { awaitPromise: true, returnByValue: true, expression: `
            document.fonts.ready
              .then(() => Promise.all([...document.images].map((image) => image.decode().then(() => null, () => image.src.slice(0, 80)))))
              .then((broken) => { const box = document.querySelector(".screen").getBoundingClientRect();
                return { x: box.x, y: box.y, width: box.width, height: box.height, broken: broken.filter(Boolean) }; })` }),
          `waiting for fonts and images of ${item.out}`);
          const box = result.value;
          if (remote.length) throw new Error(`${item.out}: the page requested ${remote[0]}; renders must be self-contained`);
          if (box.broken.length) throw new Error(`${item.out}: image did not decode: ${box.broken[0]}`);
          const shot = await page("Page.captureScreenshot", { format: "png", captureBeyondViewport: true,
            clip: { x: box.x, y: box.y, width: box.width, height: box.height, scale: 1 } });
          png = Buffer.from(shot.data, "base64");
          if (png.length <= LIMIT_BYTES) break;
          png = null;
        }
        if (aborted) return;
        if (!png) throw new Error(`${item.out}: the image is over ${LIMIT_BYTES / 1024 / 1024} MB even at scale 1`);
        writeFileSync(item.out, png);
      } finally {
        if (loadListener) listeners.delete(loadListener);
      }
    };
    const concurrency = Math.min(4, Math.max(1, pages.length));
    let nextIndex = 0;
    let firstError: unknown;
    const worker = async (): Promise<void> => {
      let targetId: string | undefined;
      let sessionId: string | undefined;
      try {
        if (aborted) return;
        const created = await send("Target.createTarget", { url: "about:blank" });
        targetId = created.targetId;
        const attached = await send("Target.attachToTarget", { targetId, flatten: true });
        sessionId = attached.sessionId;
        const page = (method: string, params: object = {}) => send(method, params, sessionId);
        await page("Network.enable");
        await page("Page.enable");
        while (!aborted) {
          const index = nextIndex++;
          if (index >= pages.length) break;
          await renderOne(page, sessionId!, index, pages[index]!);
        }
      } catch (error) {
        if (!aborted) {
          aborted = true;
          firstError = error;
        }
      } finally {
        if (sessionId) remoteBySession.delete(sessionId);
        if (targetId && closedReason === undefined && socket.readyState === WebSocket.OPEN) {
          try { await send("Target.closeTarget", { targetId }); } catch { /* closing Chrome cleans up */ }
        }
      }
    };
    await Promise.allSettled(Array.from({ length: concurrency }, () => worker()));
    socket.close();
    if (firstError !== undefined) throw firstError;
  } finally {
    proc.kill();
    await proc.exited;
    rmSync(work, { recursive: true, force: true });
  }
}
