// A captured screen (the bot's Discord API payload plus fixture context) to the HTML of the Discord client's dark theme.
// Pure: images arrive through `image`, so tests need no browser and no network. Anything it cannot draw faithfully
// throws with its name instead of being skipped.
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { customEmoji, escape, markdown, plain, timestamp, twemoji, type Context } from "./markdown.ts";

export type Screen = {
  title: string;
  where: string;
  message?: Record<string, any>;
  modal?: Record<string, any>;
  files: string[];                                 // attachment names, stored beside screen.json under files/
  ephemeral: boolean;
  invoked?: { user: string; user_id?: string; command: string } | null;
  names: Record<string, string>;
  now: string;                                     // ISO 8601 UTC
  bot: { name: string; avatar: string };           // avatar: a path inside the capture
};

const SUPPRESS_EMBEDS = 1 << 2;
const IS_COMPONENTS_V2 = 1 << 15;
const BUTTON_STYLES: Record<number, string> = { 1: "primary", 2: "secondary", 3: "success", 4: "danger", 5: "link", 6: "premium" };
const SELECTS = new Set([3, 5, 6, 7, 8]);
const IMAGE = /\.(png|jpe?g|gif|webp)$/i;
const EMBED_KEYS = new Set(["type", "title", "description", "url", "color", "timestamp", "fields", "author", "footer",
  "thumbnail", "image"]);

type Draw = Context & { attachment: (name: string) => string };

export function render(screen: Screen, image: (url: string) => string): string {
  const context: Draw = {
    names: screen.names,
    now: new Date(screen.now),
    image,
    attachment: (name) => {
      if (!screen.files.includes(name)) throw new Error(`attachment://${name} is not among the screen's files`);
      return image(`attachment://${name}`);
    },
  };
  const body = screen.modal ? modal(screen.modal, context) : message(screen, context);
  // `where` heads the screen's section in the PR comment, so the image carries only what Discord shows.
  return `<div class="screen">${body}</div>`;
}

function message(screen: Screen, context: Draw): string {
  const payload = screen.message ?? {};
  const known = new Set(["content", "embeds", "components", "flags", "attachments", "allowed_mentions", "tts", "nonce",
    "message_reference", "sticker_ids", "poll", "enforce_nonce"]);
  for (const key of Object.keys(payload)) {
    if (!known.has(key)) throw new Error(`message key ${key} is not rendered`);
  }
  if (payload.poll || payload.sticker_ids?.length) throw new Error("polls and stickers are not rendered");
  const v2 = Boolean((payload.flags ?? 0) & IS_COMPONENTS_V2);
  const parts: string[] = [];
  if (screen.invoked) parts.push(invoked(screen.invoked, context));
  parts.push(`<img class="avatar" src="${context.image(`capture:${screen.bot.avatar}`)}" alt="">`);
  parts.push(`<h3 class="header"><span class="username">${plain(screen.bot.name)}</span>`
    + `<span class="bot-tag"><span class="bot-text">APP</span></span>`
    + `<time class="time">${escape(headerTime(context.now))}</time></h3>`);
  if (payload.content) parts.push(`<div class="content markup">${markdown(payload.content, context, "extended", true)}</div>`);
  const accessories: string[] = [];
  // Discord hides every embed of a message sent with SUPPRESS_EMBEDS; files they referenced show as attachments.
  const embeds = (payload.flags ?? 0) & SUPPRESS_EMBEDS ? [] : payload.embeds ?? [];
  const referenced = referencedFiles({ ...payload, embeds });
  const loose = screen.files.filter((name) => !referenced.has(name));
  if (!v2 && loose.length) accessories.push(attachments(loose, context));
  for (const embed of embeds) accessories.push(embedHtml(embed, context));
  if (payload.components?.length) {
    accessories.push(v2 ? `<div class="v2">${payload.components.map((item: any) => component(item, context)).join("")}</div>`
      : `<div class="components">${payload.components.map((row: any) => actionRow(row, context)).join("")}</div>`);
  }
  if (accessories.length) parts.push(`<div class="accessories">${accessories.join("")}</div>`);
  if (screen.ephemeral) parts.push(ephemeralNote());
  return `<div class="message${screen.ephemeral ? " ephemeral" : ""}${screen.invoked ? " has-reply" : ""}">${parts.join("")}</div>`;
}

