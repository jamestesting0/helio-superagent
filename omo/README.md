# omo configuration for Helio

`omo.jsonc` is the omo (oh-my-openagent) **project** config for the EloBot
checkout. The installer copies it to `$HELIO_PROJECT/.omo/omo.jsonc`, and every
Helio session starts in that checkout, so the lead and all lanes pick it up.

| Key | Value | Why |
|---|---|---|
| `memory.enabled` | `true` | Helio keeps long-term memory |
| `memory.agent` | `EloBot` | The memory identity Helio shares with the EloBot assistant. `agent/helpers/knowledge-setup.py` refuses to start unless this is set, and links it to `~/.omo/memory/agents/elobot-ec289b4c` |
| `memory.sync.enabled` | `false` | Memory stays local; the repo's `memory/` snapshot is the deliberate export |
| `[native].categories.deep-low` | `chatgpt-subscription/gpt-6.3-astra`, reasoning medium | Model for routine delegated work inside a session |
| `[native].categories.deep-high` | `chatgpt-subscription/gpt-6.3-astra`, reasoning high | Model for hard delegated decisions |

## settings.json: keep Helio's monitors awake

`settings.json` is copied to `$HELIO_PROJECT/.omo/settings.json` (and
`knowledge-setup.py` re-adds the two values at every `helio start`). By
default omo spaces a persistent watch to 12 wakes an hour and pauses a
monitor after 5 wakes in a row with no human input. Helio is woken only by
its monitors, so those defaults made it go quiet after a few Discord
messages. Helio raises them to the maximum (3600 wakes an hour, budget 100)
and its lead re-arms any monitor omo still pauses.

## Where each model is chosen

The lead and workers default to `chatgpt-subscription/gpt-6.3-astra` with low reasoning.

| Session | Set in |
|---|---|
| Helio lead | `HELIO_LEAD_MODEL`, `HELIO_LEAD_THINKING` in `helio.env` |
| Lanes (workers) | `HELIO_WORKER_MODEL` in `helio.env` (becomes `defaultModel` in `config.json`) |
| Allowed providers | `HELIO_MODEL_ALLOW` in `helio.env` (`--models` for every session) |
| Categories inside a session | `omo.jsonc` (this folder) |

Keep everything on OpenAI (`chatgpt-subscription/` or `openai/`): the work
policy forbids other providers.

## Changing models

Run `helio deploy` from the host to update both installations. The running
lead keeps its current model until the next start. Use `helio deploy --restart`
to restart it immediately.

- Set lead and worker overrides in `~/.config/helio/helio.env`. Explicit
  values stay pinned. New configurations created by `helio_config.py init`
  leave these three settings commented so they inherit the kit defaults.
- Edit `deep-low` and `deep-high` in this folder's `omo.jsonc`. Keep each
  category's model and reasoning in sync with its `models` list.
  The updater replaces each category only if it matches the last shipped
  value. On the first upgrade it recognizes the earlier Terra and Sol defaults.
  It preserves local overrides, unrelated categories and memory settings.

Use `helio update --preview` to see pending owner changes. To resume tracking
a customized category, set that entry to the current kit value in the
corresponding project's `.omo/omo.jsonc`.

## Checking model availability

In each home, run `omo --offline --list-models gpt-6.3-astra` and check for
the `chatgpt-subscription` provider. If missing, try `omo update --models`.
Some older catalogs need this entry in the `providers.chatgpt-subscription.models`
array in `~/.omo/agent/models.json` until the catalog includes Astra 6.3.

```json
{
  "id": "gpt-6.3-astra",
  "name": "GPT-6.3 Astra",
  "api": "openai-codex-responses",
  "reasoning": true,
  "input": ["text", "image"],
  "contextWindow": 272000,
  "maxTokens": 128000
}
```

This registration is local to Omo. Deploy leaves the provider catalog alone.
Remove the custom entry once the built-in catalog supports the model.
