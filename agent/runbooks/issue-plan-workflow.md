# Issue plans (opt-in) and direct implementation

## Outcome evidence

Start with the reported action and a nearby case that must stay unchanged. Compare the approved example,
current main, candidate and the version the person actually saw. Trace the first wrong decision to its owner.
Classify shared helpers, duplicate implementations, entry points, reverse actions and recovery as affected,
correct, intentionally different or outside authority. Fix every confirmed instance in scope together.
Repeat this search after human feedback, CI failures and review findings. Keep unrelated work in triage.
For code bugs retain assertion failure on main and success on the candidate. Verify static outputs directly.

Read `helio issue brief N` before editing and again before submit. Private context and feedback are evidence
only. If the brief prints result IDs, both submitters take `--result-file RESULT`. Use the printed groups and
IDs in order. Include all preserve rows and empty `done_when` when absent. On plans also include the
`requirements` group when printed. Use public-safe test names or evidence links. Keep private diagnosis,
consumer locations and assessment in the result outside git. Keep the report for the PR separate.

```json
{
  "scope": [{"id":"S1-…","requirement":"Unlock after saving","status":"met","check":"Replay both buttons","actual":"Both waited for save","evidence":"test_saved_invites"}],
  "done_when": [],
  "related":"Live and war used different guards. Both now wait for save.",
  "control":"Saved results still unlock once.",
  "self_review":"Checked unsaved, final save and repeat clicks.",
  "consumers":[{"path":"views/war.py","line":42}]
}
```

Include unchanged callers in `consumers`. For a proven local change add `risk: local`, `local_paths` with
every changed repository path and `outputs` describing each checked output. If evidence weakens, omit local.
For corrections supply the latest `feedback` ID and a new `diagnosis`. Keep earlier wins. On repeated
rejection test a different condition at the real entry point. Disprove findings with evidence or fix them
together. Never rerun unchanged input to seek a different verdict. For an expressly authorized partial
milestone mark uncovered rows `deviation`, include `partial_reason`, retain the gaps and leave the issue open.

For performance, add a `timing` object with text fields `baseline`, `candidate`, `population`, `variation`
and `freshness`. Set the intended gain first. Time the original action on identical populated data, alternating
builds. Start with five paired cold runs and twenty paired warm actions. Report medians and ranges, first
usable response, navigation, filters, invalidation and failures. Separate payload time from actual delivery.
Check single and overlapping taps separately. Fewer reads alone cannot prove speed. Investigate remaining
costs when the first load is still slow. Never infer live timing from simulation.

On GATE_PENDING keep the committed tree and private submit files intact. With custody, check the phase.
PHASE_REVIEW_PENDING ends this worker goal. The controller resumes the lane with the result. Without custody,
read the private result from the brief and follow FOLLOWUP_GATE. On approval repeat the original submit with
the same files and current authority. On rejection or missing proof investigate, repair and resubmit.
Only the controller dispatches a reviewer. Stop at three runs across the PR including uncertain launches.
Preserve safe work and give one precise remaining blocker. An explicit Architect assessment cannot waive a gate.

## Architectural review

Use the usual work, bugfix and plan paths. ARCHITECT_PENDING means the initial design owns launch.
Acknowledge the request promptly. Say that design is underway, never that a worker started.
Do not start a parallel lane. The Architect reads pinned source without tools or write access.
The worker checks the brief against current evidence. Keep existing decisions, scope and holds binding.
Use `helio issue brief N` for current requirements and retained behavior. Add `--path FILE` for
applicable guide suggestions. Check the actual working tree for closer guidance and examples, including
when the Architect is unavailable. Reuse that investigation across roles while its inputs are current.
For a resumed task, reconcile the newest answer with the issue. Replace superseded instructions and
retain independent constraints. Share the scope hash and relevant examples with any existing QA lane.
Before committing or reporting, `helio issue brief N --expect-scope HASH` detects a changed description.
Pass the same `--expect-scope HASH` to submit. Review changes and recheck only affected behavior. Existing authority and holds still apply.
A stale suggestion is guidance for an older revision. Reconcile it with the Lead before editing.
For a bug look for the same cause elsewhere, verify affected paths and keep fixes within authority.