// Discord shows only the time for a message sent today, which every screen is: it is sent at the screen's clock.
function headerTime(now: Date): string {
  return timestamp(Math.floor(now.getTime() / 1000), "t", now);
}

function invoked(details: NonNullable<Screen["invoked"]>, context: Draw): string {
  const avatar = defaultAvatar(details.user_id);
  return `<div class="reply"><span class="spine"></span><img class="reply-avatar" src="${context.image(avatar)}" alt="">`
    + `<span class="reply-name">${plain(details.user)}</span><span class="reply-used">used</span>`
    + `<span class="reply-command">${COMMAND_ICON}${escape(details.command.replace(/^\//, ""))}</span></div>`;
}

// Users without an avatar get one of Discord's six defaults, chosen from the snowflake.
function defaultAvatar(userId: string | undefined): string {
  const index = userId ? Number((BigInt(userId) >> 22n) % 6n) : 0;
  return `https://cdn.discordapp.com/embed/avatars/${index}.png`;
}

// Discord's apps icon, shown before the command a user ran.
const COMMAND_ICON = '<svg class="command-icon" viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" '
  + 'd="M4 4h6v6H4zM14 4h6v6h-6zM4 14h6v6H4zM14 14h6v6h-6z"/></svg>';

const EYE_ICON = '<svg class="eye" viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M12 5C5.6 5 2.2 '
  + '10.5 1.5 11.6a.8.8 0 0 0 0 .8C2.2 13.5 5.6 19 12 19s9.8-5.5 10.5-6.6a.8.8 0 0 0 0-.8C21.8 10.5 18.4 5 12 5Zm0 '
  + '11a4 4 0 1 1 0-8 4 4 0 0 1 0 8Zm0-2a2 2 0 1 0 0-4 2 2 0 0 0 0 4Z"/></svg>';

function ephemeralNote(): string {
  return `<div class="ephemeral-note">${EYE_ICON}<span>Only you can see this</span><span class="dot">•</span>`
    + `<a>Dismiss message</a></div>`;
}

function referencedFiles(payload: Record<string, any>): Set<string> {
  const names = new Set<string>();
  JSON.stringify(payload, (_key, value) => {
    if (typeof value === "string" && value.startsWith("attachment://")) names.add(value.slice("attachment://".length));
    return value;
  });
  return names;
}

function attachments(names: string[], context: Draw): string {
  return `<div class="attachments">${names.map((name) => IMAGE.test(name)
    ? `<img class="attachment-image" src="${context.attachment(name)}" alt="${escape(name)}">`
    : fileCard(name)).join("")}</div>`;
}

function fileCard(name: string): string {
  return `<div class="file"><span class="file-icon"></span><span class="file-name">${escape(name)}</span></div>`;
}

function color(value: number | null | undefined): string | null {
  return value == null ? null : `#${value.toString(16).padStart(6, "0")}`;
}

function media(url: string, context: Draw): string {
  return url.startsWith("attachment://") ? context.attachment(url.slice("attachment://".length)) : context.image(url);
}

