import type { Database } from "bun:sqlite";

export interface NoticeIntent {
  readonly channel_id: string;
  readonly user_id: string;
  readonly opened_at: number;
  readonly generation: number;
  readonly kind: "nudge" | "timeout";
  readonly revision: number;
  readonly target_id: string;
  readonly nonce: string;
  readonly owner: string;
  readonly created_at: number;
  readonly state: "sending" | "uncertain" | "sent" | "cancelled";
  readonly message_id: string | null;
  readonly settled: number;
  /** Where the notice is sent; a question can wait in a channel other than the topic's origin. */
  readonly send_channel_id: string | null;
}

/** Reconcile gateway receipts for notices already in flight at upgrade. */
export class NoticeStore {
  constructor(private readonly db: Database) {}

  static migrate(db: Database): void {
    db.exec(`CREATE TABLE IF NOT EXISTS conversation_notice_intents (
      channel_id TEXT NOT NULL,user_id TEXT NOT NULL,opened_at INTEGER NOT NULL,generation INTEGER NOT NULL,
      kind TEXT NOT NULL CHECK(kind IN ('nudge','timeout')),revision INTEGER NOT NULL,target_id TEXT NOT NULL,
      nonce TEXT NOT NULL UNIQUE,owner TEXT NOT NULL,created_at INTEGER NOT NULL,
      state TEXT NOT NULL CHECK(state IN ('sending','uncertain','sent','cancelled')),
      message_id TEXT,settled INTEGER NOT NULL DEFAULT 0,
      PRIMARY KEY(channel_id,user_id,opened_at,generation,kind))`);
    if (!db.query<{ name: string }, []>("PRAGMA table_info(conversation_notice_intents)").all().some(column => column.name === "send_channel_id")) {
      db.exec("ALTER TABLE conversation_notice_intents ADD COLUMN send_channel_id TEXT");
    }
  }

  complete(intent: NoticeIntent, messageId: string, now: number): NoticeIntent {
    return this.db.transaction((): NoticeIntent => {
      const previous = this.db.query<NoticeIntent, [string]>(
        "SELECT * FROM conversation_notice_intents WHERE nonce=?").get(intent.nonce)!;
      if (previous.message_id && previous.message_id !== messageId) throw new RangeError("Notice nonce has conflicting Discord receipts");
      this.db.run("UPDATE conversation_notice_intents SET state='sent',message_id=? WHERE nonce=?", [messageId, intent.nonce]);
      this.db.run("INSERT OR IGNORE INTO conversation_notices(message_id,created_at) VALUES(?,?)", [messageId, now]);
      return { ...previous, state: "sent", message_id: messageId };
    }).immediate();
  }

  observe(channel: string, nonce: string | number | undefined, messageId: string, now: number): boolean {
    if (nonce === undefined) return false;
    const intent = this.db.query<NoticeIntent, [string, string]>(
      "SELECT * FROM conversation_notice_intents WHERE coalesce(send_channel_id,channel_id)=? AND nonce=?").get(channel, String(nonce));
    if (!intent) return false;
    this.complete(intent, messageId, now);
    return true;
  }
}
