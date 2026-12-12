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

## Changing it

Edit `omo.jsonc` here. The installer copies it only into a fresh checkout and
`helio update` doesn't overwrite it, so after a change copy it yourself:

```sh
cp omo/omo.jsonc "$HELIO_PROJECT/.omo/omo.jsonc"
```
