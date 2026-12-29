# Helio operator documentation

The human operator guide is [docs/operator-guide.md](../../docs/operator-guide.md)
in this repository. It isn't installed. The agent's own instructions are built
from [agent/prompts/lead.md](../prompts/lead.md) and
[agent/prompts/policy.md](../prompts/policy.md) plus the selected profile overlay
under `agent/profiles/<profile>/`. They're installed as `~/.dori/elobot/setup-prompt.md`
(lead only) and `~/.dori/elobot/work-policy.md` (lead and every worker).

## Runbooks

Installed runbooks live in `~/.dori/elobot/docs/`.

- [Automatic fixes](autofix-workflow.md): lane-only proof gates and automatic PR submission, and where the sections below moved.
- [Lead turns, delivery and replies](lead-turns.md): turns, reply context, native forwards, delivery acknowledgement and replies (lead).
- [Request intake](request-intake.md): shared request, conversation and report procedures.
- [Human questions](questions.md): asking, answering and recovering Discord questions.
- [Monitors, events and lane upkeep](monitor-events.md): arming monitors, prefix dispatch, lanes, gaps, upkeep and worker incidents (lead).
- [Discord reference](discord-reference.md): attachments, Discord HTTP, learning the servers and blacklist (lead).
- [Issue plans](issue-plan-workflow.md): direct implementation (`helio work authorize`) and the opt-in plan mode (plan comment template, approval, lane brief and `helio pr submit`); read before implementing an issue or when a plan is requested.
- [Standing decisions](decisions-workflow.md): sourced guidance, holds, supersession and owner-only review.
- [Current issue descriptions](issue-truth-workflow.md): scope updates, status reconciliation and partial-update recovery.
- [Startup recovery](startup-recovery-workflow.md): resume recorded work without replaying old conversations or authorization.
- [Discord command QA](discord-qa-workflow.md): beta launch, browser testing,
  multi-account scenarios, evidence and cleanup. Shared by both profiles; the
  profile-specific beta start commands are in the beta maintenance runbook; work-policy.md keeps the permissions and read-before-acting triggers.
- Beta maintenance (`beta-maintenance-workflow.md`): profile-specific beta data boundaries,
  backups and conflict handling. Per profile:
  [owner](../profiles/owner/runbooks/beta-maintenance-workflow.md),
  [isolated](../profiles/isolated/runbooks/beta-maintenance-workflow.md).
- Oracle restart (`oracle-restart-workflow.md`): inspection and separately
  authorized production restarts. Per profile:
  [owner](../profiles/owner/runbooks/oracle-restart-workflow.md),
  [isolated](../profiles/isolated/runbooks/oracle-restart-workflow.md).

- [GitHub writing](github-writing-workflow.md) covers grouped issue/PR drafts,
  named verification evidence and bot-owned publication recovery.

Installed copies keep the old root runbook paths as relative symlinks for
existing prompts, notes and external references. Edit the files in this repository,
not the installed copies. `setup-prompt.md` and `work-policy.md` stay at the
installation root because sessions load them directly. Bot development and
presentation guidance is tracked in the EloBot checkout's `docs/`.

## Installed folder map (`~/.dori/elobot/`)

| Location | Purpose |
|---|---|
| `docs/` | Installed operator runbooks |
| `start`, `inbound`, `ack`, `context`, `reply.ts`, `thread-target.ts`, `browser-env` | Runtime entrypoints and helpers; keep their paths |
| `config.json`, `setup-prompt.md`, `work-policy.md` | Runtime configuration and instructions |
| `trusted-users`, `release-approvers`, `report-channels` | Authorization settings generated from `~/.config/helio/helio.env`; edit them there and run `helio update` |
| `env`, `beta.env`, `beta-mongo.env` | Private credentials; do not print or move |
| `state/` | Active sessions, deliveries, attachments and worktrees; do not reorganize |

## Existing installations

From the portability kit, preview the content-preserving move:

```bash
python3 scripts/organize-elobot-docs.py --home "$HOME"
python3 scripts/organize-elobot-docs.py --home "$HOME" --apply
```

Use the actual installation home. The owner host and the dedicated isolated
runtime home are separate installations. This command moves each installation's
existing runbooks without replacing their content or changing its sync baseline,
credentials, permissions, runtime state or processes. It refuses collisions and
unexpected symlinks. It can resume a move interrupted before its compatibility
link was created. Normal `sync-install.py --apply` also performs the organization
after its usual local-change checks pass.