function embedHtml(embed: Record<string, any>, context: Draw): string {
  for (const key of Object.keys(embed)) {
    if (!EMBED_KEYS.has(key) && embed[key] != null) throw new Error(`embed key ${key} is not rendered`);
  }
  const accent = color(embed.color);
  const thumbnail = embed.thumbnail?.url;
  const parts: string[] = [];
  if (embed.author?.name) {
    const icon = embed.author.icon_url ? `<img class="embed-author-icon" src="${media(embed.author.icon_url, context)}" alt="">` : "";
    parts.push(`<div class="embed-author embed-margin">${icon}<span class="embed-author-name">${plain(embed.author.name)}</span></div>`);
  }
  if (embed.title) {
    const title = markdown(embed.title, context, "normal");
    parts.push(`<div class="embed-title embed-margin">${embed.url ? `<a class="embed-title-link">${title}</a>` : title}</div>`);
  }
  if (embed.description) parts.push(`<div class="embed-description embed-margin">${markdown(embed.description, context, "extended")}</div>`);
  if (embed.fields?.length) parts.push(fields(embed.fields, Boolean(thumbnail), context));
  if (embed.image?.url) parts.push(`<div class="embed-media"><img class="embed-image" src="${media(embed.image.url, context)}" alt=""></div>`);
  if (thumbnail) parts.push(`<div class="embed-thumbnail"><img src="${media(thumbnail, context)}" alt=""></div>`);
  if (embed.footer?.text || embed.timestamp) {
    const icon = embed.footer?.icon_url ? `<img class="embed-footer-icon" src="${media(embed.footer.icon_url, context)}" alt="">` : "";
    const text = [embed.footer?.text ? plain(embed.footer.text) : "", embed.timestamp ? escape(embedTime(embed.timestamp, context.now)) : ""]
      .filter(Boolean).join('<span class="embed-footer-separator">•</span>');
    parts.push(`<div class="embed-footer embed-margin">${icon}<span class="embed-footer-text">${text}</span></div>`);
  }
  const style = accent ? ` style="border-inline-start-color:${accent}"` : "";
  return `<article class="embed markup"${style}><div class="embed-grid${thumbnail ? " has-thumbnail" : ""}">${parts.join("")}</div></article>`;
}

function embedTime(value: string, now: Date): string {
  const date = new Date(value);
  const today = date.toISOString().slice(0, 10) === now.toISOString().slice(0, 10);
  const time = timestamp(Math.floor(date.getTime() / 1000), "t", now);
  if (today) return `Today at ${time}`;
  return `${date.getUTCMonth() + 1}/${date.getUTCDate()}/${String(date.getUTCFullYear()).slice(2)}, ${time}`;
}

// Discord's inline field grid: up to three inline fields share a row (two beside a thumbnail) on a 12-column grid.
function fields(items: Record<string, any>[], thumbnail: boolean, context: Draw): string {
  const perRow = thumbnail ? 2 : 3;
  const rows: Record<string, any>[][] = [];
  for (const field of items) {
    const last = rows[rows.length - 1];
    if (field.inline && last && last[0].inline && last.length < perRow) last.push(field);
    else rows.push([field]);
  }
  const html = rows.flatMap((row) => row.map((field, index) => {
    const span = 12 / row.length;
    const column = `${1 + index * span} / ${1 + (index + 1) * span}`;
    return `<div class="embed-field" style="grid-column:${column}"><div class="embed-field-name">${markdown(field.name, context, "normal")}</div>`
      + `<div class="embed-field-value">${markdown(field.value, context, "extended")}</div></div>`;
  }));
  return `<div class="embed-fields">${html.join("")}</div>`;
}

function emojiHtml(emoji: Record<string, any> | undefined, context: Draw): string {
  if (!emoji) return "";
  if (emoji.id) return `<img class="component-emoji" src="${context.image(customEmoji(emoji.id, Boolean(emoji.animated)))}" alt="">`;
  return `<img class="component-emoji" src="${twemoji(emoji.name)}" alt="">`;
}

function actionRow(row: Record<string, any>, context: Draw): string {
  if (row.type !== 1) throw new Error(`component type ${row.type} is not rendered outside Components V2`);
  return `<div class="action-row">${row.components.map((item: any) => component(item, context)).join("")}</div>`;
}