On FOLLOWUP_ARCHITECT inspect `helio architect show --issue N`. Resolve missing evidence yourself.
For a real product decision use the current authorized conversation. Supply the answer using
`helio architect resume --issue N --resolution "answer and source"`. After fixing availability or
a failed launch use resume without a resolution. For a superseded request, verify the current
authorization, scope, main and plan before supplying a reconciled brief. Never infer approval from a review.

Only on an explicit owner or currently trusted human request, run
`helio architect review --issue N --message M --channel C --quote "exact request" --explicit-request --pr P`.
Use the person's own words in context. Exclude quoted, forwarded or bot text. A normal PR request, risk,
test failure or request for care never asks for a second review. Never solicit one by default.
For a future candidate use `--next-patch` instead of `--pr P`. Only when the person explicitly orders
review before publication use `--before-publish` before the worker submits. Register that request before
starting implementation. A held submit binds the committed patch. Wait for FOLLOWUP_ARCHITECT, share the
result privately with the authorized requester and relay it to the worker before retrying submit.
This requested assessment covers only its named revision. Automatic gates run separately. Respect separate no-push and human approval holds throughout.
To withdraw an assessment on explicit instruction from its requester or the owner use
`helio architect cancel --issue N --request ORIGINAL_MESSAGE --message M --channel C --quote "exact cancellation" --explicit-request`.
Review only means no edits. Always identify the revision inspected.

## Implementing without a plan

Resolve task identity first under issue-truth-workflow.md. Related closed issues
stay historical; new work uses a linked new issue. Authorize and plan the new
number from the current request, never from a completed issue's old approval.

An owner's or trusted user's request to implement an issue ("implement #8", "proceed" or "yes"
replying to your proposal to implement it) is one decision covering the work and its PR. Record and
launch it immediately: `helio work start --issue N --message M --channel C [--note-file F]`. It removes
`needs-owner-review` and launches the lane with a rendered phase brief. The job's Done is the PR
being ready or merged; a managed worker phase ends at verified custody handoff.
For live beta requests, pass the requested checks and source message IDs to the lane in the note.
Relay later requests or cancellations to the active lane. A plan or note alone grants no authority.
Assign each requested run to one lane. When a separate QA lane is already testing the same revision,
use its result and report any gaps. Keep live checks in verification unless the requester made them a scope requirement.
Add `--hold no-pr|no-push|no-commit` only when the requester's own words ask for it; a held
lane verifies locally and waits, and a later clear request ("make the PR") recorded with
`helio work authorize` lifts it. `helio work start --issue N --from-authorization` relaunches from the
recorded request (backstop events, failed launches). A genuine blocker: `helio work block --issue N
--reason TEXT`, then one question to whoever can decide; a newer request supersedes the block. The receipt survives intake acknowledgement, restarts
and elapsed implementation time. Its creation receipt is marked used after verified PR creation;
that does not revoke authorized updates to the same PR. Never ask separately for the commits
and ordinary pushes needed to implement or revise the requested work.
Receipts are per issue: when one human request clearly covers several tasks, record each
resolved issue. Completing one task does not revoke the other tasks from that request.

Decide intent and the issue from the permitted conversation before invoking the command.
A request can ask for a separate PR before its issue exists, contain a side question or rule out
a workflow. These do not cancel the instruction. Do not record a conditional suggestion or a
cancelled request as authorized work. The helper checks source identity, trust, location and
integrity; it does not decide the meaning of English. Before a new PR it rechecks the current
source against the recorded fingerprint. Accepted legacy sources without a fingerprint must
still be unedited on Discord. Inspect a changed or unavailable source instead of asking for
the same clear decision again.
The scope is the current issue body (`helio issue show N`): build its confirmed requirements and leave
its open questions out. The lane follows the brief below without the plan check; its result file has
one `scope` row per confirmed requirement, `deviation` for anything left open, which makes the PR
`Refs #N` and keeps the issue open. A work authorization never approves a merge or restart.

