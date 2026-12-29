"""Small GitHub read batches. Callers redo incomplete entries through their individual readers."""
import json
import subprocess


def query(run, repo, selection):
    owner, name = repo.split("/", 1)
    document = "query($owner:String!,$name:String!){repository(owner:$owner,name:$name){" + selection + "}}"
    response = json.loads(run(["gh", "api", "graphql", "-f", "query=" + document,
                               "-f", "owner=" + owner, "-f", "name=" + name]))
    if not isinstance(response, dict) or response.get("errors"):
        raise ValueError("incomplete GitHub response")
    records = response["data"]["repository"]
    if not isinstance(records, dict):
        raise ValueError("missing repository")
    return records


def issues(run, repo, numbers, *, plans=False):
    numbers = sorted(set(numbers))
    if len(numbers) < 2:
        return {}
    result = {}
    fields = "state" + (" comments(first:100){nodes{body url author{login}} pageInfo{hasNextPage}}" if plans else "")
    for offset in range(0, len(numbers), 20):
        batch = numbers[offset:offset + 20]
        selection = " ".join(f"i{int(n)}:issue(number:{int(n)}){{{fields}}}" for n in batch)
        try:
            records = query(run, repo, selection)
            for number in batch:
                issue = records.get(f"i{number}")
                # Closures need the full linked PRs and journal. Missing nodes are never evidence.
                if not issue or issue["state"] != "OPEN":
                    continue
                if plans:
                    comments = issue["comments"]
                    if (comments["pageInfo"]["hasNextPage"] is not False or not isinstance(comments["nodes"], list)
                            or any(not isinstance(node, dict) or not isinstance(node.get("body"), str)
                                   or not node.get("url") for node in comments["nodes"])):
                        continue
                    issue["comments"] = comments["nodes"]
                result[number] = issue
        except (RuntimeError, ValueError, TypeError, KeyError, OSError, subprocess.SubprocessError):
            break
    return result
