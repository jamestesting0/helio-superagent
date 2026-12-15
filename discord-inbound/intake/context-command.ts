import { Delivery } from "../delivery/delivery.ts";
import { redactBlocked } from "../delivery/moderation.ts";
import { contextExcerpt } from "../delivery/context-excerpt.ts";
import { object } from "../delivery/monitor-summary.ts";
import { Conversations } from "../conversations/conversations.ts";
import { cachedReads, discordRest, DiscordRestError, IgnoredChannelError, type Rest } from "../discord/rest.ts";
import { filterConfig, reauthorize, validateChannelPolicy } from "./authorization.ts";
import { ChannelAccess } from "../admin/runtime-access.ts";
import { discordLink } from "../messages/images.ts";
import { policyValues, runtimePolicy } from "./runtime-policy.ts";
import { evidence, id, type EvidenceMessage } from "../messages/channel-since.ts";
import { existsSync } from "node:fs";
import { join } from "node:path";

// A message link grants only its message ID, never a history lookup for its channel.
function reference(content: string, target: string, configured: string | undefined) {
  for (const [token] of content.matchAll(/<#\d+>|\bhttps?:\/\/[^\s<>"`]+/gi)) {
    if (token === `<#${target}>` && configured) return { guild: configured, channel: target, history: true };
    const link = discordLink(token);
    const match = link && /^https:\/\/discord\.com\/channels\/(\d+|@me)\/(\d+)(?:\/(\d+))?/.exec(link);
    if (match && (match[3] ?? match[2]) === target) {
      return { guild: match[1]!, channel: match[2]!, history: !match[3] };
    }
  }
}

// A trusted reply may select a reference seen in the direct parent at intake.
// Match it again live so edits and deleted messages cannot redirect a read.
async function replyReference(rest: Rest, saved: Record<string, unknown>, root: EvidenceMessage,
  channel: string, guild: unknown, target: string, blocked: (author: string) => boolean) {
  const denied = new RangeError("Direct reply reference unavailable or changed");
  const parentId = root.reply_to;
  if (!saved.reply_context) throw denied;
  const chain = object(saved.reply_context).messages;
  if (!Array.isArray(chain) || !chain.length) throw denied;
  const parent = object(chain.at(-1));
  if (!id(parentId) || parentId !== object(saved.discord_origin).reply_to ||
      parent.message_id !== parentId || parent.channel_id !== channel || !id(parent.author_id) ||
      blocked(parent.author_id) || typeof parent.content !== "string") throw denied;
  const configured = policyValues().HELIO_ADMIN_GUILD;
  const seen = reference(parent.content, target, configured);
  if (!seen) throw denied;
  const live = object(await rest<unknown>(`/channels/${channel}/messages/${parentId}`));
  const edited = live.edited_timestamp;
  if (live.id !== parentId || live.channel_id !== channel || (live.guild_id != null && live.guild_id !== guild) ||
      object(live.author).id !== parent.author_id || typeof live.content !== "string" ||
      (edited != null && !(typeof edited === "string" && Date.parse(edited) <= Date.parse(root.sent_at)))) throw denied;
  const current = reference(live.content, target, configured);
  if (!current || current.guild !== seen.guild || current.channel !== seen.channel || current.history !== seen.history) throw denied;
  return { content: live.content, author: parent.author_id, id: parentId };
}

async function linkedContext(rest: Rest, content: string, target: string, actor: string,
  source: string, sourceGuild: unknown, cfg: ReturnType<typeof filterConfig>) {
  const configured = policyValues().HELIO_ADMIN_GUILD;
  const ref = reference(content, target, configured);
  const denied = new RangeError("Discord reference unavailable or outside current scope");
  if (!ref) throw denied;
  const { guild, channel, history } = ref;
  const access = new ChannelAccess({ actor, guild }, rest, cfg);
  const dm = sourceGuild === null;
  if (dm) {
    const chat = await access.channel(source);
    if (chat.id !== source || chat.type !== 1 || chat.guild_id != null ||
        chat.recipients?.length !== 1 || chat.recipients[0]?.id !== actor) throw denied;
  }
  if (guild === "@me") {
    if (!dm || channel !== source) throw denied;
  } else {
    if (!id(configured) || guild !== configured || (!dm && sourceGuild !== guild)) throw denied;
    const chat = await access.channel(channel);
    if (chat.id !== channel || chat.guild_id !== guild || ![0, 5, 10, 11, 12].includes(chat.type)) throw denied;
    const thread = [10, 11, 12].includes(chat.type);
    if (thread && !id(chat.parent_id)) throw denied;
    const parent = thread ? await access.channel(chat.parent_id!) : chat;
    if (parent.id !== (thread ? chat.parent_id : channel) || parent.guild_id !== guild ||
        !Array.isArray(parent.permission_overwrites)) throw denied;
    const allowed = dm || source === channel ? await access.canRead(channel) : await access.visibleToEveryone(channel);
    if (!allowed) throw denied;
  }
  const path = `/channels/${channel}/messages`;
  const page = history ? await rest<unknown>(`${path}?limit=20`) : [await rest<unknown>(`${path}/${target}`)];
  if (!Array.isArray(page) || page.length > 20) throw denied;
  return page.map(body => {
    const message = evidence(body, channel);
    const location = object(body).guild_id;
    if ((!history && message.message_id !== target) || (location != null && location !== guild)) throw denied;
    return { ...message, message_url: `https://discord.com/channels/${guild}/${channel}/${message.message_id}` };
  });
}

/** A separate CLI read keeps optional history and its deadline out of intake preparation. */
export async function contextCommand(args: readonly string[]): Promise<number> {
  const state = process.env.DORI_STATE_DIR, token = process.env.DORI_DISCORD_TOKEN;
  const rootId = args[2];
  const targetId = args[3];
  const fromReply = args.length === 5 && args[4] === "--reply";
  const valid = args.length === 3 || ((args.length === 4 || fromReply) && id(targetId));
  if (!valid || args[0] !== "context" || args[1] !== "inbound" || !id(rootId) || !state) {
    console.error("Usage: ack context inbound ID [LINKED_MESSAGE_OR_CHANNEL_ID [--reply]]; requires DORI_STATE_DIR");
    return 2;
  }
  if (!token || !existsSync(join(state, "discord-delivery.sqlite"))) {
    console.error("ACK_EVIDENCE_REFUSED source state or Discord credentials unavailable");
    return 1;
  }
  const queue = new Delivery(join(state, "discord-delivery.sqlite"));
  const store = new Conversations(join(state, "discord-conversations.sqlite"));
  const signal = AbortSignal.timeout(10_000);
  const revision = runtimePolicy()?.revision;
  const raw = cachedReads(discordRest(token));
  const rest: Rest = (path, init) => raw(path, { ...init, signal });
  const messages = new Map<string, EvidenceMessage>();
  let status = "complete";
  let source_status = "unchanged";
  let withheld = false;
  let parent: Awaited<ReturnType<typeof replyReference>> | undefined;
  const output = () => {
    const entries: Record<string, unknown>[] = [];
    let text = 0;
    for (const entry of messages.values()) {
      const exact = entry.message_id === targetId;
      const rendered = contextExcerpt({ ...entry }, Math.min(exact ? 9900 : 900, 10_000 - JSON.stringify(entries).length),
        exact ? 8000 : 500);
      if (!rendered || typeof rendered.content !== "string" || text + rendered.content.length > 8000) {
        if (status === "complete") status = "character_limit";
        break;
      }
      text += rendered.content.length;
      entries.push(rendered);
    }
    // Budget the newest messages first, then show the retained conversation in reading order.
    if (targetId) entries.reverse();
    console.log(`ACK_EVIDENCE ${JSON.stringify({ context_evidence: {
      root_id: rootId, ...(parent ? { reference_source_id: parent.id } : {}), provenance: "live_refetch", observed_at: new Date().toISOString(),
      policy_revision: revision, status, source_status, messages: entries, omitted_count: messages.size - entries.length,
    } })}`);
  };
  try {
    queue.check(rootId);
    const source = queue.pending("inbound").find(item => item.id === rootId);
    if (!source) throw new RangeError("Source is not pending or accepted");
    const saved = object(JSON.parse(source.payload)), origin = object(saved.discord_origin);
    const cfg = filterConfig(process.env, store.intakeCallbacks());
    cfg.botId = (await rest<{ id: string }>("/users/@me")).id;
    await validateChannelPolicy(cfg, rest, () => undefined);
    signal.throwIfAborted();
    const authorized = await reauthorize(source.payload, cfg, rest);
    if (!authorized || queue.moderation.isBlocked(authorized.author_id)) throw new RangeError("Source is outside current policy");
    if (targetId && authorized.role !== "OWNER_REQUEST" && authorized.role !== "TRUSTED_REQUEST") {
      throw new RangeError("Linked context requires an owner or trusted request");
    }
    const channel = authorized.channel_id;
    const live = await rest<unknown>(`/channels/${channel}/messages/${rootId}`);
    const root = evidence(live, channel);
    if (root.message_id !== rootId || root.author_id !== authorized.author_id) throw new TypeError("Source identity changed");
    if (typeof origin.content_sha256 === "string" && typeof object(live).content === "string") {
      source_status = new Bun.CryptoHasher("sha256").update(String(object(live).content)).digest("hex") === origin.content_sha256 ?
        "unchanged" : "edited";
    }
    if (targetId) {
      if (typeof origin.content_sha256 !== "string" || source_status !== "unchanged") {
        throw new RangeError("Message reference requires an unchanged human request");
      }
      if (fromReply) {
        const ref = object(object(live).message_reference);
        if (ref.channel_id !== channel || (ref.guild_id != null && ref.guild_id !== origin.guild_id)) {
          throw new RangeError("Reply is outside the request channel");
        }
        parent = await replyReference(rest, saved, root, channel, origin.guild_id, targetId, user => queue.moderation.isBlocked(user));
      }
      const linked = await linkedContext(rest, parent?.content ?? String(object(live).content),
        targetId, root.author_id, channel, origin.guild_id, cfg);
      for (const entry of linked) messages.set(entry.message_id, entry);
      if (linked.length === 20) status = "page_limit";
    } else {
      const ancestors: EvidenceMessage[] = [];
      const visited = new Set([rootId]);
      let target = root.reply_to;
      while (target && ancestors.length < 4) {
        if (visited.has(target)) { status = "cycle"; break; }
        visited.add(target);
        let body: unknown;
        try { body = await rest<unknown>(`/channels/${channel}/messages/${target}`); }
        catch (error) {
          if (!(error instanceof DiscordRestError) || error.status !== 404) throw error;
          status = "reply_unavailable"; break;
        }
        const value = evidence(body, channel);
        if (value.message_id !== target) throw new TypeError("Reply target identity changed");
        ancestors.push(value);
        target = value.reply_to;
      }
      if (target && ancestors.length === 4) status = "depth_limit";
      for (const value of ancestors.reverse()) messages.set(value.message_id, value);
      const page = await rest<unknown>(`/channels/${channel}/messages?before=${rootId}&limit=20`);
      if (!Array.isArray(page) || page.length > 20) throw new TypeError("Context history page is invalid");
      const recent = page.map(value => evidence(value, channel))
        .sort((a, b) => BigInt(a.message_id) > BigInt(b.message_id) ? -1 : 1);
      for (const entry of recent) {
        const age = Date.parse(root.sent_at) - Date.parse(entry.sent_at);
        if (BigInt(entry.message_id) >= BigInt(rootId) || age < 0 || age > 300_000) continue;
        if (!messages.has(entry.message_id)) messages.set(entry.message_id, entry);
      }
      if (page.length === 20 && status === "complete") status = "page_limit";
    }
    signal.throwIfAborted();
    if (runtimePolicy()?.revision !== revision) throw new IgnoredChannelError(channel);
    queue.check(rootId);
    if (parent && queue.moderation.isBlocked(parent.author)) throw new RangeError("Reply author is now blocked");
    if (queue.moderation.isBlocked(authorized.author_id)) throw new RangeError("Source author is now blocked");
    if (queue.pending("inbound").find(item => item.id === rootId)?.payload !== source.payload) {
      throw new RangeError("Source changed while context was read");
    }
    for (const [key, value] of messages) {
      const redacted = object(redactBlocked(value, user => queue.moderation.isBlocked(user)));
      messages.set(key, { ...value, content: typeof redacted.content === "string" ? redacted.content : "" });
    }
  } catch (error) {
    if (!(error instanceof Error)) throw error;
    if (error instanceof IgnoredChannelError || runtimePolicy()?.revision !== revision) {
      messages.clear(); withheld = true; status = "policy_changed";
    } else if (signal.aborted) {
      messages.clear(); status = "timeout";
    } else if (error instanceof DiscordRestError) {
      messages.clear(); status = error.status === 404 ? "deleted_or_unavailable" : "unavailable";
    } else if (error instanceof RangeError || error instanceof TypeError) {
      messages.clear(); withheld = true; status = error.message;
    } else {
      messages.clear(); withheld = true; status = error.message;
    }
  } finally {
    queue.close(); store.dispose();
  }
  output();
  return withheld ? 1 : 0;
}
