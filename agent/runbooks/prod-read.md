# Production data (read-only)

`helio prod` reads live `elo_bot` data through `helio-prod-read.service`. It cannot write: the Atlas user only has
`read` on `elo_bot`, the service refuses to run if MongoDB reports anything more, and it refuses stages that write
or run code. The credential never enters this workspace. Reads come from a secondary when the cluster has one, so
they can trail the bot by a few seconds.

## When to read

Read on your own, without asking anyone, when a conversation the owner or a trusted user holds in the trusted chat
(or one of its threads), or the owner holds in their DM with you, needs facts only live data holds: checking a report against what actually happened, a
suspected data bug, whether or when something happened, a record's current state, or an analysis they asked for.
Don't read when the code or beta answers it, for another conversation, or in normal chats and other DMs (a trusted
user's DM included); the service refuses those anyway.

`--for` is that person's latest message in the conversation, as a link or `CHANNEL/MESSAGE`. The service checks it
on Discord and refuses when the sender is not the owner or a trusted user, the channel is not the trusted chat, its thread or
the owner's DM (where only the owner's own messages count), or the message is more than a day old. Staff who are not trusted users don't qualify; their question
needs a trusted user to take it up first.

## Lookup or analysis lane

Answer it yourself when a few targeted queries settle it (a count, one record, a short aggregate). Anything that
needs exploring, several collections, an export, or more than a few minutes is an analysis: launch a lane so intake
stays responsive. Get the job with `dori job-id --repository {{HELIO_GITHUB_REPO}} --channel CHANNEL --source MESSAGE`
and `dori launch` it with a brief that holds the question in the person's words, the `--for` link, what a good answer
contains, and "read ~/.dori/elobot/docs/prod-read.md; report method, numbers and caveats; change nothing". Tell the
requester it is running. When the lane claims done, check its numbers against its method before relaying them.
A follow-up from the same person goes to that lane with their new message as `--for`.

## Reading a large database efficiently

1. `helio prod collections --for LINK` for names and sizes, then `describe --collection C` before querying a
   collection you have not used: it shows indexes and the stored field paths, types and how often each occurs, from
   a random sample. Stored data can differ from `elo_bot/db/*_models.py` (old fields, ids as strings, times as
   epoch numbers); trust `describe` and a one-document `find` over the model.
2. Filter on indexed fields first, and put `$match` first in a pipeline. Project only the fields you need.
3. Let MongoDB do the work: `count` for counts; `$group`, `$sortByCount`, `$bucket` or `$facet` for distributions
   and comparisons; `$lookup` instead of one query per document. Never loop `find` over ids; use `$in`.
4. Results print one document per line. Over about 24 KB they are saved to a file under `state/prod-data`
   (`PROD_READ_SAVED`) with only the start printed: analyse the file with Python instead of printing it.
5. For analysis in Python, `helio prod export --for LINK --collection C --filter '{...}' --projection '{...}'`
   (or `--pipeline`) writes up to 100,000 documents as JSONL; read it with Python, never `cat` it. Export once and
   analyse the file many ways instead of re-querying. Files there are removed after three days.

```sh
helio prod collections --for LINK
helio prod describe --for LINK --collection base_layouts
helio prod count --for LINK --collection players --filter '{"discord_id": "123"}'
helio prod find --for LINK --collection recorded_matches --filter '{"time": {"$gte": 1796000000}}' --projection '{"players": 1, "time": 1}' --sort '{"time": -1}' --limit 20
helio prod aggregate --for LINK --collection base_layouts --pipeline @/tmp/pipeline.json --timeout 90
helio prod export --for LINK --collection recorded_matches --projection '{"time": 1, "players": 1}'
```

Example pipeline: are other bases of one district and quality also unattacked for months?

```json
[{"$match": {"district": "Dragon Cliffs", "quality": "great"}},
 {"$project": {"link": 1, "attacks": {"$size": "$records"}, "last": {"$last": "$records"}}},
 {"$sort": {"attacks": 1}}]
```

## Limits and refusals

A query runs at most 30 seconds unless `--timeout` asks for up to 120 (an export defaults to 300, up to 600); a
timeout means the query needs an index-friendly filter or a smaller scope, not a longer wait. Up to 200 documents or
1 MB per `find`/`aggregate` (`PROD_READ_TRUNCATED`), 100,000 documents or 200 MB per export, 600 queries per
conversation message an hour, and four reads at once across Helio, at most two of them exports. `override_codes`
and views built on it are never readable.
`PROD_READ_REFUSED` names the reason; fix the request rather than retrying it. "not read-only" or "unavailable" is
the owner's to fix: tell the requester once that the data could not be read and why.

## Reporting

Answer the question in the conversation: counts, dates and the few records that matter, with how you selected them
and anything that limits the answer (a sample, a truncated result, missing fields). Never paste whole documents or
bulk lists. Production data stays in that conversation; don't carry it into normal chats, issues or PRs unless the
trusted user asks for it there.