const LINK_ICON = '<svg class="link-icon" viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M15 2a1 1 0 0 0 '
  + '0 2h3.6l-6.3 6.3a1 1 0 1 0 1.4 1.4L20 5.4V9a1 1 0 1 0 2 0V3a1 1 0 0 0-1-1h-6Z"/><path fill="currentColor" d="M5 4a3 3 '
  + '0 0 0-3 3v12a3 3 0 0 0 3 3h12a3 3 0 0 0 3-3v-6a1 1 0 1 0-2 0v6a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h6a1 1 '
  + '0 1 0 0-2H5Z"/></svg>';

const CHEVRON = '<svg class="chevron" viewBox="2 2 20 20" aria-hidden="true"><path fill="currentColor" '
  + 'd="M16.6 8.6 12 13.2 7.4 8.6 6 10l6 6 6-6z"/></svg>';

function button(item: Record<string, any>, context: Draw): string {
  const style = BUTTON_STYLES[item.style];
  if (!style || style === "premium") throw new Error(`button style ${item.style} is not rendered`);
  const label = item.label ? `<span class="button-label">${plain(item.label)}</span>` : "";
  const content = `${emojiHtml(item.emoji, context)}${label}${style === "link" ? LINK_ICON : ""}`;
  return `<button class="button ${style}${item.disabled ? " disabled" : ""}${item.label ? "" : " icon-only"}">${content}</button>`;
}

function select(item: Record<string, any>, context: Draw): string {
  const chosen = (item.options ?? []).filter((option: any) => option.default);
  const defaults = (item.default_values ?? []).map((value: any) =>
    value.type === "channel" ? `#${context.names[value.id] ?? "unknown"}` : `@${context.names[value.id] ?? "unknown-user"}`);
  let value: string;
  if (chosen.length) {
    value = chosen.map((option: any) => `${emojiHtml(option.emoji, context)}<span>${plain(option.label)}</span>`)
      .join('<span class="comma">, </span>');
    value = `<span class="select-value">${value}</span>`;
  } else if (defaults.length) {
    value = `<span class="select-value">${defaults.map((name: string) => `<span>${plain(name)}</span>`).join('<span class="comma">, </span>')}</span>`;
  } else {
    value = `<span class="select-placeholder">${plain(item.placeholder ?? "Make a selection")}</span>`;
  }
  return `<div class="select${item.disabled ? " disabled" : ""}">${value}${CHEVRON}</div>`;
}

function component(item: Record<string, any>, context: Draw): string {
  switch (item.type) {
    case 1: return actionRow(item, context);
    case 2: return button(item, context);
    case 4: return textInput(item);
    case 9: {
      const accessory = item.accessory?.type === 11 ? thumbnailComponent(item.accessory, context)
        : item.accessory?.type === 2 ? button(item.accessory, context) : "";
      if (item.accessory && !accessory) throw new Error(`section accessory type ${item.accessory.type} is not rendered`);
      return `<div class="section"><div class="section-text">${item.components.map((child: any) => component(child, context)).join("")}</div>`
        + `${accessory ? `<div class="section-accessory">${accessory}</div>` : ""}</div>`;
    }
    case 10: return `<div class="text-display markup">${markdown(item.content, context, "extended")}</div>`;
    case 11: return thumbnailComponent(item, context);
    case 12: {
      const items = item.items as any[];
      return `<div class="gallery gallery-${Math.min(items.length, 4)}">${items.map((entry) =>
        `<img class="gallery-item" src="${media(entry.media.url, context)}" alt="${escape(entry.description ?? "")}">`).join("")}</div>`;
    }
    case 13: return fileCard(String(item.file.url).replace("attachment://", ""));
    case 14: return `<div class="separator ${item.spacing === 2 ? "large" : "small"}${item.divider === false ? "" : " divider"}"></div>`;
    case 17: {
      const accent = color(item.accent_color);
      const style = accent ? ` style="border-inline-start-color:${accent}"` : "";
      return `<div class="container${accent ? " has-accent" : ""}"${style}>${item.components.map((child: any) => component(child, context)).join("")}</div>`;
    }
    default:
      if (SELECTS.has(item.type)) return select(item, context);
      throw new Error(`component type ${item.type} is not rendered`);
  }
}

