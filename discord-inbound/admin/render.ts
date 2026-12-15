import type { Panel } from "./panels.ts";
import { position } from "./panels.ts";
import { SECTIONS, type AdminPolicy, type AdminRecord, type Section } from "./protocol.ts";
import { clipText as short, escapeMarkdown, stateName } from "./record-format.ts";
import { readCommandSync, type CommandSyncReceipt } from "./command-sync-state.ts";
import { join } from "node:path";
import { contentFields, proposalFields } from "./display-fields.ts";
import { clipReferences, githubReferences, referenceLink } from "../messages/references.ts";

interface Field { readonly name: string; readonly value: string }
interface Component {
  readonly type: number;
  readonly custom_id?: string;
  readonly label?: string;
  readonly emoji?: { readonly name: string };
  readonly style?: number;
  readonly disabled?: boolean;
  readonly url?: string;
  readonly placeholder?: string;
  readonly options?: readonly { readonly label: string; readonly value: string; readonly default?: boolean }[];
  readonly components?: readonly Component[];
  readonly min_values?: number;
  readonly max_values?: number;
  readonly default_values?: readonly { readonly id: string; readonly type: "user" | "channel" }[];
}
export interface Message {
  readonly content: string;
  readonly allowed_mentions: { readonly parse: readonly string[] };
  readonly embeds: readonly {
    readonly title: string; readonly description?: string; readonly fields: readonly Field[];
    readonly footer?: { readonly text: string };
    readonly timestamp?: string;
  }[];
  readonly components: readonly Component[];
}
export const labels: Readonly<Record<Section, string>> = {
  overview: "Overview", conversations: "Conversations", lanes: "Lanes", blocks: "Blocked users",
  trusted: "Trusted users", channels: "Channels", timeouts: "Timeouts", settings: "Settings", audit: "Audit",
};
const row = (...components: readonly Component[]): Component => ({ type: 1, components });
const id = (panel: Panel, verb: string) => `ha1:${panel.id}:${panel.revision}:${verb}`;
const button = (panel: Panel, verb: string, label: string | { readonly name: string }, disabled = false, style = 2): Component =>
  ({ type: 2, custom_id: id(panel, verb), ...(typeof label === "string" ? { label } : { emoji: label }), style, disabled });
const previous = { name: "\u25C0\uFE0F" };
const next = { name: "\u25B6\uFE0F" };
const back = { name: "\u2B05\uFE0F" };
const refresh = { name: "\uD83D\uDD04" };
const select = (panel: Panel, verb: string, placeholder: string, options: readonly { readonly label: string; readonly value: string; readonly default?: boolean }[]): Component =>
  ({ type: 3, custom_id: id(panel, verb), placeholder, options });
const sectionRow = (panel: Panel) => row(select(panel, "section", labels[panel.section],
  SECTIONS.map(value => ({ label: labels[value], value, default: value === panel.section }))));

export function actions(section: Section, record: AdminRecord, owner: boolean): readonly { readonly label: string; readonly value: string }[] {
  let entries: readonly string[] = [];
  switch (section) {
    case "conversations":
      entries = record.state === "resolved" ? ["reopen"] : record.state === "archived" ? [] :
        record.state === "on_hold" ? ["resume", "close"] : ["hold", "close"]; break;
    case "lanes":
      entries = record.state === "closed" ? [] : record.state === "paused" || record.state === "hibernated" ?
        ["resume", "close", ...(owner ? ["abandon"] : [])] : [
          ...(["working", "not-done"].includes(record.state ?? "working") ? ["pause"] : []),
          "close", ...(owner ? ["abandon"] : []),
        ]; break;
    case "blocks": entries = ["remove"]; break;
    case "trusted": entries = owner ? ["remove"] : []; break;
    case "channels": entries = owner && record.state !== "hard_excluded" ? ["normal", "trusted", "ignored"] : []; break;
    case "timeouts": entries = owner ? ["set"] : []; break;
    case "settings":
      entries = record.id === "github" ? ["check"] : !owner ? [] :
        record.id === "HELIO_WORKSPACE_MODE" ? ["manual", "automatic", "always"] :
        record.id === "HELIO_AUTO_STOP" ? ["observe", "enabled"] : [];
      break;
    case "overview": case "audit": break;
  }
  return entries.filter(value => !record.blockedActions?.[value]).map(value => ({ label: ({
    manual: "Manual", automatic: "Automatic", always: "Always on", observe: "Observe only", enabled: "Enable idle shutdown",
    hold: "Hold", resume: "Resume", close: section === "lanes" ? "Verify and close" : "Close",
    reopen: "Reopen", pause: "Pause", abandon: "Stop and abandon", remove: section === "trusted" ? "Remove trust" : "Unblock",
    normal: "Normal", trusted: "Trusted", ignored: "Ignored", set: "Set value", check: "Check access",
  })[value] ?? value, value }));
}