## Revising an existing PR

A direct owner/trusted instruction such as "remove that fact", "fix this in #14" or
"change the copy" in the PR's conversation requests the revision, including its
necessary commit and non-forced branch update. Resolve the target from permitted
context and lane records. When the PR is still open and managed (`helio pr phase show --issue N` finds it; a merged
PR's change is a linked follow-up under issue-truth-workflow.md instead), add the change to the
issue's confirmed requirements with `helio issue update --issue N --body-file F --note-file F --message M
--channel C`, where M is their message and is recorded before you acknowledge it (`--question QID` when they
answered a Helio question). The controller then reworks the same PR at once, with no owner question: a new
generation whose brief carries the note. The update refuses a requirements change without its source. Someone
else's request becomes a question for trusted staff (questions.md), applied with `--question QID`; `--unsourced`
leaves the decision to the owner. For an open issue without a managed PR, record the new source with
`helio work authorize` for that issue. For closed history, first resolve the
linked new issue under issue-truth-workflow.md. Carry its current scope/limits
into the existing PR lane and update through `helio pr submit`. Do not ask
"may I commit?" or "may I update the PR?"
after that request. If plan mode applies, clear explicit feedback can authorize
the revised scope through `--from-message` and `--resolved-approval`; do not ask
the same decision twice. Proposals, ambiguous targets and explicit publication
holds still need resolution. A real denial, conflict or changed source is a
fact to diagnose, not a reason to invent a missing approval.

## PR recovery and readiness

For a specific completion claim use `helio pr check --issue N --evidence` at handoff.
It includes readiness and matches published tests and screen checks against the current PR,
main and issue scope. Read the actual assertions and images for the disputed behavior. Passing
CI alone cannot establish a particular label, live deployment or beta result. If the receipt is
stale, check the current diff and obtain just the missing evidence. Routine CI tracking stays with
the controller. Never rerun a full suite merely to answer a progress question.

Use focused checks during editing. On unchanged retries submit can reuse passing unit evidence
and offline captures for up to 30 minutes. Screens render again. Authorization, regression proof,
current revisions and publication checks still run. Use `--fresh` on `helio pr visuals` or
`helio pr submit` for suspected stale results, failing checks or a requested rerun. No automatic
second Architect review. `helio metrics --json` counts reuse markers visible in lane output.

New jobs admitted with `HELIO_PR_CUSTODY=on` carry a phase descriptor. Follow
their generated brief: create the exact active phase goal, acknowledge it with
`helio pr phase start --issue N --generation G`, implement, then submit.
Submission owns the full integration suite and returns a verification ID.
Transfer waiting with `helio pr wait --issue N --generation G --verification ID`;
check `helio pr phase check --issue N --generation G` before completing that
worker goal. `PHASE_HANDED_OFF` finishes the phase while CI remains pending.
The controller safely releases the worker, observes CI, schedules bounded
infrastructure recovery, and resumes the same session with a fresh generation
only for actionable repair. Workers never rerun CI, wait for CI, claim job
completion or close the lane after handoff. Only the controller moves generations (a repair, a revision, your
answer to a worker): a live worker's older check then prints `PHASE_SUPERSEDED`, it finishes that goal, and the
controller resumes it with the new brief. Never tell a worker to continue in its old generation.
When the controller asks the owner about an exhausted repair (`repair-exhausted`), diagnose why the round
returned without handing off, then take one more round yourself with `helio work unblock --issue N --lead --reason
DIAGNOSIS`; it closes the owner's question. The owner decides only if your round runs out too.

Scope is the issue's current confirmed requirements until the first handoff: updating the issue after
an answer before submitting is expected. The handoff binds the scope that submit verified, and later
controller effects require the issue to keep it.

A blocker is recorded with `helio work block --issue N --kind KIND --reason R`, adding `--question QID` when a
Helio question will resolve it; it works before or after submit. The kind names who clears it:

| Kind | Cleared by |
|---|---|
| `clarification` (how to proceed) | The lead at once: `helio work unblock --issue N --lead --reason ANSWER` |
| `environment` (interpreter, dependency or tool) | The lead after repairing it: `--lead --reason WHAT_WAS_FIXED`; the command first syncs the interpreter with main's requirements and refuses unless every test module of the task's revision imports. Proofs, beta and `helio work sync-env` sync it from main only: a task's own requirement change is never installed into the shared interpreter |
| `decision` (product or scope choice; the default) | The requester or trusted staff: the answered question, or their message with `--message M --channel C`, sent after the blocker and replying to Helio's message about the issue or naming it (otherwise it is refused; ask them to reply there) |
| `authority` (denied path, work only the owner may allow) | The owner only, asked at once by the controller; never a staff message |

`helio pr phase check` then prints `PHASE_BLOCKED`, which finishes the worker goal; a blocked phase never hands
off or becomes ready. Acknowledging that question with `helio question ack QID` clears it, unless the reply did
not settle it (it asks back or answers something else): then acknowledge with `--unsettled REASON`, answer
them, and apply their later decision with `--message M --channel C`. Otherwise run
`helio work unblock --issue N --question QID` (answered by the owner or a trusted user) or
`--message M --channel C` (a new request or decision from the owner, the requester or trusted staff). A live
worker continues in its generation; a released one is woken once with a new generation. A pause is never
overridden by a clear. Submit refuses while the work request still carries a blocker.

`FOLLOWUP_PR_CUSTODY` is a durable internal event. Read its `read` command,
reconcile its current generation/status, act as below, then acknowledge its event with the
supplied `ack` command.

### Custody events

No managed lane may stop silently: a stop reaches you after 30 minutes and the owner after 90 minutes, as one
question with buttons on the `custody-issueN` lane. A worker blocker follows its kind instead: `authority` asks the
owner at once; `environment` never asks the owner (one owner-only incident notice at 90 minutes, no decision);
a `decision` already asked of the requester or staff reaches the owner only after 24 hours. Act by state:

| Event | Your action |
|---|---|
| `waiting`, `repair` | Acknowledge; the controller acts. |
| `ready`, `settled` | Recheck current head, checks, outstanding replies and `helio pr phase show`. Send each outstanding `deliveries` entry to its channel and target with evidence.ts or reply.ts `--event KEY` using its event, then acknowledge. Superseded events need no send. `helio pr phase ack` refuses until that send is recorded; `--no-completion REASON` only when the requester must not be told. Internal retries share a receipt. A new correction gets its own completion. |
| `decision` "Asked owner (QID)" or "Owner answered QID" | When answered, apply it: `helio pr phase decide --issue N --question QID` (add `--option LABEL` for a typed reply; `--title`, `--body-file`, `--restored-body-file` when the option creates an issue). Never `helio question ack` a custody question. |
| `decision` "Parked until the owner decides" | Nothing until the owner speaks; then apply his message: `helio pr phase decide --issue N --message M --channel C --option LABEL`. |
| `decision` "edited outside Helio" | Review the issue and adopt it with `helio issue update ... --question QID` or `--message M --channel C` naming who asked; a change from the owner or a trusted user reworks the PR, anyone else's becomes the owner's scope question. |
| `decision` "Requirements changed after merge" | Create the linked follow-up with the requester's message (`helio issue followup`); without one, the controller asks the owner. |
| `decision` "Worker blocked" | Act by its kind (table above): answer a clarification, repair an environment, or get the requester's or trusted staff's decision and apply it with `helio work unblock --issue N --message M --channel C` (or `helio pr phase decide --issue N --message M --channel C`). Never send the owner a plain message about a blocker someone else can clear. |
| `diagnosis` "Stopped N min" or "made no change" | Inspect `helio pr phase show`, the lane pane and `dori show`; fix within your authority (tell the lane a fact, retry a delivery, `helio work unblock --issue N --lead --reason R` for a stall, no-progress, clarification or environment blocker); otherwise the owner question follows at 90 minutes. |
| `held` at the requester's request | Tell the requester once; no action. |
| "Owner-only incident" (Helio fault or environment) | Send it to the owner once, owner-only, with what you already tried; then acknowledge the event. It asks no decision; for an environment incident keep repairing (`helio work sync-env`) and clear it with `--lead`. |

Acknowledgement records delivery, not completion or new
authority. `helio health --json` exposes custody, next owner/probe and last
meaningful progress. Repeat observations do not warrant repeat announcements.
An unavailable lead leaves events pending. Admission off affects new jobs;
existing custody continues, including pending repair and settlement. Rollback
keeps the new handlers until all managed work settles or custody is explicitly
transferred.

An authorized task includes routine repair until its PR is usable. Fetch main
on launch/resume and before submission; the isolated checkout does not inherit
owner pushes. Merge current main into the task tree, preserving both intents.
If Git stops at conflicts, inspect the conflicting code and tests, resolve and
commit in that tree, then resubmit. A conflict is not a request for permission.
Do not switch, reset or stash someone else's shared work.

`helio pr submit` merges main before its integration suite and rechecks main
before publication and delivery. If main moves, incorporate it and verify the
new head through the same submission. A non-fast-forward push means inspect the
remote's new commits and reconcile them; never force-push or open a duplicate PR.

`helio pr check --number N` reads the current head, main ancestry, mergeability
and CI. The existing follow-up monitor checks open canonical `helio/` PRs every
five minutes, even after the worker closes. `FOLLOWUP_PR_REPAIR` is internal work:
read its command, resolve the issue/lane and original authority, then resume that
job. Repeated events while repair is running need no second lane or human reply.
`FOLLOWUP_PR_WAIT` means a named check or GitHub calculation is pending;
subscribe to its change. `FOLLOWUP_PR_READY` supplies the observed head/base;
announce only a new result the requester is waiting for.

For failed CI, inspect the failed run/job logs, reproduce the cause, fix the task
or integration regression and resubmit. Diagnose unavailable infrastructure or a
pre-existing failure before escalating; do not skip, weaken or disable checks.
An actual product-intent conflict needs one question explaining both intents and
what you tried. Preserve explicit holds and original autofix scope/path/size
limits; a monitor event never grants broader authority.

Report after repair, or when a diagnosed blocker needs a human/resource. Record
the checked head, main revision and CI result in the job. For requester replies
and required progress updates follow lead-turns.md, "Writing the reply".
Repairing a published head invalidates approvals pinned to its old head.
Merge and restart checks still apply.

## Opting into a plan

Use plan mode only when the owner or a trusted user asks for a plan or to finalize an issue
("finalize #4", "plan #4 first", "put the plan on the issue"). Finalizing means: post the plan
and wait. It never means building. Other requests and standing autofix work as usual.

The plan is a one-minute read that lets a person confirm you understood the request and are
heading the right way. It is not an implementation plan; your lane keeps its working steps
private. The approved plan is the contract the PR is checked against.

## Steps

1. Record the planning source before acknowledgement:
   `helio plan request record --issue N --message M --channel C`.
   This preserves planning consent across clarification and restarts without authorizing implementation.
   Clarify first. Ask open questions in the conversation; the plan's "Needs your answer"
   section is only for what is still undecided when you post.
2. Write the plan as JSON fields (below) to a file, run the self-check, then post:
   `helio plan post --issue N --file PLAN.json --announcement-file OUT.txt --request-message M`.
   `--request-message` (the owner's or trusted user's request) is needed only for the first post.
   First posting also records a still-pending source for compatibility. An acknowledged source
   without a receipt cannot be reconstructed. Identical retries return the same revision and
   recreate OUT.txt; changed content still needs a change note.
3. Post OUT.txt with buttons in the request's conversation, or in the staff chat for staff-initiated
   work: `helio confirm plan --issue N --revision R --text-file OUT.txt --channel C --reply-to M`.
   It replaces the buttons of any earlier revision. If the requester cannot approve, also reply to them:
   "I've written up a plan for <issue link>; the team will review it."
4. On `INBOUND_CONFIRM` with outcome `approved`, run `helio plan approve --issue N --confirmation ID`;
   for a typed approval you have interpreted in context run `helio plan approve --issue N --message M --resolved-approval`.
   `INBOUND_PLAN_FEEDBACK` is a reply to the plan message with suggested changes (`helio confirm feedback ID`): revise and post
   again with `--from-message M`. If that reply also said to go ahead ("6 hours instead, then go"),
   approve the new revision with `helio plan approve --issue N --message M --resolved-approval` without asking again.
   A side question or method constraint does not cancel clear approval. Suggestions, unresolved scope,
   conditions and cancellations are not approval: resolve them before invoking approve.

`helio plan show` and `check` only inspect. An edited GitHub plan needs explicit
`helio plan adopt --issue N`; adoption preserves the human text and resets approval.
Use `helio plan request cancel --issue N --message M --channel C --from-message X`
for an explicit permitted cancellation. `helio plan drop --issue N` also cancels
accepted unpublished planning. A cancelled request never rearms itself.
`PLAN_PENDING` (exit 2) retains work after a busy issue, interrupted read or uncertain write.
Resume the same command; the existing follow-up pass reconciles saved effects.
Never send a second comment merely because the first response was lost.
Only announce publication after `PLAN_POSTED` verifies the revision, URL and label.
   The flag records your interpretation; it cannot bypass identity, source, recipient, issue or revision checks.
   Legacy callers without the flag retain the conservative parser. Production approvals do not use this flag.
   On `PLAN_REFUSED`, inspect the failed fact and recover within existing authority; ask only for a real missing decision.
5. On `PLAN_APPROVED`, use the accompanying WORK_STARTED or ARCHITECT_PENDING receipt.
   If admission was interrupted or disabled, run `helio architect start-plan --issue N` once.
   Approval covers commit, push and PR. Never launch another manual lane.
6. Plans awaiting approval are counted in `helio status` and the greeting.

Lane brief (include the approved fields from `helio plan show --issue N --json`):
1. Run `helio plan check --issue N`; stop unless it prints `PLAN_APPROVED`.
2. Use the lane's task worktree and `helio/` branch; `helio/issue-N` is a default for new work,
   not a requirement to rename an existing lane. Include current `origin/main` in that tree.
   Build exactly the approved Scope; add
   regressions for changed behavior. Use direct `ulw`, sized to the actual change, unless the
   requester selected another method. Do not create a planning pipeline merely to launch a lane.
3. Follow the latest authorized live beta request for this task, including follow-ups after the plan. Plan approval alone never requests a run.
4. If the work needs unrequested scope, decisions or Done-when changes, report the missing
   decision. A clear authorized follow-up already supplies its requested correction; the lead
   records that scope/source without another permission round. Mechanical details need no approval.
5. Write a result file, one entry per Scope row and per Done-when item, in order:
   `{"scope": [{"status": "met", "evidence": "test_name"}], "done_when": [...]}` (status `met` or
   `deviation`), and a report from [GitHub writing](github-writing-workflow.md). Then run
   `helio pr submit --issue N --result-file RESULT.json --report-file REPORT.json`.
   Run focused `pytest <file>` checks while implementing; `pr submit` owns tiered verification
   (scoped/asset checks or full suite when shared core changes). Do not run a full suite manually
   before submit. Submission discovers the matching task worktree
   independently of the shared checkout and interpreter. Named lane branches are valid:
   run from the actual task tree, or pass its recorded `--worktree PATH` from the lead/shared tree.
   Without either, only a unique issue-numbered tree is a discovery fallback.
   Keep unrelated shared changes untouched. It handles normal branch
   updates and verifies the actual remote, PR head and latest main. An existing PR is updated when necessary;
   its URL alone is not success. Failed or uncertain creation does not spend authority before
   read-back establishes the PR and intended head. Do not create a duplicate to recover.
6. For a managed phase, follow the custody handoff above and finish its exact worker goal.
   For a legacy lane, run `helio pr check --number PR_NUMBER` using the published PR's number; resolve failed checks/conflicts before claiming
   readiness. Pending CI may be reported accurately while its watcher stays active.
   Return the result, verified head/base, checks and evidence paths privately to the lead, then claim
   done. The lead sends the routed completion once; do not also send it through evidence.ts.

Revisions: post again with `change_note` ("window 8 to 6 hours"). A content change prints
`PLAN_APPROVAL_RESET`; send the new announcement and ask for approval of the new revision.
Hand edits on GitHub are adopted automatically as a new revision (`PLAN_ADOPTED`): send its
announcement for approval; do not ask whether to adopt. `helio plan drop --issue N` ends plan mode when asked.

## Fields

| Field | Limits | Rule |
|---|---|---|
| `title` | 70 chars | The outcome, not the task: "Shorter match confirmation window", not "Refactor timer". |
| `size` | Small, Medium or Large | The appetite. |
| `live_beta` | | "Not requested" or "Requested by <name>: <what>" for an explicit, authorized request. |
| `in_short` | 40 words | The result for users in plain words; describe the outcome, not "I will". |
| `why` | 1-3, 25 words each | The problem and who it affects, with the requester's name. |
| `scope.changes` | 1-6 rows, 80 chars per cell | `where`, `today`, `after` in user words: commands, buttons, messages, rules. Internal-only work is one row "No visible change" with the reason. |
| `scope.not_included` | 0-3 | Only what a reader could plausibly expect but won't get; never filler. |
| `decisions` | 0-6 | `question`, `decision`, `decided_by`: a name, or "Helio" for your own call (shown with a flag). |
| `open_questions` | 0-4 | Any open question makes the plan a draft that cannot be approved. |
| `done_when` | 0-4, 120 chars | Extra outside-visible checks the Scope table does not already say (edge cases, what stays unchanged). Scope rows are checked in the PR automatically. |
| `risks` | 0-3 | `level` (Low/Medium/High), `what`, `mitigation`. |
| `technical_notes` | 600 chars | Optional, collapsed: areas at module level, data changes, test approach. No code. |
| `change_note` | 120 chars | Required from revision 2. |

The word/character targets and language recommendations above are editorial advice,
not posting gates. Keep plans readable, but do not rewrite useful content merely to
satisfy a style counter. `PLAN_ADVICE` is non-blocking. `PLAN_INVALID` names malformed
fields or actual rendered-comment overflow; the complete GitHub comment must fit
65,536 characters, including encoded metadata.

## Self-check before posting

1. Would the requester recognise their request in `in_short`?
2. Is every Scope row in user language?
3. Is every decision you made yourself marked "Helio"?
4. Is there a tempting extra a reader might expect? Name it under `not_included`; otherwise leave it empty.
5. Can each Scope row and Done-when item be checked without reading code, and does Done-when add
   only what the table does not say?

Good `in_short`: "Players get 8 hours instead of 24 to confirm a match, with one reminder before it
expires." Bad: "I will refactor the confirmation timer in the match service and add a scheduler job."
Good Done-when: "Matches created before the change keep their 24 hours." Bad: "The 8-hour window
works." (repeats a Scope row).

## Outputs

`PLAN_POSTED`, `PLAN_ANNOUNCEMENT_FILE`, `PLAN_APPROVAL_RESET`, `PLAN_INVALID`, `PLAN_AUTOFIX_ACTIVE`
(an automatic fix PR is open: stop it or point to it first), `PLAN_APPROVED`, `PLAN_AWAITING`,
`PLAN_DRAFT`, `PLAN_EDITED_OUTSIDE_HELIO`, `PLAN_NONE` (not in plan mode: work as usual),
`PLAN_DROPPED`, `PLANS_AWAITING count=N`, `PLAN_PR <url>`, `PLAN_REFUSED <reason>`.
