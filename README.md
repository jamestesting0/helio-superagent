# Helio

Helio helps the EloBot team investigate reports, review changes and approve
releases from Discord. It keeps the request in a GitHub issue, opens a tested
pull request and brings the decision back to the conversation.

[Setup](docs/setup.md) · [Operator guide](docs/operator-guide.md) · [Discord administration](docs/helio-admin.md) · [Architecture](docs/architecture.md)

<p align="center">
  <a href="docs/images/merge-approval.png"><img src="docs/images/merge-approval.png" width="640" alt="Helio asks whether to merge PR #84, shows the tested commit and passing checks, and offers Merge and Cancel buttons."></a>
</p>

This repository contains the deployment kit for Helio, including the
[maintained Dori fork](vendor/dori-mode/FORK.md), agent instructions, Discord
integration and isolated runtime. The EloBot application lives in a separate
repository.

## From report to release

1. **Triage the request.** Anyone can report a problem. The Lead checks the
   running revision and existing issues, asks for missing details and records
   the agreed scope. Owners and trusted contributors can request implementation.
   Small confirmed bugs can use a
   [limited autofix path](agent/runbooks/autofix-workflow.md) that requires a
   regression test to fail before the fix and pass afterward.
2. **Choose an approach.** The [Architect](docs/operator-guide.md#architect-rollout-and-recovery)
   checks repository guidance, existing components and related code paths.
   By default, it reviews a sample of tasks privately while workers proceed.
   In enforced mode, workers receive the design decision before starting.
   A second review runs only on request.
3. **Implement and verify.** Workers share a brief that separates requested
   changes from examples and records what to preserve. Helio checks for
   changed requirements at submission and compares saved UI expectations
   with the actual Discord payload. Live beta testing runs on request.
4. **Approve the exact revision.** An authorized implementation request covers
   the work through the pull request. Helio asks for explicit approval to
   merge or restart production and identifies the commit and checks involved.

## In Discord

### Preview a change

For PR #84, the team wanted the match heading directly above a seven-image
gallery. Helio showed the proposed layout and explained which interactions
had been tested on an earlier beta build.

<details>
<summary>View the gallery preview and verification notes</summary>

<p align="center">
  <a href="docs/images/gallery-preview.svg"><img src="docs/images/gallery-preview.svg" width="720" alt="Helio shows a seven-image gallery without the numbered list, describes earlier keyboard testing and flags a failing integration job."></a>
</p>

</details>

[Offline previews](agent/runbooks/github-writing-workflow.md#visual-review)
use EloBot’s own message builders and sample data. On unchanged retries, Helio
can reuse passing unit results and screen captures for up to 30 minutes.
It renders the images again and rechecks authorization before publication.

### Approve a release

Merging a pull request leaves the running bot unchanged. For PR #91, the
owner also requested a restart. Helio listed both actions and recorded who
approved them.

<p align="center">
  <a href="docs/images/restart-approval.png"><img src="docs/images/restart-approval.png" width="680" alt="Helio identifies PR #91 and commit 0369c35, reports passing tests and records approval to merge and restart EloBot."></a>
</p>

### Ask a follow-up question

A season report counted 247 entries rated Great. When asked how many were
Dragon Cliffs, Helio kept the same cutoff and found 36 such entries. It also
explained why those entries could include repeated layouts.

<details>
<summary>View the season breakdown and follow-up</summary>

[![Helio reports missing quality data, then narrows 247 Great-tier entries to 36 Dragon Cliffs entries.](docs/images/season-analysis.svg)](docs/images/season-analysis.svg)

</details>

## Running Helio

- **Discord controls.** Use `/status`, `/lanes`, `/trusted` and `/settings` in
  private panels. Helio rechecks permissions on each action.
- **[Workspace automation](docs/helio-admin.md#automatic-operation).** Choose Manual,
  Automatic or Always on. In Automatic mode, eligible messages can wake Helio.
  Idle shutdown defaults to observation only, with an eight-hour idle window.
- **Conversation upkeep.** [Unanswered questions](docs/operator-guide.md#conversations)
  close after 72 hours by default when the requester owes a reply. Work that
  Helio still owes moves to review after seven days.
- **Worker capacity.** The Lead coordinates up to four workers by default.
  Idle workers can release their slot and resume later with their files and
  session intact. A durable queue preserves waiting work across restarts.
- **Isolation.** A dedicated Linux account, Bubblewrap and network restrictions
  separate Helio from the host. Protected services handle beta maintenance
  and production restarts without sharing their credentials with the agent.

## Quick start

Helio runs on **Windows with WSL Ubuntu 22.04 and systemd**. Follow the
[setup guide](docs/setup.md) to install omo, herdr, Bun, Python 3.12, Node 24
and the GitHub CLI, configure the Discord bot and provision the isolated account.

To create the configuration and preview the owner installation, run the
following from the repository root.

```sh
python3 scripts/helio_config.py init
# Fill in ~/.config/helio/helio.env using helio.env.example
python3 scripts/install.py --profile owner
```

Review the proposed changes before running `python3 scripts/install.py --profile owner --apply`.
Complete the isolated runtime and service setup before the first `helio start`.
Run `helio doctor` from another terminal to check readiness.
See [`helio.env.example`](helio.env.example) for the available settings.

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

```sh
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
  HOME="$test_home" bun test "$test_home/.dori/elobot/"{browser-env,thread-target,reply}.test.ts
)
```

</details>

Offline suites use disposable state and never touch live Discord or production
services.

Credentials, runtime state and the private `memory/` snapshot stay local and
must never be committed.