function thumbnailComponent(item: Record<string, any>, context: Draw): string {
  return `<img class="thumbnail" src="${media(item.media.url, context)}" alt="${escape(item.description ?? "")}">`;
}

function textInput(item: Record<string, any>, label?: string, description?: string): string {
  const name = label ?? item.label;
  const value = item.value ? `<span class="input-value">${plain(item.value)}</span>`
    : `<span class="input-placeholder">${plain(item.placeholder ?? "")}</span>`;
  return `<div class="field"><div class="field-label">${plain(name ?? "")}${item.required === false ? "" : '<span class="required">*</span>'}</div>`
    + `${description ? `<div class="field-description">${plain(description)}</div>` : ""}`
    + `<div class="input${item.style === 2 ? " paragraph" : ""}">${value}</div></div>`;
}

function modalField(item: Record<string, any>, context: Draw): string {
  if (item.type === 1) {
    return item.components.map((child: any) => {
      if (child.type !== 4) throw new Error(`modal row component type ${child.type} is not rendered`);
      return textInput(child);
    }).join("");
  }
  if (item.type === 18) {
    const inner = item.component;
    if (inner.type === 4) return textInput(inner, item.label, item.description);
    if (SELECTS.has(inner.type)) {
      return `<div class="field"><div class="field-label">${plain(item.label)}</div>`
        + `${item.description ? `<div class="field-description">${plain(item.description)}</div>` : ""}${select(inner, context)}</div>`;
    }
    throw new Error(`modal label component type ${inner.type} is not rendered`);
  }
  if (item.type === 10) return `<div class="text-display markup">${markdown(item.content, context, "extended")}</div>`;
  throw new Error(`modal component type ${item.type} is not rendered`);
}

function modal(payload: Record<string, any>, context: Draw): string {
  const body = (payload.components ?? []).map((item: any) => modalField(item, context)).join("");
  return `<div class="modal"><div class="modal-header"><h2>${plain(payload.title)}</h2><span class="modal-close">✕</span></div>`
    + `<div class="modal-body">${body}</div><div class="modal-footer"><button class="button link-look">Cancel</button>`
    + `<button class="button primary">Submit</button></div></div>`;
}

export const STYLESHEET = join(import.meta.dir, "discord.css");

// gg sans and gg mono are Discord's fonts: never committed, captured into private/fonts (see FONTS).
export const FONTS = ["gg-sans-400", "gg-sans-400-italic", "gg-sans-500", "gg-sans-500-italic", "gg-sans-600",
  "gg-sans-600-italic", "gg-sans-700", "gg-sans-700-italic", "gg-sans-800", "gg-sans-800-italic", "gg-mono-400",
  "gg-mono-700"];

const styles = new Map<string, string>();

function stylesheet(fontsDir: string): string {
  const cached = styles.get(fontsDir);
  if (cached) return cached;
  const faces = FONTS.map((name) => {
    const [, family, weight, italic] = /^(gg-sans|gg-mono)-(\d{3})(-italic)?$/.exec(name)!;
    const data = readFileSync(join(fontsDir, `${name}.woff2`)).toString("base64");
    return `@font-face{font-family:"${family === "gg-sans" ? "gg sans" : "gg mono"}";font-weight:${weight};`
      + `font-style:${italic ? "italic" : "normal"};src:url(data:font/woff2;base64,${data}) format("woff2")}`;
  }).join("\n");
  const css = faces + "\n" + readFileSync(STYLESHEET, "utf8");
  styles.set(fontsDir, css);
  return css;
}

export function page(body: string, fontsDir: string): string {
  return `<!doctype html><html lang="en"><head><meta charset="utf-8"><style>${stylesheet(fontsDir)}</style></head>`
    + `<body>${body}</body></html>`;
}
