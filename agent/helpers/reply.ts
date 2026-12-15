import { Discord } from "./vendor/dori-mode/scripts/src/messenger/discord.ts";
import { outgoingText } from "./discord-text.ts";
import { fetchHttp } from "./vendor/dori-mode/scripts/src/messenger/http.ts";
import { realClock } from "./vendor/dori-mode/scripts/src/run.ts";

type Target = { readonly channel_id: string; readonly message_id: string };

export async function sendReply(discord: Discord, target: Target, text: string, mentionUsers: readonly string[] = []) {
  return postReply(discord, target, outgoingText(text), mentionUsers);
}

/** Send the exact text recorded for replay. Only explicitly allowed users can be pinged by name. */
async function postReply(discord: Discord, target: Target, content: string, mentionUsers: readonly string[]) {
  if (!/^[0-9]+$/.test(target.channel_id) || !/^[0-9]+$/.test(target.message_id) ||
      mentionUsers.some((id) => !/^[0-9]+$/.test(id))) {
    throw new TypeError("Expected inbound Discord channel_id and message_id snowflakes");
  }
  const users = [...new Set(mentionUsers)].slice(0, 100);
  return (await discord.call<{ id: string }>("POST", `/channels/${target.channel_id}/messages`, {
    content,
    message_reference: {
      type: 0,
      channel_id: target.channel_id,
      message_id: target.message_id,
      fail_if_not_exists: true,
    },
    allowed_mentions: { parse: [], replied_user: true, ...(users.length ? { users } : {}) },
  })).id;
}

const USAGE = "Usage: bun reply.ts CHANNEL_ID MESSAGE_ID (--text-file PATH | TEXT) [--event KEY --disposition final|progress|question [--waiting-on TEXT] [--job KEY] [--issue URL] [--topic TOPIC]] [--covers ID,...] [--seen ID,...] [--ping ID,...]; events require DORI_STATE_DIR";

// --text-file keeps reply text away from any shell: inside a shell command string, `code` and $(...) are executed and vanish.
export function parseArgs(argv: readonly string[]):
  { channel_id: string; message_id: string; text: string; text_file?: string; event?: string; covers: string[]; seen: string[]; ping?: string[]; topic?: string;
    meaning?: { disposition: "final" | "progress" | "question"; waiting_on?: string; job?: string; issue?: string } } | undefined {
  const positional: string[] = [];
  let textFile: string | undefined;
  let event: string | undefined;
  let disposition: "final" | "progress" | "question" | undefined;
  let waiting_on: string | undefined, job: string | undefined, issue: string | undefined, topic: string | undefined;
  const lists: Record<"--covers" | "--seen" | "--ping", string[]> = { "--covers": [], "--seen": [], "--ping": [] };
  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i]!;
    if (positional.length === 2 && textFile === undefined && arg === "--text-file") {
      textFile = argv[++i];
      if (!textFile) return undefined;
    } else if ((positional.length === 3 || textFile !== undefined) && arg === "--event") {
      event = argv[++i];
      if (!event || !/^[a-zA-Z0-9:_.-]{1,160}$/.test(event)) return undefined;
    } else if ((positional.length === 3 || textFile !== undefined) && arg === "--disposition") {
      const value = argv[++i];
      if (value !== "final" && value !== "progress" && value !== "question") return undefined;
      disposition = value;
    } else if ((positional.length === 3 || textFile !== undefined) && arg === "--waiting-on") {
      waiting_on = argv[++i];
      if (!waiting_on?.trim() || waiting_on.length > 300) return undefined;
    } else if ((positional.length === 3 || textFile !== undefined) && arg === "--job") {
      job = argv[++i];
      if (!job || !/^[a-z0-9][a-z0-9._-]{1,60}$/.test(job) || job.includes("..")) return undefined;
    } else if ((positional.length === 3 || textFile !== undefined) && arg === "--issue") {
      issue = argv[++i];
      if (!issue || !/^https:\/\/github\.com\/[\w.-]+\/[\w.-]+\/issues\/[1-9]\d*$/.test(issue)) return undefined;
    } else if ((positional.length === 3 || textFile !== undefined) && arg === "--topic") {
      topic = argv[++i];
      if (!topic || !/^[0-9]{1,30}$/.test(topic)) return undefined;
    } else if ((positional.length === 3 || textFile !== undefined) && (arg === "--covers" || arg === "--seen" || arg === "--ping")) {
      const ids = (argv[++i] ?? "").split(",").map((id) => id.trim()).filter(Boolean);
      if (!ids.length || ids.some((id) => !/^[0-9]{1,30}$/.test(id))) return undefined;
      lists[arg].push(...ids);
    } else if (textFile === undefined && positional.length < 3) positional.push(arg);
    else return undefined;
  }
  const [channel_id, message_id, text] = positional;
  if (channel_id === undefined || message_id === undefined || (text === undefined && textFile === undefined)) return undefined;
  if ((disposition && !event) || (disposition === "question" && !waiting_on) || (waiting_on && disposition !== "question") ||
      ((job || issue || topic) && !disposition)) return undefined;
  return { channel_id, message_id, text: text ?? "", ...(textFile !== undefined ? { text_file: textFile } : {}),
    ...(event ? { event } : {}), covers: lists["--covers"], seen: lists["--seen"],
    ...(lists["--ping"].length ? { ping: [...new Set(lists["--ping"])] } : {}), ...(topic ? { topic } : {}),
    ...(disposition ? { meaning: { disposition, ...(waiting_on ? { waiting_on } : {}), ...(job ? { job } : {}), ...(issue ? { issue } : {}) } } : {}) };
}

