# Helio

Helio turns Discord bug reports into tested pull requests for EloBot. The team
can review a change in the same conversation and approve the exact revision
to merge or deploy.

[Setup](docs/setup.md) · [Operator guide](docs/operator-guide.md) · [Discord administration](docs/helio-admin.md) · [Architecture](docs/architecture.md)

## How the team works

[![The Lead coordinates Discord requests, optional Architect reviews and four worker slots. The PR controller tracks CI and resumes the same worker for repairs.](docs/images/agent-team.svg)](docs/images/agent-team.svg)

Anyone can report a bug. The Lead checks the running revision and existing
issues, then records the agreed scope in GitHub. Owners and trusted contributors
can authorize implementation through PR creation. Small confirmed bugs qualify
for [autofix](agent/runbooks/autofix-workflow.md) only with a regression test
that fails before the fix and passes afterward.

The [Architect](docs/operator-guide.md#architect-rollout-and-recovery) checks
repository conventions, reusable components and related bugs. The default
pilot reviews up to ten tasks per repository privately, without delaying workers.
Enforced mode puts the design in the brief before dispatch. A second review
runs only on request.

Each worker gets a Git worktree and a brief that separates examples from
requirements and lists what to preserve. Helio checks for scope changes and
compares the Discord payload with saved UI expectations before submission.

The default limit is four concurrent workers. With [PR custody](agent/runbooks/issue-plan-workflow.md#pr-recovery-and-readiness)
enabled, a worker releases its slot while CI runs. If a check needs a code fix,
the controller resumes the same session.

## Helio in Discord

### Preview a change

[Offline previews](agent/runbooks/github-writing-workflow.md#visual-review)
use EloBot’s message builders and sample data. For PR #84, Helio showed the
heading above all seven images and identified what an earlier beta test covered.

<details>
<summary>View the gallery preview and verification notes</summary>

<p align="center">
  <a href="docs/images/gallery-preview.svg"><img src="docs/images/gallery-preview.svg" width="720" alt="Helio shows a seven-image gallery without the numbered list, describes earlier keyboard testing and flags a failing integration job."></a>
</p>

</details>

On unchanged retries, Helio can reuse passing unit results and screen captures
for 30 minutes. It renders the images again and rechecks authorization before
publishing the PR. Merging requires separate approval.

<p align="center">
  <a href="docs/images/merge-approval.png"><img src="docs/images/merge-approval.png" width="640" alt="Helio asks whether to merge PR #84, shows the tested commit and passing checks, and offers Merge and Cancel buttons."></a>
</p>

### Test on Elo Beta

On request, Helio [tests in Discord](agent/runbooks/discord-qa-workflow.md#live-beta-testing)
with a QA account. On PR #91 at `13d7f99`, `/base view` showed all three star
rates on one line and displayed the Elo rating as `1462` without a comma.

<details>
<summary>View the live beta test for /base view</summary>

<p align="center">
  <a href="docs/images/live-beta.svg"><img src="docs/images/live-beta.svg" width="720" alt="Helio reports a live test of /base view on Elo Beta at 13d7f99. The performance panel shows Elo 1462 and three star rates on one line."></a>
</p>

</details>

### Approve a merge and restart

PR #91 changed after the beta test. Helio reported passing unit and integration
tests for `0369c35`. The owner approved the merge and restart. Helio then
confirmed that EloBot was back online on `ee10ddc`.

<p align="center">
  <a href="docs/images/merge-and-restart.svg"><img src="docs/images/merge-and-restart.svg" width="720" alt="Discord thread showing the release request, owner approval and confirmation that PR #91 was merged and EloBot restarted on ee10ddc."></a>
</p>

### Ask a follow-up question

How many of the 247 Great-tier entries were Dragon Cliffs? Helio used the
same season cutoff and found 36. The records could include repeat layouts.

<details>
<summary>View the season breakdown and follow-up</summary>

[![Helio reports missing quality data, then narrows 247 Great-tier entries to 36 Dragon Cliffs entries.](docs/images/season-analysis.svg)](docs/images/season-analysis.svg)

</details>

## Running Helio

Use `/status` to check the Lead and Architect, then `/lanes list` to see
which issues workers are handling. Only you can see your panel. Helio
rechecks permissions on every action.

<p align="center">
  <a href="docs/images/slash-status.png"><img src="docs/images/slash-status.png" width="412" alt="The /status panel shows a verified Lead, an Architect designing a change for issue #93, and Start, Stop and Refresh controls."></a>
  <a href="docs/images/slash-lanes.png"><img src="docs/images/slash-lanes.png" width="412" alt="The /lanes list panel shows two working lanes and one hibernated lane, with issue links, filters and a menu to open a lane."></a>
  <br>
  <em>Offline previews with sample data · <a href="docs/helio-admin.md">All slash commands</a></em>
</p>

- [Workspace modes](docs/helio-admin.md#automatic-operation) include Manual,
  Automatic and Always on. In Automatic mode, eligible messages wake Helio.
  Idle shutdown starts in observation mode with an eight-hour window.
- [Conversations](docs/operator-guide.md#conversations) waiting for a requester
  close after 72 hours by default. If Helio owes the reply, the conversation
  moves to review after seven days.
- Idle workers can release their slots and resume with their files and sessions
  intact. Queued work survives restarts.

Helio runs under a dedicated Linux account with Bubblewrap and network
restrictions. Separate services hold the credentials for beta maintenance
and production restarts.

## Quick start

This repository contains Helio’s deployment kit, including its
[maintained Dori fork](vendor/dori-mode/FORK.md), agent instructions and
Discord integration. EloBot lives in a separate repository.

Follow the [setup guide](docs/setup.md) for Windows with WSL Ubuntu 22.04 and
systemd. It covers omo, herdr, Bun, Python 3.12, Node 24, the GitHub CLI,
the Discord bot and the isolated account.

From the repository root, create the configuration and preview the owner installation.

```sh
python3 scripts/helio_config.py init
# Fill in ~/.config/helio/helio.env using helio.env.example
python3 scripts/install.py --profile owner
```

Check the settings in [`helio.env.example`](helio.env.example) and review the
proposed changes before running `python3 scripts/install.py --profile owner --apply`. Finish
the isolated runtime and service setup before the first `helio start`.
Check readiness with `helio doctor` in another terminal.

| Command | Purpose |
|---|---|
| `helio start` / `helio resume` | Start a new lead or resume the last one |
| `helio doctor [--json]` | Inspect startup, queues, recovery and work state |
| `helio version` | Compare source, installed and running revisions |
| `helio update [--preview]` | Apply managed updates to the owner installation |
| `helio deploy [--restart]` | Update both installations, then optionally restart |
| `helio restart` | Replace the lead and keep the sandbox and lanes |

## Documentation

| Guide | Covers |
|---|---|
| [Setup](docs/setup.md) | Dependencies, configuration and isolated runtime |
| [Workflow](docs/workflow.md) | Day-to-day use inside Helio |
| [Operator guide](docs/operator-guide.md) | Procedures, workers and recovery |
| [Administration](docs/helio-admin.md) | Discord slash commands and panels |
| [Architecture](docs/architecture.md) | Components and trust boundaries |
| [Startup recovery](agent/runbooks/startup-recovery-workflow.md) | Bounded repair after interruptions |
| [Migration](docs/migration.md) | Memory snapshot export and restore |
| [Broker updates](docs/broker-updates.md) | Updating the installed root brokers |
| [Workflow contracts](docs/workflow-contracts.md) | What one task covers, PR repair and follow-up issues |

## Repository layout

| Path | Contents |
|---|---|
| [`agent/`](agent/README.md) | Prompts, profile overlays, runbooks, launchers and helpers |
| [`discord-inbound/`](discord-inbound/) | Intake, authorization, delivery, replay and interactions |
| [`vendor/dori-mode/`](vendor/dori-mode/FORK.md) | Maintained Dori skill and CLI fork |
| `scripts/`, [`isolation/`](isolation/README.md) | Configuration, install, diagnostics and privileged services |
| [`omo/`](omo/README.md) | Configuration installed into the EloBot checkout |
| `tests/` | Offline Python regression tests |

## Testing

The offline suites use disposable state and leave live Discord and production untouched.

```sh
# Isolated parallel run, with a matching test inventory from unittest discovery
~/PythonProjects/elo-bot/.venv/bin/python tests/run_parallel.py -j 8
# Serial reference
PYTHONDONTWRITEBYTECODE=1 ~/PythonProjects/elo-bot/.venv/bin/python -m unittest discover -s tests
(cd discord-inbound && bun test --timeout 60000)
(cd vendor/dori-mode/scripts && bun test)
```

<details>
<summary>Installed-helper tests (disposable home)</summary>

```sh
(
  set -eu
  test_home="$(mktemp -d)"; trap 'rm -rf "$test_home"' EXIT
  test_home="$(cd "$test_home" && pwd -P)"
  mkdir -p "$test_home/.agents/skills"
  cp -R vendor/dori-mode "$test_home/.agents/skills/dori-mode"
  python3 scripts/install.py --profile isolated --home "$test_home" --apply
  cp agent/helpers/*.test.ts "$test_home/.dori/elobot/"
  HOME="$test_home" bun test "$test_home/.dori/elobot/"{browser-env,thread-target,reply,evidence,discord-text}.test.ts
)
```

</details>

Keep credentials, runtime state and the private `memory/` snapshot out of Git.
