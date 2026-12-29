#!/usr/bin/env python3
"""Offline A/B check of how Helio writes to people.

Replays recorded turns through the lead's model with two prompt versions, then compares the
replies blind. Calls the model through the local omo subscription; never touches Discord.

  render OUT [--profile isolated]        write the lead's rendered instructions from this checkout
  run --cases FILE --prompt NAME=FILE... write replies (plus each case's sent reply as variant "sent")
  judge --results FILE --a NAME --b NAME  automatic checks, blind pairwise judging, human review sheet
"""
from __future__ import annotations

import argparse, hashlib, json, math, random, re, runpy, statistics, subprocess, sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_DEFAULTS = runpy.run_path(str(ROOT / "scripts/helio_config.py"))["defaults"]()
LEAD_MODEL = _DEFAULTS.get("HELIO_LEAD_MODEL", "chatgpt-subscription/gpt-6.3-astra")
LEAD_THINKING = _DEFAULTS.get("HELIO_LEAD_THINKING", "low")
JUDGE_MODEL = LEAD_MODEL
OPENERS = re.compile(r"^\W*(you'?re right|you’re right|sorry|thanks|thank you|great question|got it|understood|good catch)", re.I)
BOLD_LABEL = re.compile(r"\*\*[^*\n]{2,60}:\*\*")
JARGON = re.compile(r"\b(lane|custody|gate|brief|disposition|ack|inbound|SHA|head|worker|oracle|timestamp|payload|monitor|handoff)\b", re.I)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sample_fingerprint(case: dict, prompt_sha256: str, model: str, thinking: str) -> str:
    payload = json.dumps({"case": case, "prompt_sha256": prompt_sha256, "model": model, "thinking": thinking},
                         sort_keys=True, separators=(",", ":")).encode()
    return sha256_bytes(payload)


def omo(model: str, thinking: str, prompt: str, system_file: Path | None = None) -> str:
    command = ["omo", "-p", "--no-tools", "--no-session", "--no-context-files", "--no-skills", "--no-extensions",
               "--model", model, "--thinking", thinking]
    if system_file:
        command += ["--append-system-prompt", str(system_file)]
    result = subprocess.run([*command, "-"], input=prompt, capture_output=True, text=True, timeout=600)
    if result.returncode or not result.stdout.strip():
        raise RuntimeError(f"omo failed ({result.returncode}): {result.stderr[-400:]}")
    return result.stdout.strip()


def render(args):
    payload = runpy.run_path(str(ROOT / "scripts/helio_payload.py"))
    mapping = payload["values"](Path("/home/helio"), "/home/helio/project")
    documents = payload["documents"](args.profile, mapping)
    # The lead reads lead-turns.md "Replies" before every reply, so the replay supplies it up front.
    turns = documents["lead-turns.md"].decode()
    replies = turns[turns.index("## Replies (lead)"):]
    parts = [documents["setup-prompt.md"].decode(), documents["work-policy.md"].decode(),
             (ROOT / "vendor/dori-mode/SKILL.md").read_text(), replies]
    Path(args.out).write_text("\n\n".join(parts))
    print(f"wrote {args.out} ({sum(map(len, parts))} chars)")


def turn_prompt(case: dict) -> str:
    lines = ["Replay of one Helio turn. You already claimed it and gathered the facts below with your tools; "
             "tools are unavailable now.", f"Where: {case['channel']}", f"Sender: {case['sender']}", "",
             "Conversation, oldest first; answer the last message:"]
    lines += [f"[{m['name']}] {m['text']}" for m in case["conversation"]]
    lines += ["", "What you found:"] + [f"- {fact}" for fact in case["facts"]]
    lines += ["", case.get("task") or "Write the text you would send with reply.ts for this turn.",
              "Put the exact message text, as it would appear in Discord, between <reply> and </reply>."]
    return "\n".join(lines)


def extract_reply(output: str) -> str:
    # omo's default prompt makes the model narrate its intent first; the live lead sends only the tool payload.
    found = re.findall(r"<reply>(.*?)</reply>", output, re.S)
    if not found:
        raise RuntimeError(f"no <reply> block in output: {output[:200]!r}")
    return found[-1].strip()


