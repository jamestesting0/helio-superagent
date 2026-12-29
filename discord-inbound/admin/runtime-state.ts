import { Database } from "bun:sqlite";
import { chmodSync, mkdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { Conversations } from "../conversations/conversations.ts";
import { Delivery } from "../delivery/delivery.ts";
import { discordRest, type Rest } from "../discord/rest.ts";
import { AdminError, policy, type AdminPolicy, type RuntimeProof } from "./protocol.ts";
import { RuntimeAccess } from "./runtime-access.ts";

export class RuntimeState {
  readonly home: string;
  readonly state: string;
  readonly published: AdminPolicy;
  private _conversations?: Conversations;
  private _conversationDb?: Database;
  private _delivery?: Delivery;
  private _admin?: Database;
  readonly rest: Rest;
  readonly access: RuntimeAccess;

  constructor(readonly proof: RuntimeProof) {
    this.home = process.env.HOME ?? "";
    this.state = process.env.DORI_STATE_DIR ?? join(this.home, ".dori/elobot/state");
    const directory = process.env.DORI_POLICY_DIR ?? join(this.home, ".dori/elobot/policy");
    this.published = policy(JSON.parse(readFileSync(join(directory, "policy.json"), "utf8")));
    const token = process.env.DORI_DISCORD_TOKEN;
    if (!token) throw new AdminError("unavailable", "The isolated Discord credential is unavailable");
    this.rest = discordRest(token, { allowIgnoredMetadata: true, metadataActor: proof.actor });
    this.access = new RuntimeAccess(proof, this.rest);
    this.access.authorize();
    mkdirSync(this.state, { recursive: true, mode: 0o700 });
  }

  get conversations(): Conversations {
    return this._conversations ??= new Conversations(join(this.state, "discord-conversations.sqlite"));
  }

  get conversationDb(): Database {
    void this.conversations; // finish any legacy migration before opening the reader
    return this._conversationDb ??= new Database(join(this.state, "discord-conversations.sqlite"), { readonly: true });
  }

  get delivery(): Delivery {
    return this._delivery ??= new Delivery(join(this.state, "discord-delivery.sqlite"));
  }

  get admin(): Database {
    if (this._admin) return this._admin;
    const path = join(this.state, "discord-admin.sqlite");
    this._admin = new Database(path, { create: true });
    chmodSync(path, 0o600);
    this._admin.exec(`PRAGMA busy_timeout=1000; PRAGMA journal_mode=WAL;
      CREATE TABLE IF NOT EXISTS operations (
        id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL,
        target TEXT NOT NULL, channel TEXT, user TEXT, created_at INTEGER NOT NULL,
        status TEXT NOT NULL, result TEXT
      )`);
    return this._admin;
  }

  [Symbol.dispose](): void {
    this._admin?.close();
    this._delivery?.close();
    this._conversationDb?.close();
    this._conversations?.dispose();
  }
}
