/** Both reply paths attach the same event identity and conversation meaning. */
export class ReplyOptions {
  disposition?: "final" | "progress" | "question";
  waiting_on?: string;
  job?: string;
  issue?: string;

  constructor(public event?: string) {}

  take(flag: string, value?: string): boolean {
    if (!value) return false;
    switch (flag) {
      case "--event":
        if (!/^[a-zA-Z0-9:_.-]{1,160}$/.test(value)) return false;
        this.event = value; break;
      case "--disposition":
        if (value !== "final" && value !== "progress" && value !== "question") return false;
        this.disposition = value; break;
      case "--waiting-on":
        if (!value.trim() || value.length > 300) return false;
        this.waiting_on = value; break;
      case "--job":
        if (!/^[a-z0-9][a-z0-9._-]{1,60}$/.test(value) || value.includes("..")) return false;
        this.job = value; break;
      case "--issue":
        if (!/^https:\/\/github\.com\/[\w.-]+\/[\w.-]+\/issues\/[1-9]\d*$/.test(value)) return false;
        this.issue = value; break;
      default: return false;
    }
    return true;
  }

  finish() {
    const { event, disposition, waiting_on, job, issue } = this;
    if ((disposition && !event) || (disposition === "question") !== Boolean(waiting_on) ||
        ((job || issue) && !disposition)) return undefined;
    return { ...(event ? { event } : {}),
      ...(disposition ? { meaning: { disposition, ...(waiting_on ? { waiting_on } : {}), ...(job ? { job } : {}), ...(issue ? { issue } : {}) } } : {}) };
  }
}

export async function readReply(path: string): Promise<string> {
  return (await (path === "-" ? Bun.stdin : Bun.file(path)).text()).trimEnd();
}

export const replyFlag = (flag: string) => ["--event", "--disposition", "--waiting-on", "--job", "--issue"].includes(flag);