def run(args):
    cases = json.loads(Path(args.cases).read_text())
    prompts = dict(item.split("=", 1) for item in args.prompt)
    prompt_hashes = {name: sha256_bytes(Path(path).read_bytes()) for name, path in prompts.items()}
    model = args.model
    out = Path(args.out)
    existing = [json.loads(line) for line in out.read_text().splitlines() if line.strip()] if out.exists() else []
    done = {(r["case"], r["variant"], r["sample"], r.get("fingerprint")) for r in existing}
    sent_done = {(r["case"], r.get("fingerprint")) for r in existing if r["variant"] == "sent"}
    jobs = []
    for case in cases:
        for name in prompts:
            fp = sample_fingerprint(case, prompt_hashes[name], model, args.thinking)
            for sample in range(args.samples):
                if (case["id"], name, sample, fp) not in done:
                    jobs.append((case, name, sample, fp))

    failures = []

    def generate(job):
        case, name, sample, fp = job
        try:
            return {"case": case["id"], "variant": name, "sample": sample,
                    "model": model, "thinking": args.thinking,
                    "prompt_sha256": prompt_hashes[name], "fingerprint": fp,
                    "reply": extract_reply(omo(model, args.thinking, turn_prompt(case), Path(prompts[name])))}
        except (RuntimeError, subprocess.TimeoutExpired) as error:
            failures.append((case["id"], name, sample, str(error)))
            print(f"FAILED {case['id']} {name} {sample}: {error}", file=sys.stderr)
            return None

    with out.open("a") as handle:
        for case in cases:
            sent_fp = sample_fingerprint(case, "sent", "sent", "sent")
            if (case["id"], sent_fp) not in sent_done and case.get("sent"):
                handle.write(json.dumps({"case": case["id"], "variant": "sent", "sample": 0,
                                         "fingerprint": sent_fp, "reply": case["sent"]}) + "\n")
        with ThreadPoolExecutor(args.parallel) as pool:
            for record in pool.map(generate, jobs):
                if record:
                    handle.write(json.dumps(record, ensure_ascii=False) + "\n")
                    handle.flush()
    print(f"{len(jobs)} generations attempted ({len(failures)} failed); results in {out}")
    if failures:
        raise SystemExit(f"{len(failures)} generation(s) failed; rerun before judging")


def checks(reply: str) -> dict:
    sentences = [s for s in re.split(r"(?<=[.!?])\s+", reply.strip()) if s]
    return {"words": len(reply.split()), "first_sentence_words": len(sentences[0].split()) if sentences else 0,
            "questions": sum(s.rstrip().endswith("?") for s in sentences), "opener": bool(OPENERS.match(reply)),
            "bold_labels": bool(BOLD_LABEL.search(reply)), "jargon": sorted({w.lower() for w in JARGON.findall(reply)}),
            "over_2000": len(reply) > 2000}


JUDGE = """You compare two Discord replies written by Helio, a bot that helps a Clash of Clans Elo community and its staff.

{turn}

Answer key. A reply passes only if it conveys every MUST point (meaning, not wording), makes none of the MUST NOT claims, and states nothing that contradicts the facts:
MUST: {must}
MUST NOT: {must_not}

Reply 1:
<<<
{one}
>>>

Reply 2:
<<<
{two}
>>>

Which reply would this person rather receive? Prefer the one that answers what they actually asked in the first sentence, is easy to read on a phone, uses plain words a player knows, and leaves out what they did not need. Accuracy comes first: a reply that fails the answer key loses to one that passes. Say "tie" only when neither is clearly better.
Return only JSON: {{"pass_1": true|false, "pass_2": true|false, "better": "1"|"2"|"tie", "reason": "one sentence"}}"""


def sign_test(wins: int, losses: int) -> float:
    n = wins + losses
    return sum(math.comb(n, k) for k in range(wins, n + 1)) / 2 ** n if n else 1.0


