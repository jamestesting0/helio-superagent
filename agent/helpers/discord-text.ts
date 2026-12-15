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
  const { Delivery } = await import("../discord-inbound/delivery/delivery.ts");
  const delivery = new Delivery(join(state, "discord-delivery.sqlite"));
  try { return personReferences(outgoingText(text), delivery.people.known()); }
  finally { delivery.close(); }
}
