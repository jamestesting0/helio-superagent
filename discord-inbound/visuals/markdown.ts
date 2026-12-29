// Discord markdown to HTML: discord-markdown-parser's grammar plus Discord's list syntax, which the library lacks
// and EloBot uses ("1." and "-" lines). Rendering follows the Discord client's markup (classes in discord.css).
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join } from "node:path";
import { rules, rulesExtended, SimpleMarkdown } from "discord-markdown-parser";

export type Context = {
  names: Record<string, string>;   // user, role and channel id -> display name
  now: Date;                       // the screen's clock: relative timestamps and "Today"
  image: (url: string) => string;  // url -> data: URI (throws when it cannot be resolved)
};

type Node = { type: string; [key: string]: any };

const ITEM = /^( *)([-*]|\d{1,9}\.) +([^\n]*)(?:\n|$)/;
const LIST = /^(?: *(?:[-*]|\d{1,9}\.) +[^\n]*(?:\n|$))+/;

// Discord parses a list only at the start of a line, like headings and subtext.
const list = {
  order: SimpleMarkdown.defaultRules.heading.order - 0.25,
  match: (source: string, state: any) =>
    state.prevCapture == null || state.prevCapture[0].endsWith("\n") ? LIST.exec(source) : null,
  parse: (capture: RegExpExecArray, parse: any, state: any) => {
    const lines: { indent: number; marker: string; text: string }[] = [];
    let rest = capture[0];
    for (let item = ITEM.exec(rest); item; item = ITEM.exec(rest)) {
      lines.push({ indent: item[1].length, marker: item[2], text: item[3] });
      rest = rest.slice(item[0].length);
    }
    const lists: Node[] = [];  // a change between numbered and bulleted lines starts a new list
    for (let index = 0; index < lines.length;) {
      const next = nest(lines, index, parse, state);
      lists.push(next.node);
      index = next.next;
    }
    return lists;
  },
};

function nest(lines: { indent: number; marker: string; text: string }[], start: number, parse: any, state: any) {
  const base = lines[start].indent;
  const ordered = /\d/.test(lines[start].marker);
  const node: Node = { type: "list", ordered, start: ordered ? parseInt(lines[start].marker, 10) : 1, items: [] };
  let index = start;
  while (index < lines.length && lines[index].indent >= base
         && !(lines[index].indent === base && /\d/.test(lines[index].marker) !== ordered)) {
    if (lines[index].indent > base) {
      const child = nest(lines, index, parse, state);
      node.items[node.items.length - 1].push(child.node);
      index = child.next;
      continue;
    }
    node.items.push(parse(lines[index].text, { ...state, inline: true, prevCapture: null }));
    index += 1;
  }
  return { node, next: index };
}

const normal = SimpleMarkdown.parserFor({ ...rules, list } as any);
const extended = SimpleMarkdown.parserFor({ ...rulesExtended, list } as any);

export function escape(text: string): string {
  return text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}

const emojiCache = new Map<string, string>();
const twemojiDir = dirname(createRequire(import.meta.url).resolve("@twemoji/svg/package.json"));

// Twemoji names a sequence by its code points, dropping U+FE0F unless the sequence has a zero-width joiner.
export function twemoji(glyph: string): string {
  const text = glyph.includes("‍") ? glyph : glyph.replace(/️/g, "");
  const name = [...text].map((char) => char.codePointAt(0)!.toString(16)).join("-");
  const cached = emojiCache.get(name);
  if (cached) return cached;
  let svg: Buffer;
  try {
    svg = readFileSync(join(twemojiDir, `${name}.svg`));
  } catch {
    throw new Error(`emoji ${JSON.stringify(glyph)} (${name}) is not in @twemoji/svg`);
  }
  const uri = `data:image/svg+xml;base64,${svg.toString("base64")}`;
  emojiCache.set(name, uri);
  return uri;
}

// Unicode emoji, including keycaps, flags, skin tones and ZWJ sequences.
const EMOJI = /\p{Regional_Indicator}\p{Regional_Indicator}|[#*0-9]\uFE0F?\u20E3|\p{Extended_Pictographic}[\uFE0F\p{Emoji_Modifier}]*(?:\u200D\p{Extended_Pictographic}[\uFE0F\p{Emoji_Modifier}]*)*/gu;

// Text Discord shows without markdown (names, labels, placeholders) still draws Unicode emoji as images.
export function plain(text: string): string {
  let html = "", last = 0;
  for (const match of text.matchAll(EMOJI)) {
    html += escape(text.slice(last, match.index)) + `<img class="emoji plain" alt="${escape(match[0])}" src="${twemoji(match[0])}">`;
    last = match.index! + match[0].length;
  }
  return html + escape(text.slice(last));
}

export function customEmoji(id: string, animated: boolean): string {
  return `https://cdn.discordapp.com/emojis/${id}.${animated ? "gif" : "png"}?size=96`;
}

const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
  "November", "December"];
const DAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];

function clock(date: Date, seconds = false): string {
  const hours = date.getUTCHours() % 12 || 12;
  const minutes = String(date.getUTCMinutes()).padStart(2, "0");
  const tail = seconds ? `:${String(date.getUTCSeconds()).padStart(2, "0")}` : "";
  return `${hours}:${minutes}${tail} ${date.getUTCHours() < 12 ? "AM" : "PM"}`;
}

