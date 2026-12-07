import type { Rest } from "../discord/rest.ts";
import { object } from "../delivery/monitor-summary.ts";
import { omitLinks } from "./images.ts";

export interface EvidenceMessage {
  readonly message_id: string;
  readonly author_id: string;
  readonly author: string;
  readonly sent_at: string;
  readonly reply_to?: string;
  readonly content: string;
  readonly bot: boolean;
}

export const id = (value: unknown): value is string => typeof value === "string" && /^\d{1,30}$/.test(value);

function componentEvidence(value: unknown, depth = 0): string[] {
  if (!Array.isArray(value) || depth >= 4) return [];
  return value.slice(0, 25).flatMap(value => {
    const item = object(value);
    return [
      ...[item.content, item.label, item.placeholder].filter((text): text is string => typeof text === "string"),
      ...componentEvidence(item.components, depth + 1),
      ...componentEvidence(item.accessory ? [item.accessory] : [], depth + 1),
    ];
  });
}

export function evidence(value: unknown, channel: string): EvidenceMessage {
  const item = object(value), author = object(item.author);
  const reference = item.message_reference == null ? {} : object(item.message_reference);
  if (!id(item.id) || item.channel_id !== channel || !id(author.id) ||
      typeof item.content !== "string" || typeof item.timestamp !== "string" ||
      !Number.isFinite(Date.parse(item.timestamp))) throw new TypeError("Context message identity is invalid");
  const member = item.member == null ? {} : object(item.member);
  const name = member.nick ?? author.global_name ?? author.username;
  const embeds = Array.isArray(item.embeds) ? item.embeds : [];
  const details = embeds.flatMap(value => {
    const embed = object(value);
    if (embed.type !== undefined && embed.type !== "rich") return [];
    const fields = Array.isArray(embed.fields) ? embed.fields.flatMap(value => {
      const field = object(value); return [field.name, field.value];
    }) : [];
    return [embed.title, embed.description, ...fields].filter((text): text is string => typeof text === "string");
  });
  return {
    message_id: item.id, author_id: author.id, author: typeof name === "string" ? name.slice(0, 80) : author.id,
    sent_at: item.timestamp, bot: author.bot === true,
    ...(reference.type !== 1 && id(reference.message_id) ? { reply_to: reference.message_id } : {}),
    content: omitLinks([item.content, ...details, ...componentEvidence(item.components)].join("\n")),
  };
}

export const CHANNEL_PAGE = 100;

/** What people said in a channel after a message: one page, oldest first, as link-free evidence. */
export interface ChannelSince {
  readonly messages: readonly (EvidenceMessage & { readonly attachment_count: number })[];
  /** The newest message ID read, filtered or not: how far a reader has seen. */
  readonly through: string;
  /** The page was full, so newer messages may remain unread. */
  readonly more: boolean;
}

export async function channelSince(rest: Rest, channel: string, after: string): Promise<ChannelSince> {
  const page = await rest<unknown>(`/channels/${channel}/messages?after=${after}&limit=${CHANNEL_PAGE}`);
  if (!Array.isArray(page) || page.length > CHANNEL_PAGE) throw new TypeError("Channel history page is invalid");
  const items = page.map(object).filter(item => id(item.id) && BigInt(item.id) > BigInt(after))
    .sort((a, b) => BigInt(String(a.id)) > BigInt(String(b.id)) ? 1 : -1);
  // Only people's own messages count; bots, webhooks and system events are not part of the conversation.
  const said = items.filter(item => object(item.author).bot !== true && item.webhook_id == null && (item.type === 0 || item.type === 19));
  return {
    messages: said.map(item => ({ ...evidence(item, channel),
      attachment_count: Array.isArray(item.attachments) ? item.attachments.length : 0 })),
    through: String(items.at(-1)?.id ?? after),
    more: page.length === CHANNEL_PAGE,
  };
}