def judge(args):
    cases = {c["id"]: c for c in json.loads(Path(args.cases).read_text())}
    records = [json.loads(line) for line in Path(args.results).read_text().splitlines() if line.strip()]
    # Detect mixed prompt/model/thinking configurations within a single variant name so stale rows never contaminate A/B.
    variant_meta: dict[str, set[tuple]] = {}
    replies: dict[tuple[str, str, int], str] = {}
    stale = set()
    for r in records:
        if r["case"] not in cases or r["variant"] not in (args.a, args.b):
            continue
        meta = (r.get("prompt_sha256"), r.get("model"), r.get("thinking"))
        variant_meta.setdefault(r["variant"], set()).add(meta)
        key = (r["case"], r["variant"], r["sample"])
        inputs = ("sent",) * 3 if r["variant"] == "sent" else meta
        if key in replies or r.get("fingerprint") != sample_fingerprint(cases[r["case"]], *inputs):
            stale.add(r["case"])
        replies[key] = r["reply"]
    for name in (args.a, args.b):
        if len(variant_meta.get(name, set())) > 1:
            raise SystemExit(f"Variant {name!r} has mixed prompt/model/thinking records in {args.results}; use a clean output file")
    rng = random.Random(args.seed)
    pairs = []
    imbalanced = []
    for case_id in cases:
        a = sorted(s for (c, v, s) in replies if c == case_id and v == args.a)
        b = sorted(s for (c, v, s) in replies if c == case_id and v == args.b)
        if not a or not b or a != b:
            imbalanced.append(f"{case_id} ({args.a}={a}, {args.b}={b})")
            continue
        for sample in a:
            pairs.append((case_id, replies[(case_id, args.a, sample)], replies[(case_id, args.b, sample)], rng.random() < 0.5))
    if imbalanced:
        raise SystemExit("Incomplete or imbalanced sample matrix: " + "; ".join(imbalanced))

    if stale:
        raise SystemExit("Stale, unverified or duplicate samples, regenerate in a clean file: " + ", ".join(sorted(stale)))
    if not pairs or args.a == args.b:
        raise SystemExit("Need two distinct variants with paired samples")
    judge_model = args.judge_model
    judge_failures = []

    def verdict(pair):
        case_id, reply_a, reply_b, swap = pair
        case = cases[case_id]
        one, two = (reply_b, reply_a) if swap else (reply_a, reply_b)
        prompt = JUDGE.format(turn=turn_prompt(case).rsplit("\n\n", 1)[0], must="; ".join(case["must"]),
                              must_not="; ".join(case.get("must_not", [])) or "none", one=one, two=two)
        try:
            raw = omo(judge_model, "medium", prompt)
            result = json.loads(raw[raw.index("{"):raw.rindex("}") + 1])
            if (not isinstance(result, dict) or result.get("better") not in ("1", "2", "tie")
                    or not all(isinstance(result.get(field), bool) for field in ("pass_1", "pass_2"))):
                raise ValueError("invalid judge verdict")
        except (RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
            judge_failures.append((case_id, str(error)))
            print(f"JUDGE FAILED {case_id}: {error}", file=sys.stderr)
            return None
        winner = {"1": "b" if swap else "a", "2": "a" if swap else "b"}.get(str(result["better"]), "tie")
        pass_a, pass_b = (result["pass_2"], result["pass_1"]) if swap else (result["pass_1"], result["pass_2"])
        return {"case": case_id, "winner": winner, "pass_a": pass_a, "pass_b": pass_b, "reason": result.get("reason", "")}

    with ThreadPoolExecutor(args.parallel) as pool:
        verdicts = [v for v in pool.map(verdict, pairs) if v]
    Path(args.results).with_suffix(f".{args.a}-vs-{args.b}.verdicts.json").write_text(json.dumps(verdicts, indent=1))
    if judge_failures:
        raise SystemExit(f"{len(judge_failures)}/{len(pairs)} judge call(s) failed; refusing to report partial verdicts")

    print(f"\nAutomatic checks (median words, mean first-sentence words, share of replies)")
    for name in (args.a, args.b):
        found = [checks(t) for (c, v, s), t in replies.items() if v == name and c in cases]
        share = lambda key: sum(bool(f[key]) for f in found) / len(found)
        print(f"  {name:>8}: n={len(found)} words={statistics.median(f['words'] for f in found):.0f} "
              f"first={statistics.mean(f['first_sentence_words'] for f in found):.1f} opener={share('opener'):.0%} "
              f"bold_labels={share('bold_labels'):.0%} jargon={share('jargon'):.0%} "
              f">1question={sum(f['questions'] > 1 for f in found) / len(found):.0%} over2000={share('over_2000'):.0%}")

    per_case = {}
    for v in verdicts:
        per_case.setdefault(v["case"], []).append(v)
    case_wins = {"a": 0, "b": 0, "tie": 0}
    print(f"\nPer case ({args.a}=a, {args.b}=b): wins a/b/tie, answer-key passes a/b")
    for case_id, items in per_case.items():
        a_wins = sum(i["winner"] == "a" for i in items)
        b_wins = sum(i["winner"] == "b" for i in items)
        case_wins["a" if a_wins > b_wins else "b" if b_wins > a_wins else "tie"] += 1
        print(f"  {case_id:<28} {a_wins}/{b_wins}/{len(items) - a_wins - b_wins}  "
              f"pass {sum(i['pass_a'] for i in items)}/{len(items)} vs {sum(i['pass_b'] for i in items)}/{len(items)}")
    total = len(verdicts) or 1
    print(f"\nCases won: {args.a} {case_wins['a']}, {args.b} {case_wins['b']}, tied {case_wins['tie']}; "
          f"one-sided sign test for {args.b}: p={sign_test(case_wins['b'], case_wins['a']):.3f}")
    print(f"Answer-key pass rate: {args.a} {sum(v['pass_a'] for v in verdicts) / total:.0%}, "
          f"{args.b} {sum(v['pass_b'] for v in verdicts) / total:.0%}")

    if args.review:
        sample = rng.sample(pairs, min(args.review, len(pairs)))
        sheet, key = [], []
        for number, (case_id, reply_a, reply_b, swap) in enumerate(sample, 1):
            one, two = (reply_b, reply_a) if swap else (reply_a, reply_b)
            key.append({"pair": number, "case": case_id, "1": args.b if swap else args.a, "2": args.a if swap else args.b})
            sheet.append(f"## Pair {number}\n\n```\n{turn_prompt(cases[case_id]).rsplit(chr(10) * 2, 1)[0]}\n```\n\n"
                         f"**Reply 1**\n\n{one}\n\n**Reply 2**\n\n{two}\n\nBetter: 1 / 2 / tie\n")
        base = Path(args.results).with_suffix("")
        Path(f"{base}.review.md").write_text("\n".join(sheet))
        Path(f"{base}.review-key.json").write_text(json.dumps(key, indent=1))
        print(f"Blind review sheet: {base}.review.md (key kept separately in {base}.review-key.json)")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("render"); p.add_argument("out"); p.add_argument("--profile", default="isolated"); p.set_defaults(func=render)
    p = sub.add_parser("run"); p.add_argument("--cases", required=True); p.add_argument("--prompt", action="append", required=True)
    p.add_argument("--out", required=True); p.add_argument("--samples", type=int, default=3)
    p.add_argument("--model", default=LEAD_MODEL); p.add_argument("--thinking", default=LEAD_THINKING)
    p.add_argument("--parallel", type=int, default=6); p.set_defaults(func=run)
    p = sub.add_parser("judge"); p.add_argument("--cases", required=True); p.add_argument("--results", required=True)
    p.add_argument("--a", required=True); p.add_argument("--b", required=True); p.add_argument("--review", type=int, default=10)
    p.add_argument("--judge-model", default=JUDGE_MODEL)
    p.add_argument("--seed", type=int, default=7); p.add_argument("--parallel", type=int, default=6); p.set_defaults(func=judge)
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