export function filterOptions(section: Section): readonly string[] {
  switch (section) {
    case "conversations": return ["active", "all", "needs_review", "waiting_on_helio", "waiting_on_requester", "on_hold", "resolved", "archived"];
    case "lanes": return ["active", "all", "working", "paused", "hibernated", "done-claimed", "not-done", "closed"];
    case "blocks": return ["all", "manual", "auto"];
    case "channels": return ["all", "normal", "trusted", "ignored"];
    case "audit": return ["all", "done", "refused", "uncertain", "running"];
    case "overview": case "trusted": case "timeouts": case "settings": return [];
  }
}

function commandStatus(receipt: CommandSyncReceipt | undefined): Field {
  const name = "Slash commands";
  if (!receipt) return { name, value: "Awaiting first check" };
  const scopes = [["DMs", receipt.dm], ["Server", receipt.guild]] as const;
  const time = receipt.checkedAt ? `<t:${Math.floor(receipt.checkedAt / 1000)}:R>` : "";
  const previous = receipt.pid !== process.pid;
  if (!previous && time && scopes.every(([, scope]) => scope.state === "verified" && !scope.reason && !scope.retryAt &&
      !scope.changes?.created && !scope.changes?.updated && !scope.changes?.removed)) {
    return { name: `${name} · DMs & server`, value: `Verified ${time}` };
  }
  const lines = scopes.map(([name, { state, changes, reason, retryAt }]) => [
    name, state, changes?.created && `${changes.created} created`, changes?.updated && `${changes.updated} updated`,
    changes?.removed && `${changes.removed} removed`, reason && short(escapeMarkdown(reason), 140),
    retryAt && `Retry <t:${Math.floor(retryAt / 1000)}:R>`,
  ].filter(Boolean).join(" · "));
  if (previous) lines.unshift(`Previous check ${time} · refresh pending`);
  else if (time) lines.push(`Checked ${time}`);
  return { name, value: short(lines.join("\n"), 900) };
}