if (import.meta.main) {
  const args = parseArgs(process.argv.slice(2));
  const token = process.env.DORI_DISCORD_TOKEN;
  const state = process.env.DORI_STATE_DIR;
  if (args?.text_file !== undefined) args.text = (await Bun.file(args.text_file).text()).replace(/\s+$/, "");
  if (!args || !token || !args.text.trim() || (args.event && !state)) {
    console.error(USAGE);
    process.exitCode = 2;
  } else {
    const [{ filterConfig, requireReplyChannel }, { discordRest }] = await Promise.all([
      import("../discord-inbound/intake/authorization.ts"), import("../discord-inbound/discord/rest.ts"),
    ]);
    const rest = discordRest(token);
    await requireReplyChannel(args.channel_id, filterConfig(process.env), rest);
    const discord = new Discord(fetchHttp, realClock, token);
    if (!state) {
      console.log("REPLY_WARN DORI_STATE_DIR is not set; sending without the newer-message check");
      console.log(`SENT ${await sendReply(discord, args, args.text, args.ping)}`);
    } else {
      // Loaded only here, so sendReply stays usable without the intake package's dependencies.
      const [{ Delivery }, { Conversations }, { cleanupAttachments }, { guardedReply }, { sendOnce, findSentReply }, { closureNotes }, { personReferences }] = await Promise.all([
        import("../discord-inbound/delivery/delivery.ts"), import("../discord-inbound/conversations/conversations.ts"),
        import("../discord-inbound/messages/images.ts"), import("../discord-inbound/conversations/reply-guard.ts"),
        import("../discord-inbound/conversations/reply-once.ts"), import("../discord-inbound/conversations/closure.ts"),
        import("../discord-inbound/messages/references.ts"),
      ]);
      const delivery = new Delivery(`${state}/discord-delivery.sqlite`);
      const store = new Conversations(`${state}/discord-conversations.sqlite`);
      try {
        const people = delivery.people.known([args.message_id, ...args.covers]);
        // Topics span channels, so any active topic may be continued here.
        const bot = store.list().length ?
          await rest<{ id: string }>("/users/@me") : undefined;
        const content = outgoingText(args.text, args.meaning?.issue);
        const once = async (mentions: readonly string[], lead: string) => {
          // Name links are budgeted against the final message, after the mention lead and GitHub labels.
          const text = personReferences(content, people, linked => (lead ? `${lead} ${linked}` : linked).length <= 2000);
          const final = lead ? `${lead} ${text}` : text;
          const sent = await sendOnce({
            path: `${state}/reply-sends.sqlite`, target: args.message_id,
            text: final, ...(args.event ? { event: `${args.channel_id}:${args.event}` } : {}), now: () => Date.now(),
            sleep: (ms) => Bun.sleep(ms), send: () => postReply(discord, args, final, [...mentions, ...(args.ping ?? [])]),
            findSent: (original, otherReplyIds) => findSentReply(rest, { ...args, otherReplyIds }, original),
          });
          if (sent.duplicate) console.log(`REPLY_DUPLICATE ${sent.id} this reply was already sent; nothing was sent again`);
          return sent.id;
        };
        const result = await guardedReply({
          delivery, store, rest, channel: args.channel_id, target: args.message_id,
          covers: args.covers, seen: args.seen, send: once, text: content, ...(args.topic ? { topic: args.topic } : {}),
          notifyOthers: (row, groups) => closureNotes({ state, rest, row, groups, config: () => filterConfig(process.env), now: () => Date.now() }),
          cleanup: (id) => cleanupAttachments(id, `${state}/attachments/inbound`),
          now: () => Date.now(), warn: (message) => console.log(`REPLY_WARN ${message}`),
          owner: process.env.DORI_DISCORD_OWNER_ID, issues: { text: content, path: `${state}/issue-sync.sqlite` },
          ...(args.meaning && args.event ? {
            settlement: { path: `${state}/reply-sends.sqlite`, event: args.event, meaning: args.meaning },
          } : {}),
          ...(bot ? { replyEntry: {
            author_id: bot.id, author: "Helio", bot: true, content, attachment_count: 0,
          } } : {}),
        });
        for (const line of result.lines) console.log(line);
        process.exitCode = result.code;
      } finally {
        delivery.close();
        store.dispose();
      }
    }
  }
}
