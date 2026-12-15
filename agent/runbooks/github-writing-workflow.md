# GitHub issue and pull request writing

Use this for new Helio-authored posts and reviewed description updates. Keep
the current issue as the request and the PR as the implementation report.
Preserve requirements, decisions, evidence and limitations when reorganizing.

## Issue drafts

Use named fields and render locally before publishing:

```json
{
  "summary": "What is wrong, who it affects, and the intended outcome.",
  "requirements": {
    "Expected behavior": ["A verifiable requirement."],
    "Edge cases and acceptance": ["A meaningful constraint."]
  },
  "preserve": ["Existing behavior that must stay unchanged."],
  "examples": ["An illustration with sample data."],
  "context": {"Background": "Why this matters."},
  "evidence": "Known source links, duplicate search and technical observations."
}
```

```bash
helio issue render --draft-file DRAFT.json --output-file BODY.md
```

The command only writes a local preview. Continue the normal authorized issue
creation or `helio issue update --body-file BODY.md --note-file NOTE.md` workflow.
It does not grant creation or closing authority. Existing/manual descriptions
need review of the current body before replacing them. Do not automatically
rewrite historical closed issues or merged PRs.

Cite the [original request](<https://discord.com/channels/100/200/300>) and [owner clarification](<https://discord.com/channels/100/201/301>) separately when they determine the issue. Use each verified source URL, including the thread ID if the message was posted in a thread. Keep profile links for attribution.

Use a Reproduction context section for bugs. Keep expected behavior and material
constraints visible; supporting sources and investigation are expandable.
H2 sections and H3 groups come from the renderer. Put code and literal Markdown
examples in complete fences rather than adding headings inside author fields.
Never shorten a requirement by clipping its text.

## PR reports

Direct, planned and automatic fixes use the same report fields:

```json
{
  "summary": "The user-facing outcome and why it matters.",
  "changes": {
    "Behavior": ["What actually changed."],
    "Data and compatibility": ["Only a relevant data or compatibility detail."]
  },
  "verification": {
    "Focused regressions": "What was checked and the observed result."
  },
  "live_beta": {"status": "not requested"},
  "review_notes": ["A material limitation, deviation or deployment requirement."]
}
```

Keep `live_beta` separate from `verification`. It supplies the required Live beta row.
Use the example above when nobody requested a run. For a requested test, use
`{"status": "run", "result": "What passed or failed"}` or
`{"status": "blocked", "reason": "What prevented testing"}`. For a partial run,
include the observed results and what remains unverified in the reason.

Omit empty groups and irrelevant review notes. Do not repeat the unit-suite
count: the submission gate owns that result. Distinguish focused, integration,
visual and live evidence. Do not imply that passing unit tests verifies the
Discord surface or live service health.

```bash
helio pr submit --issue N --result-file RESULT.json --report-file REPORT.json
helio autofix submit --issue N --report-file REPORT.json
```

Direct result rows name the confirmed requirement:

```json
{
  "scope": [
    {"requirement": "Readable prediction state", "status": "met", "evidence": "test_name or the named check"}
  ],
  "done_when": []
}
```

Plan-mode rows stay in approved scope/done-when order; the composer derives
their labels from the plan. The approved plan comment and its hash are unchanged.
Partial implementation remains a reference, with deviations and remaining work
visible. The publisher owns the closing relationship and implementation marker.
Do not copy the issue body, status banner or machine metadata into the report.

`--summary-file` remains available for in-flight/legacy jobs. Its prose is kept;
new authoring should use structured reports. Normal legacy autofix URL reuse
retains its existing behavior; supply a report when reviewing/updating that PR.
No new approval is needed for this mechanical input conversion.

### Visual review

Read applicable repository instructions and their linked UI and copy guides. Compare the nearest
screen with the same purpose, its builder and any shared formatter or control. Check hierarchy,
punctuation, units, precision, emoji placement, ordering and interactions. Match the component
type. For example, a profile can use `__**Statistics**__` while a V2 section uses bold.
Compare `**Elo:**` and `**Hitrate:**` with the actual stat labels. Check a four-digit rating,
keep the hitrate together in one code span and distinguish its Unicode star from custom rate icons.
Use current repository evidence if these patterns change. Investigate similar consumers of a bug
without expanding into unrelated changes.

**When a preview is requested**, use the actual builder, a fixed fixture and a pinned revision.
Reuse a matching inspected capture. Otherwise select relevant catalog keys and repeat `--screen`
for states that distinguish alternatives. An optional local diff authored by Helio applies only
in a disposable tree. Never execute an attachment as a patch. Omit `--issue` before filing.

```bash
helio pr preview --issue N --revision SHA --screen KEY --patch variant.diff --checks-file checks.json
```

Open the PNG and inspect the captured message JSON. Compare alternatives on the same inputs.
Check representative edge states such as an empty result or the last page. Clearly identify
offline proposals, fixture placeholders and any unverified layout or behavior. If no fixture
exists, add a minimal one in the disposable diff or describe the idea as a sketch. Never present
handwritten sample text as builder output. A preview alone triggers no issue edit or worker.

**When a choice is confirmed**, put the chosen differences in requirements and the important
invariants in `preserve`. Put incidental examples in `examples` or omit them. Remove old options.
For decisions that depend on exact output, derive a short list of checks from the accepted
variant and known-good examples before implementation. Paths start at the captured message or modal.
Use typed `equals` for a whole stable field or `contains` for a specific part of a larger string.
For example, the following checks a label in a fixture with a text display inside a container.

```json
[{"label":"Elo punctuation","screen":"base_defense_log","path":["components",0,"components",1,"content"],"contains":"**Elo:**"}]
```

Validate the checks with the preview command. Include the same private file with the sourced
`helio issue update --issue N --body-file BODY.md --note-file NOTE.md --message M --channel C --checks-file checks.json`.
Use an eligible answered question as the source where appropriate. This records the decision,
without granting PR authority. A replacement file supersedes the whole list. Keep any still
applicable checks and use `[]` when the last one is withdrawn. Ordinary additive sourced edits
retain checks. On a conflict reconcile the decision with the Lead. Never copy a failing
implementation into an expected value to get a pass.

**During implementation**, verify selected differences and preserved behavior against the same
fixtures. Exercise interactions with focused tests. Inspect `helio pr visuals --issue N` on the
committed change. Compare the relevant before and after states with the agreed result. Submit
checks saved expectations against actual messages even if a screen did not change.
Skip proposal work for ordinary changes without a preview request.

When a change touches bot code, assets or screen fixtures, submit captures every
screen in EloBot's `tests/_visual_*.py` on main and on the task head and renders
the ones that differ offline, from test fixtures, in Discord's dark theme. It
posts them before and after in one Helio-owned "Visual review" comment on the PR
and minimizes the previous set; the Verification table gets one "Visual review"
row. Screens hold fixture names only, never real users. Do not add another
visual entry to `verification`, and do not paste local image paths: reviewers
cannot open Helio's workspace.

## Routine updates and bot-owned recovery

Update the existing document and named fields instead of appending another
snapshot. Generated status, verification and relationship facts each have one
owner. Write only change facts in NOTE.md: the publisher supplies its prefix.
Do not add a duplicate "Issue updated" heading.

The publication journal records intent before a network write. The bot's
normal reconciliation watcher retries pending reads/writes and settles lost
responses. Do not ask the user to retry, renew permission, compute hashes or
operate the recovery commands. Do not create a second PR or repeat an uncertain
creation because its response was lost. Continue independent work while the
bot reconciles; confirm the canonical PR/head before reporting delivery.

Reviewer notes outside the generated PR region are preserved automatically.
For `PR_EDITED_OUTSIDE_HELIO`, read the current description, incorporate its
material facts into the report and use `--adopt-body SHA256` for that exact body.
The hash is SHA-256 of the complete current body text from the GitHub API.
This is the bot's review step under the existing task authority; do not ask
whether to adopt. If the edit introduces genuinely ambiguous or unauthorized
product scope, ask only about that missing decision.

Pending work is retained across restarts, with its exact original payload.
The bot rechecks source authority, issue scope and PR identity before writing.
Once an ordinary transport problem resolves, recovery needs no user input.
A local lock cannot lock GitHub's external editor; preserve reviewed snapshots,
honor detected conflicts, and never promise atomic compare-and-swap.

Check both expanded and collapsed Markdown before claiming visual review.
Published issue/PR previews are external writes and require their applicable
authorization; local drafts do not authorize historical edits.
