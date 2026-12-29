import { object } from "./monitor-summary.ts";
import { messageUrl, referenceLink } from "../messages/references.ts";
import { contextExcerpt } from "./context-excerpt.ts";

export const SECTION_NAMES = ["turn", "said_since", "conversation", "channel_since_last_claim", "reply_chain", "preceding"] as const;
export type SectionName = typeof SECTION_NAMES[number];

/** A live read of what people said in the channel after the turn's first message, made when the turn is shown. */
export interface ChannelReview {
  readonly status: "complete" | "unavailable";
  readonly messages: readonly Record<string, unknown>[];
  readonly through?: string;
  readonly more?: boolean;
  readonly reason?: string;
}

function boundedEntry(entry: Record<string, unknown>, budget: number) {
  const result: Record<string, unknown> = { ...entry, truncated: entry.truncated === true || entry.content_truncated === true };
  let size = JSON.stringify(result).length;
  // Old stored messages can contain arbitrarily large strings, arrays and nested attachments.
  while (size > budget) {
    const keys = Object.keys(result).filter((key) => key !== "message_id" && key !== "truncated" && key !== "read_more");
    const key = keys.sort((a, b) => (JSON.stringify(result[b])?.length ?? 0) - (JSON.stringify(result[a])?.length ?? 0))[0];
    if (!key) break;
    const value = result[key];
    result.truncated = true;
    if (typeof value === "string" && value.length > 32 && !["message_url", "author_reference"].includes(key)) {
      result[key] = value.slice(0, Math.max(0, value.length - Math.max(32, size - budget)));
    } else if (Array.isArray(value) && value.length > 1) {
      result[key] = value.slice(0, -1);
    } else {
      delete result[key];
    }
    size = JSON.stringify(result).length;
  }
  return result;
}

function section(entries: readonly Record<string, unknown>[], options: {
  readonly budget: number; readonly limit: number; readonly each?: number; readonly read: string; readonly compact?: boolean;
}) {
  const messages: Record<string, unknown>[] = [];
  const result = { messages, truncated: false, omitted_count: entries.length, read_more: options.read };
  const selected = entries.slice(-options.limit);
  result.truncated = selected.length < entries.length;
  for (const [index, entry] of selected.entries()) {
    const remaining = options.budget - JSON.stringify(result).length - 2;
    if (remaining < 180) { result.truncated = true; break; }
    const budget = Math.min(options.each ?? Math.floor(remaining / (selected.length - index)), remaining);
    const rendered = options.compact ?
      contextExcerpt(entry, Math.min(budget, Math.floor(remaining / (selected.length - index)))) :
      boundedEntry(entry, budget);
    if (!rendered) { result.truncated = true; continue; }
    result.messages.push(rendered);
    if (rendered.truncated) result.truncated = true;
  }
  result.omitted_count = entries.length - result.messages.length;
  return result;
}

const entries = (value: unknown) => Array.isArray(value) ? value.map(object) : [];

/** Build sections once per turn, including legacy payloads with repeated inline context. */
export function contextSections(messages: readonly Record<string, unknown>[]) {
  const last = messages.at(-1);
  if (!last) throw new RangeError("No authorized messages to render");
  const origin = last.discord_origin ? object(last.discord_origin) : {};
  const guild = typeof origin.guild_id === "string" ? origin.guild_id : origin.guild_id === null ? "@me" :
    typeof last.guild_id === "string" ? last.guild_id : undefined;
  const withReferences = (entry: Record<string, unknown>, sameChannel = true): Record<string, unknown> => {
    const { message_url: _previous, ...fields } = entry;
    const channel = typeof entry.channel_id === "string" ? entry.channel_id : sameChannel ? last.channel_id : undefined;
    const sourceGuild = typeof entry.guild_id === "string" ? entry.guild_id : channel === last.channel_id ? guild : undefined;
    return {
      ...fields,
      ...(sourceGuild !== undefined && /^(?:@me|\d{1,30})$/.test(sourceGuild) && typeof channel === "string" &&
        /^\d{1,30}$/.test(channel) && typeof entry.message_id === "string" && /^\d{1,30}$/.test(entry.message_id) ?
        { message_url: messageUrl(sourceGuild, channel, entry.message_id) } : {}),
      ...(typeof entry.author_id === "string" && /^\d{1,30}$/.test(entry.author_id) && typeof entry.author === "string" ?
        { author_reference: referenceLink({ kind: "user", id: entry.author_id, label: entry.author }) } : {}),
      ...(entry.mentioned_users ? { user_references: Object.fromEntries(Object.entries(object(entry.mentioned_users))
        .filter((pair): pair is [string, string] => /^\d{1,30}$/.test(pair[0]) && typeof pair[1] === "string")
        .map(([id, label]) => [id, referenceLink({ kind: "user", id, label })])) } : {}),
    };
  };
  const conversation = last.conversation ? object(last.conversation) : {};
  const transcript = entries(conversation.transcript).map(entry => withReferences(entry, false));
  const lastEntry = transcript.at(-1);
  const activity = typeof conversation.last_activity === "number" ? conversation.last_activity :
    typeof lastEntry?.sent_at === "string" ? Date.parse(lastEntry.sent_at) :
    typeof conversation.opened_at === "string" ? Date.parse(conversation.opened_at) : undefined;
  const recent = entries(conversation.recent).map(entry => withReferences(entry)).filter((entry) =>
    typeof lastEntry?.message_id !== "string" || typeof entry.message_id !== "string" ||
    BigInt(entry.message_id) > BigInt(lastEntry.message_id));
  const chain = messages.flatMap((message) => {
    const reply = message.reply_context ? object(message.reply_context) : {};
    const all = entries(reply.messages);
    return message.channel_policy === "normal" ? all.slice(-1) : all;
  });
  const unique = [...new Map(chain.map((entry) => [entry.message_id, entry])).values()].map(entry => withReferences(entry));
  const turn = messages.map((message) => Object.fromEntries(Object.entries(message)
    .filter(([key]) => !["conversation", "reply_context", "preceding", "turn", "discord_origin", "preparation_complete"].includes(key)))).map(entry => withReferences(entry));
  const preceding = messages.flatMap((message) => entries(message.preceding)).map(entry => withReferences(entry));
  return {
    turn,
    conversation: [{
      request: conversation.request, decided: conversation.decided, waiting_on: conversation.waiting_on, result: conversation.result,
      relation: conversation.relation,
      topic_id: conversation.topic_id, topic_binding: conversation.topic_binding, binding_via: conversation.binding_via,
      joins_on_reply: conversation.joins_on_reply, participants: conversation.participants, places: conversation.places,
      other_topics: conversation.other_topics,
      context_status: conversation.context_status, context_read: conversation.context_read,
      topic: conversation.topic, summary: conversation.summary ?? conversation.topic, state: conversation.state,
      hold_reason: conversation.hold_reason, recently_resolved: conversation.recently_resolved,
      anchor_message_id: conversation.anchor_message_id, opened_at: conversation.opened_at,
      idle_ms: activity === undefined ? undefined : Math.max(0, Date.now() - activity),
      earlier_entries: Math.max(Number(conversation.earlier_entries) || 0, transcript.length - 6, 0), transcript,
      read_more: conversation.read_more,
    }],
    channel_since_last_claim: recent,
    reply_chain: unique,
    preceding,
  };
}

