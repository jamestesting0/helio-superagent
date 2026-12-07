# Production data (read-only)

`helio prod` reads live `elo_bot` data through `helio-prod-read.service`. It cannot write: the Atlas user only has
`read` on `elo_bot`, the service refuses to run if MongoDB reports anything more, and it refuses stages that write
or run code. The credential never enters this workspace.

## When to read

Read on your own, without asking anyone, when a conversation the owner or a trusted user holds in the trusted chat
(or one of its threads) needs facts only live data holds: checking a report against what actually happened, a
suspected data bug, whether or when something happened, a record's current state. Don't read when the code or beta
answers it, for another conversation, or in normal chats and DMs; the service refuses those anyway.

`--for` is that person's latest message in the conversation, as a link or `CHANNEL/MESSAGE`. The service re-reads
it from Discord and refuses when the sender is not the owner or a trusted user, the channel is not the trusted chat
or its thread, or the message is more than a day old. Staff who are not trusted users don't qualify; their question
needs a trusted user to take it up first.

A lane reads only for the message its brief names. When you launch a lane for such a conversation, put the message
link in `helio work start --note-file`.

## Commands

```sh
helio prod health                                   # service up with a read-only credential
helio prod collections --for LINK                   # collection names and approximate counts
helio prod count --for LINK --collection players --filter '{"discord_id": "123"}'
helio prod find  --for LINK --collection matches --filter '{...}' --projection '{...}' --sort '{"time": -1}' --limit 20
helio prod aggregate --for LINK --collection base_layouts --pipeline @/tmp/pipeline.json
```

Field names and shapes come from the models in the EloBot checkout (`elo_bot/db/*_models.py`, `Settings.name` is
the collection). Filters take Extended JSON: `{"$oid": "..."}`, `{"$date": "2026-12-01T00:00:00Z"}`. Look at one
small `find` before a large aggregate when the stored values (case, units, ids as strings) are uncertain.

Example: are other bases of the same district and quality also unattacked for months?

```json
[{"$match": {"district": "Dragon Cliffs", "quality": "great"}},
 {"$project": {"link": 1, "attacks": {"$size": "$records"}, "last": {"$last": "$records"}}},
 {"$sort": {"attacks": 1}}]
```

## Limits and refusals

At most 200 documents or 1 MB per answer (`PROD_READ_TRUNCATED`: narrow, project or aggregate), 15 seconds per
query, 60 queries per conversation message per hour. `override_codes` is never readable. `PROD_READ_REFUSED`
names the reason; fix the request rather than retrying it. "not read-only" or "unavailable" is the owner's to fix:
tell the requester the data could not be read and why, once.

## Reporting

Answer the question in the conversation: counts, dates and the few records that matter, with how you selected them.
Never paste whole documents or bulk lists. Production data stays in that conversation; don't carry it into normal
chats, issues or PRs unless the trusted user asks for it there.
