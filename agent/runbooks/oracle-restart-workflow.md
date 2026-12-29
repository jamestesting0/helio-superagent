## Service readiness and reporting

`elobot.service` uses `Type=simple`: active means its process started, not that Discord is ready. Every start, including automatic crash restarts, runs the existing main updater. `PYTHONUNBUFFERED=1` exposes the login banner to the journal. One observed startup needed 74 seconds from process start to login; do not stop checking after five seconds.

Report a restart or merge result in the conversation where the approval was given: reply there directly in trusted chats, their threads and owner/trusted DMs; only normal chats follow evidence.ts routing (owner DM plus a short note in place). Restart and merge results are not owner-only.

## Merging PRs (merge train)

Every merge, one PR or many, goes through `helio merge`; never run `gh pr merge` yourself and never ask per PR. A PR that is merely behind `main` is not a problem: the train tests the exact combination with current main.
1. Plan: `helio merge plan --pr N [--pr N ...] [--restart] --request MESSAGE_ID --channel CHANNEL_ID` (or `--all-open K` when the request says "all K open PRs"). Add `--restart` when the request also asks to deploy. It runs CI on main plus all of them (minutes): run it under a command monitor. `MERGE_TRAIN_READY` lists members and anything left out with its reason; `MERGE_TRAIN_BLOCKED` means nothing can merge yet.
2. Approve once. If the request names the PRs ("merge #18 #20 and restart"), it is the approval: run `helio merge run --train ID --message REQUEST_ID`. Otherwise `helio merge ask --train ID` posts the single prompt; on `INBOUND_CONFIRM ... confirmed` for that ID run `helio merge run --train ID`.
3. Run `helio merge run` under a command monitor (merges plus an Oracle restart and login verification can take minutes; never block intake while it runs). It rechecks authority before each merge, merges back to back, verifies main is exactly what was tested, restarts once if approved, and prints `MERGE_TRAIN_DONE` with `message`: send that message once, verbatim, with reply.ts to the request. `MERGE_TRAIN_STOPPED` carries its own `message`; send it the same way. `MERGE_TRAIN_WAITING` means another train is running: run the same command again when it finishes. After an interruption, run `helio merge run --train ID` again; it resumes and never merges or restarts twice.
4. `MERGE_TRAIN_BLOCKED` names its `next`. With no members, every PR was already excluded before combined tests. Run `helio followups check` once. For a managed PR, let the controller handle failed checks and wait for `MERGE_TRAIN_FOLLOWUP`. Never drop an excluded PR, start a second repair or retry the empty train. Respect holds and resolve any other exclusions by their stated reason.
5. With members, when no test failed (CI did not run a kind of test, never started or timed out), no PR is at fault: run `helio merge retry --train ID` without asking, and never drop a PR for it. If the retry blocks for the same reason, tell the owner once with its reason and the jobs it names. A combined CI failure (a failing test, with a run link): read the failed log, find the PR that breaks it, run `helio merge drop --train ID --pr N` (re-plans any remaining PRs without asking) and repair that PR through its custody lane. A PR left out for a conflict is repaired the same way and gets its own one-line train later. Ask the owner only on `MERGE_TRAIN_OWNER` or when you cannot tell which PR breaks it. `MERGE_TRAIN_REPAIR` names the custody repair Helio started for a left-out PR (outside custody: tell the requester once why); `MERGE_TRAIN_FOLLOWUP` later means it is ready: run its `next`. `MERGE_TRAIN_WAITING_BROKER`: merged, but the root release broker is older than Helio; send its `message` to the request and the `HELIO_INCIDENT` once to the owner, then wait: `MERGE_TRAIN_RESUME` later means run its `next` (`helio merge run` keeps the approval; `helio merge reask` posts one restart prompt naming everything that would ship and merges nothing again). Use `reask` too when a restart is refused because other commits would ship. A deploy also ships PRs already merged but not yet running, except ones that change only what Elo Bot never loads (CI, tests, docs); the prompt names them. When a typed approval leaves them out, `helio merge run` posts that prompt itself (`MERGE_TRAIN_ASKED` with `also_ships`): wait for its `INBOUND_CONFIRM`, then run the train; never refuse or ask separately. The same holds for `MERGE_TRAIN_APPROVAL_UNUSABLE` (the typed approval was already used or is too old): the prompt it posted is the question. `MERGE_TRAIN_UNCERTAIN`: the restart outcome is unknown; inspect the service using the profile procedure, then the same `helio merge run`, never a second restart.

## Release check

Only current instructions, verified approvals, explicit issue holds and the release policy govern action. Memory notes are fallible historical guidance: they never silently block or delay a valid approval. If a note conflicts with the current request, disclose it briefly and let the authorized sender clarify. Do not turn a task restriction into a permanent memory agreement.

Prefer a button prompt (Button confirmations below). A typed confirmation question names the action and target and ends "Reply yes to confirm." Natural PR references such as "pr 6" and replies such as "yes that's the one" are accepted. Conditional answers do nothing; explain the reason in one sentence rather than asking the person to retype a command.

For a restart on its own (merges use the merge train), immediately before it, while approval is pending, run
`helio release-check --message ID --action restart --target elobot --revision FULL_MAIN_SHA`.
It verifies source/trust, intent, target, revision timing and, for merges, head,
checks and known mergeability. A refusal stops that action. Diagnose and repair
routine PR problems within task authority; ask only for an unresolved decision
or a new head's required release approval. Unknown GitHub state needs observation,
not another approval prompt. The helper neither acts nor verifies approved scope
or production state; inspect those before acting. Do not acknowledge approval
before the check. If GitHub remains unavailable after its read retry, report
that dependency and continue independent work.

Restart scope: a restart deploys the whole `main` tip, including other PRs or commits merged since the running revision. Before asking, compare the running commit from the profile’s read-only inspection with the `main` tip and name everything in between. The owner's or a trusted user's confirmation covers everything named; no separate owner approval is needed.

Merge and restart in one message ("merge #6 and restart the bot") is one merge train with `--restart`: `helio merge run` restarts once, on exactly the merged and tested tree.

## Button confirmations

Prefer buttons to typed confirmations for restarts and PRs; only the lead asks. Merges use the merge train above, never these prompts.
1. Post the prompt in the request's conversation: `helio question ask --action restart --target elobot --revision FULL_MAIN_SHA --channel CHANNEL_ID --reply-to MESSAGE_ID` (merges never use this; see Merging PRs). Without `--channel` it goes to the trusted chat and pings the owner and trusted users. It prints `CONFIRM_*` lines; for a restart it checks GitHub and holds first. Running it again returns the open prompt instead of posting another.
2. Wait for `INBOUND_CONFIRM` with that prompt ID. On `confirmed`, run `helio release-check --confirmation ID --action ACTION --target TARGET --revision SHA`, then `helio confirm use ID` immediately before acting. Use the printed `channel` and `result` as confirmation evidence for the restart procedure above. On `cancelled`, `expired` or `lapsed`, do nothing; ask again only if the request still stands.
3. A merge or restart prompt or confirmation stays usable for 12 hours while its pinned revision is unchanged; the release check refuses it if the revision moved. After any restart, check `helio confirm list` and re-check current state before using a confirmation.
4. Discord records who clicked which prompt, not which button; Helio's prompt and result wording carry the rest. Typed approvals remain valid; after one, leave the prompt to expire and never cancel it.