export function renderTurn(messages: readonly Record<string, unknown>[], saidSince?: ChannelReview): string {
  const sections = contextSections(messages);
  const last = messages.at(-1);
  if (!last) throw new RangeError("No authorized messages to render");
  const ids = messages.map((message) => message.message_id).join(",");
  const command = `ack show inbound ${ids}`;
  const read = (name: SectionName) => `${command} --section ${name} --offset 0`;
  const conversation = sections.conversation[0];
  const transcript = entries(conversation?.transcript);
  // Text first: an answer's words survive the budget before its metadata does.
  const conversationSection = section(transcript, { budget: 2400, limit: 6, compact: true, read: read("conversation") });
  const conversationData = boundedEntry({ ...conversation, transcript: conversationSection.messages,
    truncated: conversationSection.truncated || Number(conversation?.earlier_entries) > 0,
    read_more: read("conversation"), show: conversation?.read_more }, 5000);
  const statuses = messages.flatMap((message) => {
    const context = message.reply_context ? object(message.reply_context) : {};
    return typeof context.status === "string" ? [{ message_id: message.message_id, status: context.status.slice(0, 100) }] : [];
  });
  const reply = {
    ...section(sections.reply_chain, {
      budget: 5960 - JSON.stringify(statuses).length,
      limit: last.channel_policy === "normal" ? 1 : 6, read: read("reply_chain"),
    }),
    source_statuses: statuses,
  };
  if (statuses.some((item) => item.status !== "complete" && item.status !== "parent_only")) reply.truncated = true;
  const result = {
    channel_id: last.channel_id, message_ids: messages.map((message) => message.message_id),
    reply_to: last.message_id,
    turn: section(sections.turn, { budget: 8000, limit: 10, read: read("turn") }),
    ...(saidSince ? { said_since: saidSince.status === "complete" ?
      { ...section(saidSince.messages, { budget: 3000, limit: 10, each: 500, compact: true, read: read("said_since") }),
        ...(saidSince.more ? { more: true } : {}) } :
      { status: "unavailable", reason: saidSince.reason } } : {}),
    conversation: conversationData,
    channel_since_last_claim: section(sections.channel_since_last_claim, { budget: 2000, limit: 10, each: 700, compact: true, read: read("channel_since_last_claim") }),
    reply_chain: reply,
    preceding: section(sections.preceding, { budget: 1500, limit: 5, each: 280, read: read("preceding") }),
  };
  let text = JSON.stringify(result);
  for (const name of ["preceding", "channel_since_last_claim", "reply_chain"] as const) {
    while (text.length > 19_990 && result[name].messages.length) {
      result[name].messages.shift();
      result[name].omitted_count++;
      result[name].truncated = true;
      text = JSON.stringify(result);
    }
  }
  // Only strip continuations after the total budget has made its last cut.
  for (const name of ["turn", "conversation", "said_since", "preceding", "channel_since_last_claim", "reply_chain"] as const) {
    const part: Record<string, unknown> | undefined = result[name];
    if (!part || part.truncated || part.omitted_count || part.more || part.status === "unavailable") continue;
    delete part.read_more;
    if ((name === "preceding" || (name === "channel_since_last_claim" && !conversation?.context_status) || (name === "reply_chain" && !statuses.length))
        && !result[name].messages.length) Reflect.deleteProperty(result, name);
  }
  return `ACK_TURN ${JSON.stringify(result)}`;
}

/** Detail pages retain the complete stored section; offset is a character offset in its JSON. */
export function detailPage(value: unknown, command: string, offset = 0): string {
  const full = JSON.stringify(value);
  const content = full.slice(offset, offset + 6000);
  const next = offset + content.length;
  return JSON.stringify({
    offset, content, truncated: next < full.length,
    read_more: next < full.length ? `${command} --offset ${next}` : null,
  });
}