export function render(panel: Panel, records: readonly AdminRecord[], policy: AdminPolicy): Message {
  if (panel.screen === "closed") return terminal("Panel closed.");
  if (panel.screen === "unavailable") return terminal(panel.notice ?? "This source is unavailable. Refresh to check again.", panel);
  if (panel.stopRevision) return stopConfirmation(panel);
  const owner = panel.actor === policy.values.DORI_DISCORD_OWNER_ID;
  const saved = position(panel);
  const selected = records.find(record => record.id === saved.selected);
  const controls: Component[] = panel.screen === "pending" ? [] : [sectionRow(panel)];
  const buttons: Component[] = [];
  const fields: Field[] = [];
  let title = labels[panel.section], description = panel.notice ?? "", footer = "";
  if (panel.screen === "pending") {
    title = "Checking change";
    fields.push({ name: "Operation", value: panel.pending?.operation ?? "" });
    buttons.push(button(panel, "refresh", refresh));
  } else if (panel.screen === "filters") {
    title = panel.section === "conversations" ? "Conversation filters" : title + " filters";
    if (panel.section === "conversations") description = [description,
      "Active shows current requests. Topics quiet for seven days move to Needs review. Held topics stay separate."].filter(Boolean).join("\n");
    const draft = panel.draft ?? saved.filters;
    const key = panel.section === "blocks" ? "source" : "state";
    const values = filterOptions(panel.section);
    if (values.length) controls.push(row(select(panel, `filter-${key}`, key === "source" ? "Source" : "State",
      values.map(value => ({ label: panel.section === "conversations" ? stateName(value) : value.replaceAll("_", " "), value, default: value === (draft[key] ?? "all") })))));
    if (panel.guild !== undefined && (panel.section === "conversations" || panel.section === "audit")) controls.push(row({
      type: 5, custom_id: id(panel, "filter-user"), placeholder: panel.section === "audit" ? "Actor" : "Requester",
      min_values: 0, max_values: 1, ...(draft.user ? { default_values: [{ id: draft.user, type: "user" }] } : {}),
    }));
    if (panel.guild !== undefined && panel.section === "conversations") controls.push(row({
      type: 8, custom_id: id(panel, "filter-channel"), placeholder: "Channel", min_values: 0, max_values: 1,
      ...(draft.channel ? { default_values: [{ id: draft.channel, type: "channel" }] } : {}),
    }));
    const dmIds = panel.guild === undefined && (panel.section === "conversations" || panel.section === "audit");
    if (dmIds) {
      const named = records.flatMap(record => record.fields ?? []).map(field => field.value)
        .find(value => typeof value !== "string" && value.kind === "user" && value.id === draft.user);
      fields.push({ name: panel.section === "audit" ? "Actor" : "Requester", value: draft.user ?
        referenceLink(typeof named === "object" ? named : { kind: "user", id: draft.user, label: "Selected user" }) : "Any" });
      if (panel.section === "conversations") fields.push({ name: "Channel ID", value: draft.channel || "Any" });
    }
    buttons.push(...(dmIds ? [button(panel, "filter-ids", panel.section === "audit" ? "Actor" : "IDs")] : []),
      button(panel, "apply-filters", "Apply", false, 1),
      button(panel, "clear-filters", "Clear"), button(panel, "back", back));
  } else if (panel.screen === "confirm") {
    title = panel.proposal?.label ?? "Review change";
    description = [description, selected ? `**${escapeMarkdown(selected.title)}**\n${selected.summary}` : undefined,
      panel.proposal?.action === "conversations.close" ? "Closing removes the retained transcript." :
      panel.proposal?.action === "lanes.abandon" ? "Stops a safely paused or idle agent after verifying its checkpoint, then records abandonment. The worktree and checkpoint are retained." :
      panel.proposal?.action === "trusted.add" ? "This grants contributor administration access." :
      panel.proposal?.action === "trusted.remove" ? "This revokes contributor administration access." :
      panel.proposal?.action === "automation.set" ? `${selected?.title} → ${panel.proposal.input.value}` : "",
      panel.proposal?.action === "channels.set" ? `${selected?.state ?? "Current policy"} -> ${panel.proposal.input.value}` : "",
    ].filter(Boolean).join("\n\n");
    const proposed = proposalFields(panel.proposal, selected);
    const pages = Math.max(1, Math.ceil(proposed.length / 5)), page = Math.min(panel.contentPage, pages - 1);
    fields.push(...proposed.slice(page * 5, page * 5 + 5));
    buttons.push(button(panel, "commit", panel.proposal?.label ?? "Save", false,
      ["conversations.close", "lanes.abandon", "trusted.remove"].includes(panel.proposal?.action ?? "") ? 4 : 1),
      button(panel, "cancel", "Cancel"));
    if (pages > 1) buttons.push(button(panel, "content-prev", previous, page === 0),
      button(panel, "content-next", next, page + 1 >= pages));
  } else if (panel.screen === "guidance") {
    title = "Choose command inputs";
    if (panel.guild === undefined && panel.draft?.entity) {
      description = panel.draft.entity === "channel" ?
        "Use `/channels show channel:<channel ID>`; autocomplete lists visible configured channels." :
        panel.section === "trusted" ? "Use `/trusted add user:<user>` to preview a grant." :
        "Use `/blocks add user:<user> reason:<reason>`.";
    }
    if (panel.guild !== undefined && panel.draft?.entity === "user") controls.push(row({
      type: 5, custom_id: id(panel, "entity-user"), placeholder: "Choose user", min_values: 1, max_values: 1,
    }));
    if (panel.guild !== undefined && panel.draft?.entity === "channel") controls.push(row({
      type: 8, custom_id: id(panel, "entity-channel"), placeholder: "Choose channel", min_values: 1, max_values: 1,
    }));
    buttons.push(button(panel, "back", back));
  } else if (panel.screen === "detail" || panel.screen === "activity") {
    if (!selected) {
      description = [description, `This ${panel.section === "conversations" ? "conversation" : "item"} is no longer available.`].filter(Boolean).join("\n");
    } else {
      title = short(escapeMarkdown(selected.title), 200);
      const activity = panel.screen === "activity";
      const raw = activity ? selected.activity?.flatMap(entry =>
        [{ name: entry.title, value: entry.text }, ...(entry.fields ?? [])]) : selected.fields;
      const source = contentFields(raw?.length ? raw : [{ name: activity ? "Activity" : "Summary",
        value: activity ? "Transcript unavailable under retention rules." : selected.summary }]);
      const pages = Math.ceil(source.length / 5);
      const page = Math.min(panel.contentPage, Math.max(0, pages - 1));
      fields.push(...source.slice(page * 5, page * 5 + 5));
      if (pages > 1) footer = `Page ${page + 1} of ${pages}`;
      if (selected.activity !== undefined) controls.push(row(select(panel, "view", activity ? "Activity" : "Summary",
        [{ label: "Summary", value: "detail", default: !activity }, { label: "Activity", value: "activity", default: activity }])));
      const available = actions(panel.section, selected, owner);
      if (available.length) controls.push(row(select(panel, "action", "Actions", available)));
      if (pages > 1) buttons.push(button(panel, "content-prev", previous, page === 0),
        button(panel, "content-next", next, page + 1 >= pages));
    }
    buttons.push(button(panel, "back", back),
      ...(selected?.url ? [{ type: 2, style: 5, label: "Source", url: selected.url }] : []),
      button(panel, "refresh", refresh));
  } else if (panel.section === "overview") {
    const overview = records[0];
    title = "Helio status";
    description = [description, overview?.summary].filter(Boolean).join("\n");
    const observation = readCommandSync(join(process.env.HELIO_ADMIN_STATE_DIR ??
      join(process.env.HOME ?? "", ".local/state/helio-admin"), "commands.json"));
    fields.push(commandStatus(observation));
    fields.unshift(...contentFields(overview?.fields ?? []));
    buttons.push(button(panel, "workspace-start", "Start", overview?.state !== "stopped" && overview?.state !== "idle", 3),
      button(panel, "workspace-review-stop", "Stop", overview?.state !== "running" && overview?.state !== "idle", 4),
      button(panel, "refresh", "Refresh"));
  } else {
    const byId = new Map(records.map(record => [record.id, record]));
    const listed = saved.ids.flatMap(id => { const record = byId.get(id); return record ? [record] : []; });
    const page = Math.min(saved.page, Math.max(0, Math.ceil(listed.length / 8) - 1));
    const visible = listed.slice(page * 8, page * 8 + 8);
    const applied = Object.entries(saved.filters).filter(([, value]) => value && value !== "all");
    if (applied.length) description = [description, applied.map(([key, value]) => panel.section === "conversations" && key === "state" ? stateName(value) : `${key}: ${escapeMarkdown(value)}`).join(" | ")].filter(Boolean).join("\n");
    fields.push(...visible.map(record => ({ name: short(escapeMarkdown(record.title), 100), value: clipReferences(githubReferences(record.summary), 350) || "(empty)" })));
    if (!visible.length) description = [description, applied.length ? `No ${labels[panel.section].toLowerCase()} match these filters.` :
      `No ${labels[panel.section].toLowerCase()}.`].filter(Boolean).join("\n");
    if (visible.length) controls.push(row(select(panel, "item", "Open item",
      visible.map((record, index) => ({ label: short(record.title, 100), value: String(page * 8 + index) })))));
    buttons.push(button(panel, "prev", previous, page === 0), button(panel, "next", next, (page + 1) * 8 >= listed.length),
      ...(filterOptions(panel.section).length ? [button(panel, "filters", "Filters")] : []),
      button(panel, "refresh", refresh));
    if (listed.length > 8) footer = `Page ${page + 1} of ${Math.ceil(listed.length / 8)}`;
  }
  const descriptionBudget = Math.min(1400, 5000 - title.length - footer.length -
    fields.reduce((sum, field) => sum + field.name.length + field.value.length, 0));
  return { content: "", allowed_mentions: { parse: [] },
    embeds: [{ title, ...(description ? { description: clipReferences(githubReferences(description), descriptionBudget) } : {}), fields: fields.slice(0, 10), ...(footer ? { footer: { text: footer } } : {}),
      ...(panel.screen === "list" && panel.section !== "overview" ? { timestamp: new Date(panel.snapshot).toISOString() } : {}) }],
    components: [...controls, ...(buttons.length ? [row(...buttons)] : [])] };
}

function stopConfirmation(panel: Panel): Message {
  return { ...terminal("This closes the workspace and stops the lead, workers and monitors."),
    components: [row(button(panel, "workspace-stop", "Confirm stop", false, 4), button(panel, "workspace-cancel", "Cancel"))] };
}

export function terminal(description: string, panel?: Panel): Message {
  const fields = proposalFields(panel?.proposal).slice(0, 5);
  const budget = Math.min(1400, 5000 - fields.reduce((sum, field) => sum + field.name.length + field.value.length, 0));
  return { content: "", allowed_mentions: { parse: [] },
    embeds: [{ title: panel?.proposal?.label ?? "Helio", description: short(description, budget), fields }],
    components: panel ? [row(button(panel, "refresh", refresh),
      ...(!panel.pending ? [button(panel, "back", back)] : []))] : [] };
}
