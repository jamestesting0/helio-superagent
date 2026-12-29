// Shared by replies, evidence reports and the `dori send discord` text hook.
import { join } from "node:path";
import { discordText } from "./vendor/dori-mode/scripts/src/messenger/discord.ts";
import { inlineGithubReferences, personReferences } from "../discord-inbound/messages/references.ts";

export function outgoingText(text: string, issue?: string): string {
  return inlineGithubReferences(discordText(text), process.env.HELIO_GITHUB_REPO, issue);
}

export async function formatDiscordText(text: string): Promise<string> {
  const state = process.env.DORI_STATE_DIR;
  if (!state) return text;
  const path = join(state, "discord-delivery.sqlite");
  if (!await Bun.file(path).exists()) return outgoingText(text);
  const { Database } = await import("bun:sqlite");
  const { PeopleStore } = await import("../discord-inbound/delivery/people.ts");
  const db = new Database(path, { readonly: true });
  try {
    db.exec("PRAGMA busy_timeout=5000");
    if (!db.query("SELECT 1 FROM sqlite_master WHERE type='table' AND name='people'").get()) return outgoingText(text);
    return personReferences(outgoingText(text), new PeopleStore(db).known());
  } finally { db.close(); }
}