function relative(date: Date, now: Date): string {
  const seconds = Math.round((date.getTime() - now.getTime()) / 1000);
  const steps: [number, string][] = [[60, "second"], [60, "minute"], [24, "hour"], [30, "day"], [12, "month"],
    [Infinity, "year"]];
  let value = Math.abs(seconds);
  let unit = "second";
  for (const [size, name] of steps) {
    unit = name;
    if (value < size) break;
    value = Math.round(value / size);
  }
  const phrase = `${value} ${unit}${value === 1 ? "" : "s"}`;
  return seconds >= 0 ? `in ${phrase}` : `${phrase} ago`;
}

// Discord's en-US formats; screens render in UTC so a review never depends on the reviewer's or the host's zone.
export function timestamp(seconds: number, style: string | undefined, now: Date): string {
  const date = new Date(seconds * 1000);
  const day = `${MONTHS[date.getUTCMonth()]} ${date.getUTCDate()}, ${date.getUTCFullYear()}`;
  switch (style ?? "f") {
    case "t": return clock(date);
    case "T": return clock(date, true);
    case "d": return `${date.getUTCMonth() + 1}/${date.getUTCDate()}/${date.getUTCFullYear()}`;
    case "D": return day;
    case "F": return `${DAYS[date.getUTCDay()]}, ${day} at ${clock(date)}`;
    case "R": return relative(date, now);
    default: return `${day} at ${clock(date)}`;
  }
}

function nodes(content: Node[] | Node | string, context: Context): string {
  if (typeof content === "string") return escape(content);
  if (!Array.isArray(content)) return node(content, context);
  return content.map((item) => node(item, context)).join("");
}

function node(item: Node, context: Context): string {
  const inner = () => nodes(item.content, context);
  switch (item.type) {
    case "text": return escape(item.content);
    case "br": case "newline": return "<br>";
    case "escape": return escape(item.content ?? "");
    case "strong": return `<strong>${inner()}</strong>`;
    case "em": return `<em>${inner()}</em>`;
    case "u": case "underline": return `<u>${inner()}</u>`;
    case "strikethrough": return `<s>${inner()}</s>`;
    case "inlineCode": return `<code class="inline">${plain(item.content)}</code>`;
    case "codeBlock": return `<pre><code class="code-block">${plain(item.content)}</code></pre>`;
    case "blockQuote":
      return `<div class="blockquote"><div class="blockquote-divider"></div><blockquote>${inner()}</blockquote></div>`;
    case "spoiler": return `<span class="spoiler">${inner()}</span>`;
    case "heading": return `<h${item.level}>${inner()}</h${item.level}>`;
    case "subtext": return `<small>${inner()}</small>`;
    case "list": {
      const tag = item.ordered ? "ol" : "ul";
      const start = item.ordered && item.start !== 1 ? ` start="${item.start}"` : "";
      const width = item.ordered ? ` style="--total-characters:${String(item.start + item.items.length - 1).length}"` : "";
      return `<${tag}${start}${width}>${item.items.map((entry: Node[]) => `<li>${nodes(entry, context)}</li>`).join("")}</${tag}>`;
    }
    case "url": case "autolink": case "link": {
      const label = item.type === "link" ? inner() : escape(item.target);
      return `<a>${label}</a>`;
    }
    case "user": return mention("@", context.names[item.id], "unknown-user");
    case "role": return mention("@", context.names[item.id], "unknown-role");
    case "channel": return mention("#", context.names[item.id], "unknown");
    case "everyone": return mention("@", "everyone", "");
    case "here": return mention("@", "here", "");
    case "slashCommand": return mention("/", item.fullName, "");
    case "timestamp":
      return `<span class="timestamp-inline">${escape(timestamp(Number(item.timestamp), item.format, context.now))}</span>`;
    case "emoji":
      return `<img class="emoji" alt=":${escape(item.name)}:" src="${context.image(customEmoji(item.id, Boolean(item.animated)))}">`;
    case "twemoji": return `<img class="emoji" alt="${escape(item.name)}" src="${twemoji(item.name)}">`;
    case "emoticon": return escape(item.content);
    case "guildNavigation": return mention("", item.id ? "Channels & Roles" : "Browse Channels", "");
    default: throw new Error(`markdown node ${item.type} is not rendered`);
  }
}

function mention(prefix: string, name: string | undefined, unknown: string): string {
  return `<span class="mention">${escape(prefix + (name ?? unknown))}</span>`;
}

// Discord makes a message of only emoji (up to 30) large: "jumbo" emoji.
function jumbo(parsed: Node[]): boolean {
  const meaningful = parsed.filter((item) => !(item.type === "text" && !item.content.trim()));
  return meaningful.length > 0 && meaningful.length <= 30 && meaningful.every((item) => item.type === "emoji" || item.type === "twemoji");
}

export function markdown(text: string, context: Context, mode: "normal" | "extended" = "normal", allowJumbo = false): string {
  const parsed = (mode === "extended" ? extended : normal)(text, { inline: true }) as Node[];
  const html = nodes(parsed, context);
  return allowJumbo && jumbo(parsed) ? html.replace(/class="emoji"/g, 'class="emoji jumbo"') : html;
}
